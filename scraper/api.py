"""Network interception: collects JSON bodies of TikTok API responses."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.async_api import Response

from .config import COMMENT_API, ITEM_DETAIL_API, SEARCH_VIDEO_API
from .utils import log


class ApiCollector:
    """Handler for page.on("response"): keeps search results, video details and comments."""

    def __init__(self, dump_dir: Path | None = None) -> None:
        self.search_items: dict[str, dict] = {}        # video id -> itemStruct, in search order
        self.search_pages_meta: list[dict] = []        # search responses without the item list
        self.item_details: dict[str, dict] = {}        # video id -> itemStruct from item/detail
        self.comments: dict[str, dict[str, dict]] = {}  # video id -> {comment id -> comment}, in API order
        self.comment_meta: dict[str, dict] = {}        # video id -> {total, has_more, cursor}
        self.dump_dir = dump_dir
        self._dump_counter = 0

    def item(self, video_id: str) -> dict:
        """The most detailed itemStruct available for the video."""
        return self.item_details.get(video_id) or self.search_items[video_id]

    def comment_list(self, video_id: str) -> list[dict]:
        return list(self.comments.get(video_id, {}).values())

    async def on_response(self, response: Response) -> None:
        url = response.url
        if "tiktok.com/api/" not in url or not any(
            api in url for api in (SEARCH_VIDEO_API, COMMENT_API, ITEM_DETAIL_API)
        ):
            return
        try:
            data = await response.json()
        except Exception:
            return  # empty body / not JSON (e.g. a blocked request)
        if not isinstance(data, dict):
            return
        self._dump(url, data)

        if SEARCH_VIDEO_API in url:
            self._on_search(data)
        elif COMMENT_API in url:
            self._on_comments(url, data)
        elif ITEM_DETAIL_API in url:
            self._on_item_detail(data)

    def _on_search(self, data: dict) -> None:
        items = data.get("item_list") or []
        self.search_pages_meta.append({k: v for k, v in data.items() if k != "item_list"})
        for it in items:
            if it.get("id"):
                self.search_items.setdefault(str(it["id"]), it)
        log(f"  intercepted {SEARCH_VIDEO_API} -> {len(items)} videos "
            f"(total collected: {len(self.search_items)})")

    def _on_comments(self, url: str, data: dict) -> None:
        comments = data.get("comments") or []
        video_id = (parse_qs(urlparse(url).query).get("aweme_id") or [None])[0]
        if not video_id and comments:
            video_id = comments[0].get("aweme_id")
        if not video_id:
            return
        video_id = str(video_id)
        bucket = self.comments.setdefault(video_id, {})
        for c in comments:
            bucket.setdefault(str(c.get("cid")), c)
        self.comment_meta[video_id] = {
            "total": data.get("total"),
            "has_more": bool(data.get("has_more")),
            "cursor": data.get("cursor"),
        }
        log(f"  intercepted {COMMENT_API} for video {video_id} -> {len(comments)} comments "
            f"(collected {len(bucket)}, total on video: {data.get('total')})")

    def _on_item_detail(self, data: dict) -> None:
        item = (data.get("itemInfo") or {}).get("itemStruct")
        if item and item.get("id"):
            self.item_details[str(item["id"])] = item
            log(f"  intercepted {ITEM_DETAIL_API} for video {item['id']}")

    def _dump(self, url: str, data: dict) -> None:
        if not self.dump_dir:
            return
        self._dump_counter += 1
        name = urlparse(url).path.strip("/").replace("/", "_")
        path = self.dump_dir / f"{self._dump_counter:03d}_{name}.json"
        path.write_text(json.dumps({"url": url, "body": data}, ensure_ascii=False, indent=2), "utf-8")
