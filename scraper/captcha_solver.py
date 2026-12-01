"""
Automatic solving of the TikTok rotate captcha (inner circle has to be aligned with the outer ring).

The angle is computed locally from a screenshot, no external services are used:
  1. compare the colours just inside and just outside the inner circle border and find the relative
     rotation at which they match;
  2. press the slider, move it a little and measure how many degrees the inner/outer images turn per
     pixel of slider movement (works whatever direction/ratio TikTok uses);
  3. move the slider to the computed position, re-check on screenshots, correct and release.

Other captcha types are not handled here – the scraper falls back to manual solving.
"""
from __future__ import annotations

import asyncio
import io
import math
import random
from typing import Awaitable, Callable

from PIL import Image
from playwright.async_api import Locator, Page

IFRAME_SELECTOR = "iframe[src*='captcha']"
CONTAINER_SELECTORS = [
    "#captcha-verify-container-main-page",
    ".captcha-verify-container",
    ".captcha_verify_container",
    "#captcha_container",
    ".captcha-disable-scroll",
    "div[class*='captcha_verify']",
]
HANDLE_SELECTOR = ", ".join(
    [
        "#captcha_slide_button",
        ".secsdk-captcha-drag-icon",
        "[class*='captcha_verify_slide'] [class*='drag']",
        "div[draggable='true']",
    ]
)


class NotRotateCaptcha(Exception):
    """The visible captcha is not a rotate captcha."""


# helpers
def center(b: dict) -> tuple[float, float]:
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


def norm_angle(a: float) -> float:
    """Normalize an angle to (-180, 180]."""
    a = (a + 180) % 360 - 180
    return 180.0 if a == -180 else a


def ring(img, cx: float, cy: float, radii: list[float], n: int = 360) -> list[tuple[float, float, float]]:
    """Average RGB colour along circles of the given radii, sampled at n angles (clockwise from 3 o'clock)."""
    w, h = img.size
    px = img.load()
    out = []
    for k in range(n):
        a = 2 * math.pi * k / n
        ca, sa = math.cos(a), math.sin(a)
        r_ = g_ = b_ = 0.0
        cnt = 0
        for r in radii:
            x, y = int(round(cx + r * ca)), int(round(cy + r * sa))
            if 0 <= x < w and 0 <= y < h:
                p = px[x, y]
                r_ += p[0]; g_ += p[1]; b_ += p[2]
                cnt += 1
        out.append((r_ / cnt, g_ / cnt, b_ / cnt) if cnt else (0.0, 0.0, 0.0))
    return out


def best_shift(a: list, b: list) -> int:
    """Rotation s (in samples) such that b[k] ≈ a[k - s], i.e. `b` is `a` rotated clockwise by s."""
    n = len(a)
    best_s, best_v = 0, float("inf")
    for s in range(n):
        v = 0.0
        for k in range(n):
            x, y = a[k - s], b[k]
            v += abs(x[0] - y[0]) + abs(x[1] - y[1]) + abs(x[2] - y[2])
            if v >= best_v:
                break
        if v < best_v:
            best_s, best_v = s, v
    return best_s


async def visible(loc: Locator, timeout: int = 300) -> bool:
    try:
        return await loc.first.is_visible(timeout=timeout)
    except Exception:
        return False


# solver
class RotateCaptchaSolver:
    def __init__(self, log: Callable[[str], None], attempts: int = 3) -> None:
        self.log = log
        self.attempts = attempts

    async def solve(self, page: Page, still_visible: Callable[[], Awaitable[bool]]) -> bool:
        """Try to solve the visible captcha. Returns True if it disappeared."""
        for attempt in range(1, self.attempts + 1):
            self.log(f"Solving rotate captcha (attempt {attempt}/{self.attempts})")
            try:
                await self._solve_once(page)
            except NotRotateCaptcha as e:
                self.log(f"  {e}")
                return False
            except Exception as e:
                self.log(f"  could not solve captcha: {e}")
            await asyncio.sleep(random.uniform(2.5, 3.5))
            if not await still_visible():
                return True
            self.log("  captcha is still visible")
            await asyncio.sleep(random.uniform(1.5, 2.5))  # TikTok loads a new challenge
        return False

    # dom 
    async def _root(self, page: Page) -> Locator:
        if await visible(page.locator(IFRAME_SELECTOR)):
            return page.frame_locator(IFRAME_SELECTOR).first.locator("body")
        for sel in CONTAINER_SELECTORS:
            loc = page.locator(sel).locator("visible=true")
            if await visible(loc):
                return loc.first
        raise RuntimeError("captcha container not found")

    async def _images(self, root: Locator) -> list[dict]:
        """Visible captcha images (img/canvas) with their bounding boxes, waiting until loaded."""
        result: list[dict] = []
        for _ in range(20):
            locs = root.locator("img, canvas")
            result, loading = [], False
            for i in range(await locs.count()):
                loc = locs.nth(i)
                try:
                    if not await loc.is_visible():
                        continue
                    box = await loc.bounding_box()
                    loaded = await loc.evaluate(
                        "el => el.tagName !== 'IMG' || (el.complete && el.naturalWidth > 0)")
                except Exception:
                    continue
                if not box or box["width"] < 40 or box["height"] < 40:
                    continue
                loading = loading or not loaded
                result.append({"loc": loc, "box": box})
            if result and not loading:
                return result
            await asyncio.sleep(0.5)
        if not result:
            raise RuntimeError("captcha images not found")
        return result

    @staticmethod
    def _rotate_pair(images: list[dict]) -> tuple[dict, dict] | None:
        """Rotate captcha = two concentric images (outer ring + smaller inner circle)."""
        for a in images:
            for b in images:
                if a is b:
                    continue
                (ax, ay), (bx, by) = center(a["box"]), center(b["box"])
                if abs(ax - bx) < 10 and abs(ay - by) < 10 and b["box"]["width"] < a["box"]["width"] * 0.9:
                    return a, b
        return None

    # solving 
    async def _solve_once(self, page: Page) -> None:
        root = await self._root(page)
        images = await self._images(root)
        handle = root.locator(HANDLE_SELECTOR).locator("visible=true").first
        pair = self._rotate_pair(images)
        if not pair or not await visible(handle):
            raise NotRotateCaptcha("not a rotate captcha – it has to be solved manually")
        outer, inner = pair
        clip = outer["box"]
        icx, icy = center(inner["box"])
        geom = (icx - clip["x"], icy - clip["y"], inner["box"]["width"] / 2, outer["box"]["width"] / 2)

        s0 = await self._ring_state(page, clip, *geom)
        need = best_shift(s0["inner_seam"], s0["outer_seam"])
        self.log(f"  inner circle must turn by {need}° relative to the outer ring")

        handle_box = await handle.bounding_box()
        track_w = await handle.evaluate(
            """el => {
                const w = el.getBoundingClientRect().width;
                let p = el.parentElement;
                while (p && p.getBoundingClientRect().width < w * 3) p = p.parentElement;
                return (p || el).getBoundingClientRect().width;
            }""")
        max_dx = track_w - handle_box["width"]
        sx, sy = await self._press(page, handle)
        try:
            probe = max(10.0, min(30.0, max_dx * 0.12))
            x = await self._move_x(page, sx, sx + probe, sy)
            await asyncio.sleep(0.3)
            s1 = await self._ring_state(page, clip, *geom)
            turn_in = norm_angle(best_shift(s0["inner_tex"], s1["inner_tex"]))
            turn_out = norm_angle(best_shift(s0["outer_tex"], s1["outer_tex"]))
            rate = (turn_in - turn_out) / probe  # relative degrees per pixel
            self.log(f"  calibration: {probe:.0f}px -> inner {turn_in:+.0f}°, outer {turn_out:+.0f}° "
                     f"({rate:+.2f}°/px)")
            if abs(rate) < 0.1:
                raise RuntimeError("moving the slider does not rotate the image")

            remaining = need - (turn_in - turn_out)
            candidates = [probe + (remaining + 360 * k) / rate for k in range(-4, 5)]
            valid = [d for d in candidates if 0 <= d <= max_dx]
            if not valid:
                raise RuntimeError("target position is outside the slider track")
            # prefer continuing forward (as a human would)
            target = min(valid, key=lambda d: (d < probe, abs(d - probe)))
            self.log(f"  moving slider to {target:.0f}px of {max_dx:.0f}px")
            x = await self._move_x(page, x, sx + target, sy)

            for _ in range(2):  # closed-loop correction
                await asyncio.sleep(0.3)
                st = await self._ring_state(page, clip, *geom)
                err = norm_angle(best_shift(st["inner_seam"], st["outer_seam"]))
                if abs(err) <= 2 or abs(err) > 40:  # aligned, or an unreliable estimate
                    break
                nx = min(max(x + err / rate, sx), sx + max_dx)
                self.log(f"  correction: {err:+.0f}° -> {nx - x:+.1f}px")
                x = await self._move_x(page, x, nx, sy)
            await asyncio.sleep(random.uniform(0.2, 0.4))
        finally:
            await page.mouse.up()

    async def _ring_state(self, page: Page, clip: dict, cx: float, cy: float,
                          r_in: float, r_out: float) -> dict:
        """Colour profiles along circles around the inner/outer border (in CSS px of the clip)."""
        png = await page.screenshot(clip=clip)
        img = Image.open(io.BytesIO(png)).convert("RGB")
        k = img.width / clip["width"]  # device pixels per CSS pixel
        cx, cy = cx * k, cy * k
        rad = lambda rs: [r * k for r in rs]  # noqa: E731
        return {
            # just inside / just outside the border – these must match when solved
            "inner_seam": ring(img, cx, cy, rad([r_in - 2, r_in - 3, r_in - 4])),
            "outer_seam": ring(img, cx, cy, rad([r_in + 2, r_in + 3, r_in + 4])),
            # textured bands used to measure how much each image turned
            "inner_tex": ring(img, cx, cy, rad([r_in * 0.5, r_in * 0.65, r_in * 0.8])),
            "outer_tex": ring(img, cx, cy, rad([r_in + (r_out - r_in) * f for f in (0.4, 0.6, 0.8)])),
        }

    # mouse
    async def _press(self, page: Page, handle: Locator) -> tuple[float, float]:
        box = await handle.bounding_box()
        if not box:
            raise RuntimeError("slider handle not found")
        sx, sy = center(box)
        await page.mouse.move(sx - random.uniform(5, 15), sy + random.uniform(-4, 4), steps=4)
        await page.mouse.move(sx, sy, steps=3)
        await page.mouse.down()
        await asyncio.sleep(random.uniform(0.1, 0.25))
        return sx, sy

    async def _move_x(self, page: Page, x0: float, x1: float, y: float) -> float:
        """Human-like horizontal movement: ease-out with slight vertical jitter."""
        steps = max(6, min(40, int(abs(x1 - x0) / 6)))
        for i in range(1, steps + 1):
            ease = 1 - (1 - i / steps) ** 3
            await page.mouse.move(x0 + (x1 - x0) * ease, y + random.uniform(-1.5, 1.5))
            await asyncio.sleep(random.uniform(0.008, 0.03))
        return x1
