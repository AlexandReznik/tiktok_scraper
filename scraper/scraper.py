"""Navigation flow: home -> search -> Videos tab -> each video page; builds the result from API data."""
from __future__ import annotations

import argparse
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import BrowserContext, Page, Playwright, TimeoutError as PWTimeout, async_playwright

from .api import ApiCollector
from .captcha_solver import RotateCaptchaSolver
from .config import BASE_URL, COMMENT_API, SEARCH_VIDEO_API
from .guard import CaptchaTimeout, PageGuard
from .normalize import normalize_comment, normalize_video, video_url
from .utils import human_pause, log


class Scraper:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        dump_dir = None
        if args.dump_raw:
            dump_dir = Path(args.output).parent / "raw_responses"
            dump_dir.mkdir(parents=True, exist_ok=True)
        self.api = ApiCollector(dump_dir)
        self.page: Page | None = None
        self.guard: PageGuard | None = None

    async def run(self) -> dict:
        a = self.args
        async with async_playwright() as pw:
            context = await self._launch(pw)
            try:
                await self.open_home()
                await self.search(a.keyword)
                await self.open_videos_tab(a.keyword)
                video_ids = list(self.api.search_items)[: a.videos]
                for position, video_id in enumerate(video_ids, 1):
                    try:
                        await self.collect_comments(position, video_id)
                    except CaptchaTimeout:
                        raise
                    except Exception as e:  # keep going with the other videos
                        log(f"  error while collecting comments for {video_id}: {e}")
                    await human_pause(1.5, 3.0)
            finally:
                await context.close()
        return self.build_result(video_ids)

    async def _launch(self, pw: Playwright) -> BrowserContext:
        a = self.args
        context = await pw.chromium.launch_persistent_context(
            a.profile_dir,
            headless=a.headless,
            channel=a.channel,
            locale="en-US",
            viewport={"width": 1440, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        await context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
        self.page = context.pages[0] if context.pages else await context.new_page()
        self.page.on("response", self.api.on_response)  # network interception
        solver = RotateCaptchaSolver(log, attempts=a.captcha_attempts) if a.solve_captcha else None
        self.guard = PageGuard(self.page, solver, a.captcha_timeout)
        return context

    # ---- navigation -----------------------------------------------------------------
    async def open_home(self) -> None:
        log(f"Opening {BASE_URL}")
        await self.page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60_000)
        await human_pause(2.5, 4.0)
        await self.guard.settle()

    async def search(self, keyword: str) -> None:
        page = self.page
        log(f"Searching for '{keyword}' via search UI")
        search_input = page.locator(", ".join([
            "input[data-e2e='search-user-input']",
            "input[type='search']",
            "input[name='q']",
            "input[placeholder*='Search' i]",
        ])).locator("visible=true").first
        found = False
        for _ in range(3):
            try:
                await search_input.wait_for(state="visible", timeout=3000)
                found = True
                break
            except PWTimeout:
                pass
            # current layout: the search field is hidden behind the "Search" button in the side nav
            opener = page.locator("[data-e2e='nav-search']").locator("visible=true").first
            try:
                await opener.wait_for(state="visible", timeout=5000)
                await opener.click()
                await human_pause()
            except PWTimeout:
                await self.guard.settle()

        if found:
            await search_input.click()
            await search_input.fill("")
            await search_input.type(keyword, delay=random.randint(80, 160))
            await human_pause(0.5, 1.0)
            await search_input.press("Enter")
            try:
                await page.wait_for_url(re.compile(r"/search"), timeout=15_000)
            except PWTimeout:
                found = False
        if not found:
            log("Search field not found – navigating to the search URL instead")
            await page.goto(f"{BASE_URL}/search?q={quote(keyword)}", wait_until="domcontentloaded")

        await human_pause(2.0, 3.5)
        await self.guard.settle()

    async def open_videos_tab(self, keyword: str) -> None:
        page = self.page
        log("Switching to the 'Videos' tab")
        name = re.compile(r"^\s*(Videos|Видео|Відео)\s*$", re.I)
        tab = (
            page.get_by_role("button", name=name)
            .or_(page.get_by_role("tab", name=name))
            .or_(page.locator("[data-e2e='search-video-tab']"))
            .locator("visible=true")
            .first
        )
        try:
            await tab.wait_for(state="visible", timeout=15_000)
            await human_pause(0.5, 1.2)
            await tab.click()
        except PWTimeout:
            log("Videos tab not found – navigating to /search/video directly")
            await page.goto(f"{BASE_URL}/search/video?q={quote(keyword)}", wait_until="domcontentloaded")

        need = self.args.videos
        enough = lambda: len(self.api.search_items) >= need  # noqa: E731
        ok = await self.guard.wait_until(enough, timeout=30)
        for _ in range(6):  # scroll the results grid so the page requests the next API page
            if ok:
                break
            await page.mouse.wheel(0, 2500)
            ok = await self.guard.wait_until(enough, timeout=8)

        if not self.api.search_items:
            raise RuntimeError("No search results were intercepted from the API")
        if not ok:
            log(f"Only {len(self.api.search_items)} videos were returned by the API")
        log(f"Got {len(self.api.search_items)} videos from API, using first {need}")

    async def collect_comments(self, position: int, video_id: str) -> None:
        """
        Open the video page and intercept /api/comment/list/ responses until `need` comments are collected.
        If the comments API did not respond, the page is reloaded (up to --comment-attempts times).
        """
        page = self.page
        need = self.args.comments
        item = self.api.item(video_id)
        url = video_url(item)
        # nothing to wait for if the search API already says there are no comments
        no_comments = (item.get("itemCommentStatus") not in (None, 0)
                       or str((item.get("statsV2") or item.get("stats") or {}).get("commentCount")) == "0")
        attempts = 1 if no_comments else self.args.comment_attempts

        for attempt in range(1, attempts + 1):
            log(f"Opening video {position}: {url}" + (f" (attempt {attempt}/{attempts})" if attempt > 1 else ""))
            if attempt == 1:
                await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            else:
                await page.reload(wait_until="domcontentloaded", timeout=60_000)
            await human_pause(2.0, 3.5)
            await self.guard.settle()
            if await self._wait_first_comments(video_id, quick=no_comments):
                await self._scroll_comments(video_id, need)
                break
            if attempt < attempts:
                log("  no comment API response yet – reloading the page")

        if video_id in self.api.comment_meta:
            log(f"  collected {min(len(self.api.comments[video_id]), need)} comments for video {video_id}")
        elif no_comments:
            log(f"  video {video_id} has no comments (or they are disabled)")
        else:
            log(f"  no comment API response for video {video_id} after {attempts} attempts")

    async def _scroll_comments(self, video_id: str, need: int) -> None:
        """Scroll the comment list so the page requests the next API pages."""
        page = self.page
        for _ in range(8):
            meta = self.api.comment_meta.get(video_id)
            before = len(self.api.comments.get(video_id, {}))
            if not meta or not meta["has_more"] or before >= need:
                return
            try:
                last = page.locator("[data-e2e='comment-level-1']").last
                await last.scroll_into_view_if_needed(timeout=3000)
                await last.hover(timeout=2000)
            except Exception:
                pass
            await page.mouse.wheel(0, 3000)
            await self.guard.wait_until(lambda: len(self.api.comments.get(video_id, {})) > before, timeout=6)

    async def _wait_first_comments(self, video_id: str, quick: bool = False) -> bool:
        """Wait until the page requests the first comment page; open the comment panel if needed."""
        got = lambda: video_id in self.api.comment_meta  # noqa: E731
        if await self.guard.wait_until(got, timeout=5 if quick else 12) or quick:
            return got()
        # in some layouts the comment panel opens only after clicking the comment icon
        icon = self.page.locator("[data-e2e='comment-icon'], [data-e2e='browse-comment-icon'], "
                                 "button[aria-label*='comment' i]").locator("visible=true").first
        try:
            await icon.click(timeout=2000)
        except Exception:
            pass
        return await self.guard.wait_until(got, timeout=10)

    # ---- result -------------------------------------------------------------------------
    def build_result(self, video_ids: list[str]) -> dict:
        a = self.args
        videos = []
        for position, video_id in enumerate(video_ids, 1):
            item = self.api.item(video_id)
            video = normalize_video(item, position)
            raw_comments = self.api.comment_list(video_id)[: a.comments]
            meta = self.api.comment_meta.get(video_id, {})
            video["comments_info"] = {
                "total_on_video": meta.get("total"),
                "collected": len(raw_comments),
                "has_more": meta.get("has_more"),
                "source_api": COMMENT_API if meta else None,
            }
            video["comments"] = [normalize_comment(c, i) for i, c in enumerate(raw_comments, 1)]
            if a.raw_api:  # full unmodified API objects next to the normalized fields
                for comment, raw in zip(video["comments"], raw_comments):
                    comment["raw_api"] = raw
                video["raw_api"] = item
            videos.append(video)

        return {
            "meta": {
                "keyword": a.keyword,
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "search_tab": "Videos",
                "videos_requested": a.videos,
                "videos_collected": len(videos),
                "comments_per_video_requested": a.comments,
                "data_sources": {"videos": SEARCH_VIDEO_API, "comments": COMMENT_API},
                "search_api_page_meta": self.api.search_pages_meta[:1],
            },
            "videos": videos,
        }
