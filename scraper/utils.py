"""Small helpers shared by the modules."""
from __future__ import annotations

import asyncio
import random
from datetime import date, datetime, timedelta, timezone
from typing import Any

from playwright.async_api import Locator


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def to_int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def ts_to_iso(ts: Any) -> str | None:
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts > 0 else None


def first_url(obj: Any) -> str | None:
    """Image objects in the comment API look like {"url_list": [...]}."""
    if isinstance(obj, dict):
        urls = obj.get("url_list") or obj.get("urlList")
        if urls:
            return urls[0]
    return None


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


async def human_pause(a: float = 0.6, b: float = 1.6) -> None:
    await asyncio.sleep(random.uniform(a, b))


async def is_visible(loc: Locator) -> bool:
    try:
        return await loc.first.is_visible()
    except Exception:
        return False
