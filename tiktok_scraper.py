"""
TikTok search scraper: opens tiktok.com, searches a keyword, switches to the "Videos" tab and collects
the first N videos with their first comments.

All data comes from intercepted TikTok API responses (page.on("response")); the HTML is used only
for navigation (clicks, typing, scrolling, popup/captcha detection).

Usage: python tiktok_scraper.py --keyword travel
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from scraper import Scraper
from scraper.utils import log


def str2bool(v: str) -> bool:
    if v.lower() in ("1", "true", "yes", "y", "on"):
        return True
    if v.lower() in ("0", "false", "no", "n", "off"):
        return False
    raise argparse.ArgumentTypeError(f"expected True/False, got {v!r}")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Collect TikTok search videos + comments via API interception")
    p.add_argument("-k", "--keyword", default="travel", help="search keyword (default: travel)")
    p.add_argument("-n", "--videos", type=int, default=5, help="number of videos (default: 5)")
    p.add_argument("-c", "--comments", type=int, default=20, help="comments per video (default: 20)")
    p.add_argument("--comment-attempts", type=int, default=3,
                   help="page loads per video if the comments API response does not arrive (default: 3)")
    p.add_argument("-o", "--output", default="output/result.json", help="output JSON path")
    p.add_argument("--headless", action="store_true", help="run without a visible window (captcha is more likely)")
    p.add_argument("--channel", default=None, help="browser channel, e.g. 'chrome' to use installed Google Chrome")
    p.add_argument("--profile-dir", default=".browser_profile", help="persistent browser profile directory")
    p.add_argument("--captcha-timeout", type=int, default=300, help="seconds to wait for manual captcha solving")
    p.add_argument("--solve_captcha", "--solve-captcha", type=str2bool, nargs="?", const=True, default=False,
                   help="solve the rotate captcha automatically, e.g. --solve_captcha=True")
    p.add_argument("--captcha-attempts", type=int, default=3,
                   help="automatic attempts per captcha before falling back to manual solving (default: 3)")
    p.add_argument("--raw-api", action="store_true",
                   help="also store the full unmodified API objects (raw_api) of videos and comments")
    p.add_argument("--dump-raw", action="store_true",
                   help="save every intercepted API response to <output dir>/raw_responses/")
    return p.parse_args()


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
