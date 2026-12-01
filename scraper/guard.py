"""Everything that can block the page: captcha, login/birthday/interests modals, cookie banners."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Callable

from playwright.async_api import Page

from .captcha_solver import RotateCaptchaSolver
from .config import (
    BIRTHDAY_RE,
    CAPTCHA_SELECTOR,
    CLOSE_BUTTON_SELECTOR,
    INTERESTS_RE,
    LOGIN_MODAL_RE,
    MONTHS,
)
from .utils import human_pause, is_visible, log, random_birthdate


class CaptchaTimeout(RuntimeError):
    """The captcha was not solved in time – the run cannot continue."""


class PageGuard:
    def __init__(self, page: Page, solver: RotateCaptchaSolver | None, captcha_timeout: int) -> None:
        self.page = page
        self.solver = solver
        self.captcha_timeout = captcha_timeout

    async def settle(self) -> None:
        """Deal with everything that can block the page after a navigation step."""
        await self.wait_captcha()
        await self.handle_modals()
        await self.close_popups()

    async def wait_until(self, predicate: Callable[[], bool], timeout: float, step: float = 0.5) -> bool:
        """Wait for intercepted data, handling captcha and modals that pop up meanwhile."""
        deadline = time.monotonic() + timeout
        next_modal_check = 0.0
        while time.monotonic() < deadline:
            if predicate():
                return True
            await self.wait_captcha()
            if time.monotonic() >= next_modal_check:
                next_modal_check = time.monotonic() + 3
                if await self.any_modal_visible():
                    await self.handle_modals()
            await asyncio.sleep(step)
        return predicate()

    # ---- captcha ------------------------------------------------------------------
    async def captcha_visible(self) -> bool:
        return await is_visible(self.page.locator(CAPTCHA_SELECTOR))

    async def wait_captcha(self) -> None:
        """
        If a captcha is visible: try to solve it automatically (--solve_captcha=True),
        otherwise / on failure wait until the user solves it manually in the browser window.
        """
        if not await self.captcha_visible():
            return
        if self.solver:
            await human_pause(1.0, 2.0)  # let the challenge images load
            if await self.solver.solve(self.page, self.captcha_visible):
                log("Captcha solved automatically, continuing.")
                await human_pause(1.0, 2.0)
                return
            if not await self.captcha_visible():
                return
            log("Automatic captcha solving failed – falling back to manual solving.")
        log("!!! CAPTCHA detected. Please solve it manually in the browser window. "
            f"Waiting up to {self.captcha_timeout}s ...")
        deadline = time.monotonic() + self.captcha_timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(1.5)
            if not await self.captcha_visible():
                log("Captcha solved, continuing.")
                await human_pause(1.0, 2.0)
                return
        raise CaptchaTimeout("Captcha was not solved in time")

    # ---- modals -------------------------------------------------------------------
    async def any_modal_visible(self) -> bool:
        for rx in (LOGIN_MODAL_RE, BIRTHDAY_RE, INTERESTS_RE):
            if await is_visible(self.page.get_by_text(rx)):
                return True
        return False

    async def handle_modals(self) -> None:
        await self.handle_login_gate()
        await self.close_interests_modal()

    async def handle_login_gate(self) -> None:
        """"Log in to TikTok" -> Skip -> "When's your birthday?" -> random date (age 18–30) -> Next."""
        page = self.page
        birthday_title = page.get_by_text(BIRTHDAY_RE)
        if await is_visible(page.get_by_text(LOGIN_MODAL_RE)):
            log("Login modal detected – clicking 'Skip'")
            skip = (
                page.get_by_role("button", name=re.compile(r"^\s*Skip\s*$", re.I))
                .or_(page.get_by_text("Skip", exact=True))
                .locator("visible=true")
                .first
            )
            try:
                await skip.click(timeout=3000)
                await birthday_title.first.wait_for(state="visible", timeout=3000)
            except Exception as e:
                log(f"  'Skip' did not lead to the birthday form: {e}")
        if not await is_visible(birthday_title):
            return
        bd = random_birthdate()
        log(f"Birthday form detected – entering {bd.isoformat()}")
        for label, value in (("Month", MONTHS[bd.month - 1]), ("Day", str(bd.day)), ("Year", str(bd.year))):
            if not await self._pick_dropdown(label, value):
                log(f"  could not select {label}={value}")
        next_btn = page.get_by_role("button", name=re.compile(r"^\s*Next\s*$", re.I)).locator("visible=true")
        try:
            await next_btn.first.click(timeout=5000)
            await human_pause(1.5, 2.5)
        except Exception as e:
            log(f"  could not click 'Next': {e}")
            return
        if await is_visible(birthday_title):
            log("  birthday form is still visible after 'Next'")
        await self.close_popups()  # whatever modal follows (e.g. sign-up options)

    async def _pick_dropdown(self, label: str, value: str) -> bool:
        """Select `value` in the Month/Day/Year dropdown of the birthday form."""
        page = self.page
        native = page.locator(f"select[name*='{label}' i], select[aria-label*='{label}' i]")
        if await native.count():
            try:
                await native.first.select_option(label=value)
                return True
            except Exception:
                pass
        # TikTok's custom combobox: an element labelled "Month"/"Day"/"Year" that opens a listbox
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

    async def close_interests_modal(self) -> None:
        """"What would you like to watch on TikTok?" – close it with the X button (or Escape)."""
        page = self.page
        title = page.get_by_text(INTERESTS_RE)
        if not await is_visible(title):
            return
        log("Interests modal detected – closing it")
        dialog = (
            page.locator("[role='dialog'], [aria-modal='true'], div[class*='modal' i]")
            .filter(has=title)
            .last  # innermost container with the title
        )
        close = (
            dialog.locator(CLOSE_BUTTON_SELECTOR)
            .or_(page.locator(CLOSE_BUTTON_SELECTOR).filter(has=page.locator("svg")))
            .locator("visible=true")
            .first
        )
        try:
            await close.click(timeout=3000)
        except Exception:
            await page.keyboard.press("Escape")
        await human_pause(0.8, 1.5)
        if await is_visible(title):
            log("  interests modal is still visible")

    # ---- other popups ---------------------------------------------------------------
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
            if await is_visible(loc):
                try:
                    await loc.first.click(timeout=2000)
                    await human_pause(0.4, 0.9)
                except Exception:
                    pass
