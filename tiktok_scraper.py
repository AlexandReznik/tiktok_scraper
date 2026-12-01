from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from playwright.async_api import (
    BrowserContext,
    Page,
    Response,
    TimeoutError as PWTimeout,
    async_playwright,
)

from captcha_solver import RotateCaptchaSolver

BASE_URL = "https://www.tiktok.com"

# API endpoints we intercept
SEARCH_VIDEO_API = "/api/search/item/full/"      # "Videos" tab of search
SEARCH_GENERAL_API = "/api/search/general/full/"  # "Top" tab (used only as a fallback)
COMMENT_API = "/api/comment/list/"                # first-level comments of a video
ITEM_DETAIL_API = "/api/item/detail/"             # video detail (fired sometimes)

CAPTCHA_SELECTOR = ", ".join(
    [
        "#captcha-verify-container-main-page",
        "#captcha_container",
        ".captcha_verify_container",
        ".captcha-verify-container",
        "div[class*='captcha_verify']",
        "iframe[src*='captcha']",
        ".secsdk-captcha-drag-icon",
    ]
)


# helpers
def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def ts_to_iso(ts: Any) -> str | None:
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def first_url(obj: Any) -> str | None:
    """TikTok returns image objects as {"url_list": [...]} in comment API."""
    if isinstance(obj, dict):
        urls = obj.get("url_list") or obj.get("urlList")
        if urls:
            return urls[0]
    return None


async def human_pause(a: float = 0.6, b: float = 1.6) -> None:
    await asyncio.sleep(random.uniform(a, b))


# interception
class ApiCollector:
    """Stores JSON bodies of intercepted TikTok API responses."""

    def __init__(self, dump_dir: Path | None = None) -> None:
        self.search_items: list[dict] = []          # ordered, deduplicated itemStructs
        self._search_ids: set[str] = set()
        self.search_source: str | None = None
        self.search_raw_pages: list[dict] = []
        self.general_items: list[dict] = []         # from "Top" tab (fallback only)
        self.item_details: dict[str, dict] = {}     # video id -> itemStruct from item/detail
        self.comments: dict[str, list[dict]] = {}   # video id -> comments (ordered)
        self._comment_ids: dict[str, set[str]] = {}
        self.comment_meta: dict[str, dict] = {}     # video id -> {total, has_more, cursor}
        self.dump_dir = dump_dir
        self._dump_counter = 0

    async def on_response(self, response: Response) -> None:
        url = response.url
        if "tiktok.com/api/" not in url:
            return
        if not any(k in url for k in (SEARCH_VIDEO_API, SEARCH_GENERAL_API, COMMENT_API, ITEM_DETAIL_API)):
            return
        try:
            data = await response.json()
        except Exception:
            return  # empty body / not json (e.g. blocked request)
        if not isinstance(data, dict):
            return

        self._dump(url, data)

        if SEARCH_VIDEO_API in url:
            items = data.get("item_list") or []
            self.search_raw_pages.append({k: v for k, v in data.items() if k != "item_list"})
            self._add_search_items(items, "search_item_full")
            log(f"  intercepted {SEARCH_VIDEO_API} -> {len(items)} videos "
                f"(total collected: {len(self.search_items)})")

        elif SEARCH_GENERAL_API in url:
            items = [d["item"] for d in (data.get("data") or []) if isinstance(d, dict) and d.get("item")]
            self.general_items.extend(items)
            log(f"  intercepted {SEARCH_GENERAL_API} -> {len(items)} videos (Top tab)")

        elif COMMENT_API in url:
            qs = parse_qs(urlparse(url).query)
            aweme_id = (qs.get("aweme_id") or [None])[0]
            comments = data.get("comments") or []
            if not aweme_id and comments:
                aweme_id = comments[0].get("aweme_id")
            if not aweme_id:
                return
            bucket = self.comments.setdefault(aweme_id, [])
            seen = self._comment_ids.setdefault(aweme_id, set())
            for c in comments:
                cid = str(c.get("cid"))
                if cid not in seen:
                    seen.add(cid)
                    bucket.append(c)
            self.comment_meta[aweme_id] = {
                "total": data.get("total"),
                "has_more": bool(data.get("has_more")),
                "cursor": data.get("cursor"),
            }
            log(f"  intercepted {COMMENT_API} for video {aweme_id} -> {len(comments)} comments "
                f"(collected {len(bucket)}, total on video: {data.get('total')})")

        elif ITEM_DETAIL_API in url:
            item = (data.get("itemInfo") or {}).get("itemStruct")
            if item and item.get("id"):
                self.item_details[str(item["id"])] = item
                log(f"  intercepted {ITEM_DETAIL_API} for video {item['id']}")

    def _add_search_items(self, items: list[dict], source: str) -> None:
        for it in items:
            vid = str(it.get("id") or "")
            if vid and vid not in self._search_ids:
                self._search_ids.add(vid)
                self.search_items.append(it)
                self.search_source = self.search_source or source

    def _dump(self, url: str, data: dict) -> None:
        if not self.dump_dir:
            return
        self._dump_counter += 1
        name = urlparse(url).path.strip("/").replace("/", "_")
        path = self.dump_dir / f"{self._dump_counter:03d}_{name}.json"
        path.write_text(json.dumps({"url": url, "body": data}, ensure_ascii=False, indent=2), "utf-8")


def normalize_video(item: dict, position: int) -> dict:
    author = item.get("author") or {}
    author_stats = item.get("authorStats") or {}
    stats = item.get("stats") or {}
    stats_v2 = item.get("statsV2") or {}
    video = item.get("video") or {}
    music = item.get("music") or {}
    image_post = item.get("imagePost") or {}

    def num(key: str) -> int | None:
        """Prefer exact string counters from statsV2, fall back to stats."""
        v = stats_v2.get(key, stats.get(key))
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    unique_id = author.get("uniqueId")
    is_photo = bool(image_post.get("images"))
    url = f"{BASE_URL}/@{unique_id}/{'photo' if is_photo else 'video'}/{item.get('id')}"

    hashtags = []
    for t in item.get("textExtra") or []:
        if t.get("hashtagName"):
            hashtags.append(t["hashtagName"])
    for ch in item.get("challenges") or []:
        if ch.get("title") and ch["title"] not in hashtags:
            hashtags.append(ch["title"])

    mentions = [t.get("userUniqueId") for t in (item.get("textExtra") or []) if t.get("userUniqueId")]

    images = []
    for img in image_post.get("images") or []:
        urls = (img.get("imageURL") or {}).get("urlList") or []
        images.append({"url": urls[0] if urls else None, "all_urls": urls,
                       "width": img.get("imageWidth"), "height": img.get("imageHeight")})

    return {
        "position": position,
        "video_id": str(item.get("id")),
        "video_url": url,
        "type": "photo" if is_photo else "video",
        "description": item.get("desc"),
        "create_time": item.get("createTime"),
        "create_time_iso": ts_to_iso(item.get("createTime")),
        "author": {
            "id": author.get("id"),
            "unique_id": unique_id,
            "nickname": author.get("nickname"),
            "sec_uid": author.get("secUid"),
            "profile_url": f"{BASE_URL}/@{unique_id}" if unique_id else None,
            "signature": author.get("signature"),
            "verified": author.get("verified"),
            "private_account": author.get("privateAccount"),
            "avatar_larger": author.get("avatarLarger"),
            "avatar_medium": author.get("avatarMedium"),
            "avatar_thumb": author.get("avatarThumb"),
            "followers": author_stats.get("followerCount"),
            "following": author_stats.get("followingCount"),
            "total_likes": author_stats.get("heartCount") or author_stats.get("heart"),
            "videos_count": author_stats.get("videoCount"),
        },
        "stats": {
            "likes": num("diggCount"),
            "comments": num("commentCount"),
            "views": num("playCount"),
            "shares": num("shareCount"),
            "saves": num("collectCount"),
            "reposts": num("repostCount"),
        },
        "media": {
            "cover": video.get("cover"),
            "origin_cover": video.get("originCover"),
            "dynamic_cover": video.get("dynamicCover"),
            "play_url": video.get("playAddr"),
            "download_url": video.get("downloadAddr"),
            "duration_sec": video.get("duration"),
            "width": video.get("width"),
            "height": video.get("height"),
            "ratio": video.get("ratio"),
            "format": video.get("format"),
            "bitrate": video.get("bitrate"),
            "codec": video.get("codecType"),
            "definition": video.get("definition"),
            "video_quality": video.get("videoQuality"),
            "size_bytes": video.get("size"),
            "zoom_cover": video.get("zoomCover"),
            "bitrate_variants": [
                {
                    "gear": b.get("GearName"),
                    "bitrate": b.get("Bitrate"),
                    "codec": b.get("CodecType"),
                    "url": ((b.get("PlayAddr") or {}).get("UrlList") or [None])[0],
                }
                for b in (video.get("bitrateInfo") or [])
            ],
            "subtitles": [
                {"language": s.get("LanguageCodeName"), "format": s.get("Format"), "url": s.get("Url")}
                for s in (video.get("subtitleInfos") or [])
            ],
            "images": images,
        },
        "music": {
            "id": music.get("id"),
            "title": music.get("title"),
            "author": music.get("authorName"),
            "album": music.get("album"),
            "original": music.get("original"),
            "duration_sec": music.get("duration"),
            "play_url": music.get("playUrl"),
            "cover": music.get("coverLarge") or music.get("coverMedium"),
        },
        "hashtags": hashtags,
        "mentions": mentions,
        "text_language": item.get("textLanguage"),
        "category_type": item.get("CategoryType"),
        "stickers_text": [t for s in (item.get("stickersOnItem") or []) for t in (s.get("stickerText") or [])],
        "location_created": item.get("locationCreated"),
        "poi": item.get("poi"),
        "is_ad": item.get("isAd"),
        "is_pinned": item.get("isPinnedItem"),
        "duet_enabled": item.get("duetEnabled"),
        "stitch_enabled": item.get("stitchEnabled"),
        "share_enabled": item.get("shareEnabled"),
        "comments_disabled": item.get("itemCommentStatus") not in (None, 0),
        "diversification_labels": item.get("diversificationLabels"),
        "suggested_words": item.get("suggestedWords"),
        "ai_generated": item.get("AIGCDescription") or item.get("aigcLabelType"),
    }


def normalize_comment(c: dict, position: int) -> dict:
    user = c.get("user") or {}
    return {
        "position": position,
        "comment_id": str(c.get("cid")),
        "video_id": str(c.get("aweme_id")),
        "text": c.get("text"),
        "create_time": c.get("create_time"),
        "create_time_iso": ts_to_iso(c.get("create_time")),
        "likes": c.get("digg_count"),
        "reply_count": c.get("reply_comment_total"),
        "language": c.get("comment_language"),
        "is_liked_by_author": c.get("is_author_digged"),
        "is_pinned": bool(c.get("stick_position")),
        "status": c.get("status"),
        "share_url": (c.get("share_info") or {}).get("url"),
        "author": {
            "uid": user.get("uid"),
            "unique_id": user.get("unique_id"),
            "nickname": user.get("nickname"),
            "sec_uid": user.get("sec_uid"),
            "profile_url": f"{BASE_URL}/@{user['unique_id']}" if user.get("unique_id") else None,
            "avatar": first_url(user.get("avatar_thumb")),
            "is_video_author": any(
                (lbl or {}).get("type") == 1 for lbl in (c.get("label_list") or [])
            ),
        },
        "mentions": [t.get("user_id") for t in (c.get("text_extra") or []) if t.get("user_id")],
        "image": first_url(((c.get("image_list") or [{}])[0] or {}).get("origin_url")),
        "reply_preview": [
            {
                "comment_id": str(r.get("cid")),
                "text": r.get("text"),
                "author_unique_id": (r.get("user") or {}).get("unique_id"),
                "create_time_iso": ts_to_iso(r.get("create_time")),
                "likes": r.get("digg_count"),
            }
            for r in (c.get("reply_comment") or [])
        ],
    }


# page helpers
class Scraper:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        dump_dir = None
        if args.dump_raw:
            dump_dir = Path(args.output).with_suffix("").parent / "raw_responses"
            dump_dir.mkdir(parents=True, exist_ok=True)
        self.api = ApiCollector(dump_dir)
        self.page: Page | None = None
        self.solver: RotateCaptchaSolver | None = None  # set in run() when --solve_captcha=True

    async def captcha_visible(self) -> bool:
        try:
            return await self.page.locator(CAPTCHA_SELECTOR).first.is_visible()
        except Exception:
            return False

    # captcha / popups
    async def wait_captcha(self) -> None:
        """
        If a captcha is visible: try to solve the rotate captcha automatically (--solve_captcha=True),
        otherwise / on failure wait until the user solves it manually.
        """
        page = self.page
        if not await self.captcha_visible():
            return
        if self.solver:
            await human_pause(1.0, 2.0)  # let the challenge images load
            if await self.solver.solve(page, self.captcha_visible):
                log("Captcha solved automatically, continuing.")
                await human_pause(1.0, 2.0)
                return
            if not await self.captcha_visible():
                return
            log("Automatic captcha solving failed – falling back to manual solving.")
        log("!!! CAPTCHA detected. Please solve it manually in the browser window. "
            f"Waiting up to {self.args.captcha_timeout}s ...")
        deadline = asyncio.get_event_loop().time() + self.args.captcha_timeout
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(1.5)
            try:
                if not await page.locator(CAPTCHA_SELECTOR).first.is_visible():
                    log("Captcha solved, continuing.")
                    await human_pause(1.0, 2.0)
                    return
            except Exception:
                return
        raise RuntimeError("Captcha was not solved in time")

    async def close_popups(self) -> None:
        page = self.page
        candidates = [
            page.get_by_role("button", name=re.compile(r"^(Continue as guest|Продолжить как гость)", re.I)),
            page.locator("[data-e2e='modal-close-inner-button']"),
            page.locator("[data-e2e='modal-close-button']"),
            page.get_by_role("button", name=re.compile(r"^(Decline optional cookies|Accept all|Allow all)", re.I)),
            page.get_by_role("button", name=re.compile(r"^(Not now|Got it|Skip)$", re.I)),
        ]
        for loc in candidates:
            try:
                if await loc.first.is_visible(timeout=300):
                    await loc.first.click(timeout=2000)
                    await human_pause(0.4, 0.9)
            except Exception:
                pass

    # "Log in to TikTok" -> Skip -> "When's your birthday?" gate 
    LOGIN_MODAL_RE = re.compile(r"^\s*Log in to TikTok\s*$", re.I)
    BIRTHDAY_RE = re.compile(r"When.s your birthday", re.I)
    MONTHS = ["January", "February", "March", "April", "May", "June", "July",
              "August", "September", "October", "November", "December"]

    @staticmethod
    def random_birthdate() -> date:
        """Random date such that the age today is between 18 and 30 years."""

        today = date.today()

        def years_ago(n: int) -> date:
            try:
                return today.replace(year=today.year - n)
            except ValueError:  # Feb 29
                return today.replace(year=today.year - n, day=28)

        oldest = years_ago(30)
        youngest = years_ago(18) - timedelta(days=1)
        return oldest + timedelta(days=random.randint(0, (youngest - oldest).days))

    async def _visible(self, loc, timeout: int = 300) -> bool:
        try:
            return await loc.first.is_visible(timeout=timeout)
        except Exception:
            return False

    async def _pick_dropdown(self, label: str, value: str) -> bool:
        """Select `value` in the Month/Day/Year dropdown of the birthday form."""
        page = self.page
        # native <select>, just in case
        native = page.locator(f"select[name*='{label}' i], select[aria-label*='{label}' i]")
        if await native.count():
            try:
                await native.first.select_option(label=value)
                return True
            except Exception:
                pass
        # TikTok's custom combobox: a div labelled "Month"/"Day"/"Year" that opens a listbox
        trigger = (
            page.locator(f"[aria-label^='{label}' i]")
            .or_(page.get_by_text(label, exact=True))
            .locator("visible=true")
            .first
        )
        try:
            await trigger.click(timeout=3000)
        except Exception:
            return False
        await human_pause(0.3, 0.7)
        exact = re.compile(rf"^\s*{re.escape(value)}\s*$")
        option = (
            page.get_by_role("option", name=exact)
            .or_(page.locator(f"[id^='{label}-options-item']").filter(has_text=exact))
            .or_(page.locator("[role='listbox'] *").filter(has_text=exact))
            .first
        )
        try:
            await option.scroll_into_view_if_needed(timeout=3000)
            await option.click(timeout=3000)
            await human_pause(0.3, 0.7)
            return True
        except Exception:
            await page.keyboard.press("Escape")
            return False

    async def handle_login_gate(self) -> None:
        """
        Sometimes TikTok shows "Log in to TikTok" right after opening a page. Clicking "Skip"
        leads to "When's your birthday?" – fill it with a random date (age 18–30) and press Next.
        """
        page = self.page
        login_title = page.get_by_text(self.LOGIN_MODAL_RE)
        if await self._visible(login_title):
            skip = (
                page.get_by_role("button", name=re.compile(r"^\s*Skip\s*$", re.I))
                .or_(page.get_by_text("Skip", exact=True))
                .locator("visible=true")
                .first
            )
            try:
                log("Login modal detected – clicking 'Skip'")
                await skip.click(timeout=3000)
                await human_pause(1.0, 2.0)
            except Exception as e:
                log(f"  could not click 'Skip': {e}")

        birthday_title = page.get_by_text(self.BIRTHDAY_RE)
        if not await self._visible(birthday_title, timeout=1500):
            return
        bd = self.random_birthdate()
        log(f"Birthday form detected – entering {bd.isoformat()}")
        ok = True
        for label, value in (("Month", self.MONTHS[bd.month - 1]), ("Day", str(bd.day)), ("Year", str(bd.year))):
            if not await self._pick_dropdown(label, value):
                log(f"  could not select {label}={value}")
                ok = False
        next_btn = (
            page.get_by_role("button", name=re.compile(r"^\s*Next\s*$", re.I))
            .locator("visible=true")
            .first
        )
        try:
            await next_btn.click(timeout=5000)
            await human_pause(1.5, 2.5)
        except Exception as e:
            log(f"  could not click 'Next' (fields filled: {ok}): {e}")
            return
        if await self._visible(birthday_title, timeout=500):
            log("  birthday form is still visible after 'Next'")
        else:
            log("  birthday form submitted")
        # whatever modal follows (e.g. sign-up options) – close it
        await self.close_popups()

    # "What would you like to watch on TikTok?" (interests picker) 
    INTERESTS_RE = re.compile(r"What would you like to watch", re.I)

    async def close_interests_modal(self) -> None:
        page = self.page
        title = page.get_by_text(self.INTERESTS_RE)
        if not await self._visible(title):
            return
        log("Interests modal detected – closing it")
        # the dialog = closest container of the title that also has the close (X) button
        close_sel = ("[data-e2e*='close' i], [aria-label*='close' i], [aria-label*='закрыть' i], "
                     "[class*='CloseButton' i], [class*='close-button' i]")
        dialog = (
            page.locator("[role='dialog'], [aria-modal='true'], div[class*='modal' i]")
            .filter(has=title)
            .last  # innermost match
        )
        close = (
            dialog.locator(close_sel)
            .or_(page.locator(close_sel).filter(has=page.locator("svg")))
            .locator("visible=true")
            .first
        )
        try:
            await close.click(timeout=3000)
        except Exception:
            await page.keyboard.press("Escape")
        await human_pause(0.8, 1.5)
        if await self._visible(title, timeout=300):
            log("  interests modal is still visible")

    async def handle_modals(self) -> None:
        await self.handle_login_gate()
        await self.close_interests_modal()

    async def any_modal_visible(self) -> bool:
        for rx in (self.LOGIN_MODAL_RE, self.BIRTHDAY_RE, self.INTERESTS_RE):
            if await self._visible(self.page.get_by_text(rx), timeout=100):
                return True
        return False

    async def settle(self) -> None:
        await self.wait_captcha()
        await self.handle_modals()
        await self.close_popups()

    async def wait_until(self, predicate, timeout: float, step: float = 0.5) -> bool:
        deadline = asyncio.get_event_loop().time() + timeout
        last_gate_check = 0.0
        while asyncio.get_event_loop().time() < deadline:
            if predicate():
                return True
            await self.wait_captcha()
            now = asyncio.get_event_loop().time()
            if now - last_gate_check > 3:  # login / interests modals may pop up while we wait
                last_gate_check = now
                if await self.any_modal_visible():
                    await self.handle_modals()
            await asyncio.sleep(step)
        return predicate()

    async def open_home(self) -> None:
        log(f"Opening {BASE_URL}")
        await self.page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60_000)
        await human_pause(2.5, 4.0)
        await self.settle()

    async def search(self, keyword: str) -> None:
        page = self.page
        log(f"Searching for '{keyword}' via search UI")
        input_selectors = [
            "input[data-e2e='search-user-input']",
            "input[type='search']",
            "input[name='q']",
            "input[placeholder*='Search' i]",
            "input[placeholder*='Поиск' i]",
        ]
        visible_input = page.locator(", ".join(input_selectors)).locator("visible=true").first
        search_input = None
        for _ in range(3):
            try:
                await visible_input.wait_for(state="visible", timeout=3000)
                search_input = visible_input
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
                await self.settle()

        if search_input:
            await search_input.click()
            await search_input.fill("")
            await search_input.type(keyword, delay=random.randint(80, 160))
            await human_pause(0.5, 1.0)
            await search_input.press("Enter")
            try:
                await page.wait_for_url(re.compile(r"/search"), timeout=15_000)
            except PWTimeout:
                search_input = None

        if not search_input:
            log("Search field not found/unused – navigating to the search URL instead")
            await page.goto(f"{BASE_URL}/search?q={quote(keyword)}", wait_until="domcontentloaded")

        await human_pause(2.0, 3.5)
        await self.settle()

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
        clicked = False
        try:
            await tab.wait_for(state="visible", timeout=15_000)
            await human_pause(0.5, 1.2)
            await tab.click()
            clicked = True
        except PWTimeout:
            pass
        if not clicked:
            log("Videos tab not found – navigating to /search/video directly")
            await page.goto(f"{BASE_URL}/search/video?q={quote(keyword)}", wait_until="domcontentloaded")

        need = self.args.videos
        ok = await self.wait_until(lambda: len(self.api.search_items) >= need, timeout=30)
        # scroll the results grid to trigger the next API page if the first one was too small
        scrolls = 0
        while not ok and scrolls < 6:
            await page.mouse.wheel(0, 2500)
            scrolls += 1
            ok = await self.wait_until(lambda: len(self.api.search_items) >= need, timeout=8)

        if len(self.api.search_items) < need and self.api.general_items:
            log("Not enough items from Videos API, adding items from the Top tab API response")
            self.api._add_search_items(self.api.general_items, "search_general_full")

        if not self.api.search_items:
            raise RuntimeError("No search results were intercepted from the API")
        log(f"Got {len(self.api.search_items)} videos from API, using first {need}")

    async def collect_comments(self, video: dict) -> None:
        page = self.page
        vid = video["video_id"]
        need = self.args.comments
        log(f"Opening video {video['position']}: {video['video_url']}")

        await page.goto(video["video_url"], wait_until="domcontentloaded", timeout=60_000)
        await human_pause(2.0, 3.5)
        await self.settle()

        got = lambda: vid in self.api.comment_meta  # noqa: E731
        if not await self.wait_until(got, timeout=12):
            # in some layouts the comment panel opens only after clicking the comment icon
            for sel in ("[data-e2e='comment-icon']", "[data-e2e='browse-comment-icon']",
                        "button[aria-label*='comment' i]"):
                try:
                    loc = page.locator(sel).first
                    if await loc.is_visible(timeout=1000):
                        await loc.click()
                        break
                except Exception:
                    pass
            await self.wait_until(got, timeout=15)

        # load more pages of comments by scrolling the comment list (navigation only)
        tries = 0
        while (
            vid in self.api.comment_meta
            and len(self.api.comments.get(vid, [])) < need
            and self.api.comment_meta[vid]["has_more"]
            and tries < 8
        ):
            before = len(self.api.comments.get(vid, []))
            try:
                last = page.locator("[data-e2e='comment-level-1']").last
                await last.scroll_into_view_if_needed(timeout=3000)
                await last.hover(timeout=2000)
            except Exception:
                pass
            await page.mouse.wheel(0, 3000)
            await self.wait_until(lambda: len(self.api.comments.get(vid, [])) > before, timeout=6)
            tries += 1

        n = len(self.api.comments.get(vid, []))
        if vid not in self.api.comment_meta:
            log(f"  no comment API response for video {vid} (comments may be disabled)")
        else:
            log(f"  collected {min(n, need)} comments for video {vid}")

    async def run(self) -> dict:
        a = self.args
        async with async_playwright() as pw:
            launch_kwargs = dict(
                headless=a.headless,
                locale="en-US",
                viewport={"width": 1440, "height": 900},
                args=["--disable-blink-features=AutomationControlled"],
                ignore_default_args=["--enable-automation"],
            )
            if a.channel:
                launch_kwargs["channel"] = a.channel
            context: BrowserContext = await pw.chromium.launch_persistent_context(
                a.profile_dir, **launch_kwargs
            )
            await context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            self.page = context.pages[0] if context.pages else await context.new_page()

            # network interception: every response goes through the collector
            self.page.on("response", lambda r: asyncio.ensure_future(self.api.on_response(r)))

            if a.solve_captcha:
                self.solver = RotateCaptchaSolver(log, attempts=a.captcha_attempts)

            try:
                await self.open_home()
                await self.search(a.keyword)
                await self.open_videos_tab(a.keyword)

                videos = [
                    normalize_video(self.api.item_details.get(str(it.get("id")), it), i + 1)
                    for i, it in enumerate(self.api.search_items[: a.videos])
                ]
                for v in videos:
                    try:
                        await self.collect_comments(v)
                    except RuntimeError:
                        raise
                    except Exception as e:  # keep going with the other videos
                        log(f"  error while collecting comments for {v['video_id']}: {e}")
                    await human_pause(1.5, 3.0)
            finally:
                await context.close()

        # re-normalize: /api/item/detail/ responses (if any) arrive while the video pages are open
        videos = [
            normalize_video(self.api.item_details.get(v["video_id"])
                            or next(it for it in self.api.search_items if str(it.get("id")) == v["video_id"]),
                            v["position"])
            for v in videos
        ]
        result_videos = []
        for v in videos:
            vid = v["video_id"]
            raw_comments = self.api.comments.get(vid, [])[: a.comments]
            meta = self.api.comment_meta.get(vid, {})
            v["comments_info"] = {
                "total_on_video": meta.get("total"),
                "collected": len(raw_comments),
                "has_more": meta.get("has_more"),
                "source_api": COMMENT_API if meta else None,
            }
            v["comments"] = []
            for i, c in enumerate(raw_comments):
                nc = normalize_comment(c, i + 1)
                if not a.no_raw:
                    nc["raw_api"] = c
                v["comments"].append(nc)
            if not a.no_raw:
                v["raw_api"] = self.api.item_details.get(vid) or next(
                    it for it in self.api.search_items if str(it.get("id")) == vid
                )
            result_videos.append(v)

        return {
            "meta": {
                "keyword": a.keyword,
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "search_tab": "Videos",
                "videos_requested": a.videos,
                "videos_collected": len(result_videos),
                "comments_per_video_requested": a.comments,
                "data_sources": {
                    "videos": self.api.search_source and (
                        SEARCH_VIDEO_API if self.api.search_source == "search_item_full" else SEARCH_GENERAL_API
                    ),
                    "comments": COMMENT_API,
                },
                "search_api_page_meta": self.api.search_raw_pages[:1],
            },
            "videos": result_videos,
        }


# CLI
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Collect TikTok search videos + comments via API interception")
    p.add_argument("-k", "--keyword", default="travel", help="search keyword (default: travel)")
    p.add_argument("-n", "--videos", type=int, default=5, help="number of videos (default: 5)")
    p.add_argument("-c", "--comments", type=int, default=20, help="comments per video (default: 20)")
    p.add_argument("-o", "--output", default="output/result.json", help="output JSON path")
    p.add_argument("--headless", action="store_true", help="run without a visible window (captcha is more likely)")
    p.add_argument("--channel", default=None, help="browser channel, e.g. 'chrome' to use installed Google Chrome")
    p.add_argument("--profile-dir", default=".browser_profile", help="persistent browser profile directory")
    p.add_argument("--captcha-timeout", type=int, default=300, help="seconds to wait for manual captcha solving")
    p.add_argument("--solve_captcha", "--solve-captcha", type=str2bool, nargs="?", const=True, default=False,
                   help="solve the rotate captcha automatically, e.g. --solve_captcha=True")
    p.add_argument("--captcha-attempts", type=int, default=3,
                   help="automatic attempts per captcha before falling back to manual solving (default: 3)")
    p.add_argument("--no-raw", action="store_true",
                   help="do not store the full raw API objects (raw_api) next to the normalized fields")
    p.add_argument("--dump-raw", action="store_true", help="save every intercepted API response to output/raw_responses/")
    return p.parse_args()


def str2bool(v: str) -> bool:
    if v.lower() in ("1", "true", "yes", "y", "on"):
        return True
    if v.lower() in ("0", "false", "no", "n", "off"):
        return False
    raise argparse.ArgumentTypeError(f"expected True/False, got {v!r}")


def main() -> None:
    args = parse_args()
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    result = asyncio.run(Scraper(args).run())
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    total_comments = sum(len(v["comments"]) for v in result["videos"])
    log(f"Done: {len(result['videos'])} videos, {total_comments} comments -> {out}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
