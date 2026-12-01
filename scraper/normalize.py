"""
Conversion of raw API objects (search itemStruct, comment) into the output format.

All public information about the video/comment is extracted; skipped are only fields that describe
the current (guest) viewer – digged, collected, user_digged – and internal ranking/tracking data.
"""
from __future__ import annotations

from typing import Any

from .config import BASE_URL
from .utils import first_url, to_int, ts_to_iso


def _str(v: Any) -> str | None:
    """Empty strings from the API -> None."""
    return v if isinstance(v, str) and v else None


def _profile_url(unique_id: str | None) -> str | None:
    return f"{BASE_URL}/@{unique_id}" if unique_id else None


def video_url(item: dict) -> str:
    is_photo = bool((item.get("imagePost") or {}).get("images"))
    unique_id = (item.get("author") or {}).get("uniqueId")
    return f"{BASE_URL}/@{unique_id}/{'photo' if is_photo else 'video'}/{item.get('id')}"


# --------------------------------------------------------------------------- video
def normalize_video(item: dict, position: int) -> dict:
    stats = item.get("stats") or {}
    stats_v2 = item.get("statsV2") or {}
    text_extra = item.get("textExtra") or []

    def stat(key: str) -> int | None:
        """Prefer the string counters from statsV2 (more precise), fall back to stats."""
        return to_int(stats_v2.get(key, stats.get(key)))

    images = _images(item)
    return {
        "position": position,
        "video_id": str(item.get("id")),
        "video_url": video_url(item),
        "type": "photo" if images else "video",
        "description": item.get("desc"),
        "create_time": item.get("createTime"),
        "create_time_iso": ts_to_iso(item.get("createTime")),
        "text_language": _str(item.get("textLanguage")),
        "author": _video_author(item),
        "stats": {
            "likes": stat("diggCount"),
            "comments": stat("commentCount"),
            "views": stat("playCount"),
            "shares": stat("shareCount"),
            "saves": stat("collectCount"),
            "reposts": stat("repostCount"),
        },
        "media": _media(item.get("video") or {}, images),
        "music": _music(item.get("music") or {}),
        "hashtags": _hashtags(item),
        "mentions": [t["userUniqueId"] for t in text_extra if t.get("userUniqueId")],
        "stickers_text": [t for s in item.get("stickersOnItem") or [] for t in s.get("stickerText") or []],
        "effects": [{"id": e.get("ID"), "name": e.get("name")} for e in item.get("effectStickers") or []],
        "anchors": [
            {
                "type": a.get("type"),
                "keyword": _str(a.get("keyword")),
                "description": _str(a.get("description")),
                "url": _str(a.get("schema")),
            }
            for a in item.get("anchors") or []
        ],
        "location": _poi(item.get("poi")),
        "location_created": _str(item.get("locationCreated")),  # country code; sent with video details
        "suggested_words": _suggested_words(item),
        "diversification_labels": item.get("diversificationLabels") or [],  # e.g. ["Travel"]
        "playlist_id": _str(item.get("playlistId")),
        "category_type": item.get("CategoryType"),
        "ai_generated_label": _str(item.get("AIGCDescription")),  # text of the "AI-generated" label, if any
        "flags": {
            "is_ad": item.get("isAd"),
            "is_private": item.get("privateItem"),
            "is_secret": item.get("secret"),
            "for_friends_only": item.get("forFriend"),
            "is_original": item.get("originalItem"),
            "is_official": item.get("officalItem"),
            "is_reviewing": item.get("isReviewing"),
            "comments_disabled": item.get("itemCommentStatus") not in (None, 0),
            "duet_enabled": item.get("duetEnabled"),
            "stitch_enabled": item.get("stitchEnabled"),
            "share_enabled": item.get("shareEnabled"),
            "can_repost": (item.get("item_control") or {}).get("can_repost"),
            "ad_authorization": item.get("adAuthorization"),
            "text_translatable": item.get("textTranslatable"),
        },
    }


def _video_author(item: dict) -> dict:
    author = item.get("author") or {}
    stats = {**(item.get("authorStats") or {}), **(item.get("authorStatsV2") or {})}
    unique_id = author.get("uniqueId")
    return {
        "id": author.get("id"),
        "unique_id": unique_id,
        "nickname": author.get("nickname"),
        "sec_uid": author.get("secUid"),
        "profile_url": _profile_url(unique_id),
        "signature": _str(author.get("signature")),
        "verified": author.get("verified"),
        "private_account": author.get("privateAccount"),
        "avatar_larger": author.get("avatarLarger"),
        "avatar_medium": author.get("avatarMedium"),
        "avatar_thumb": author.get("avatarThumb"),
        "followers": to_int(stats.get("followerCount")),
        "following": to_int(stats.get("followingCount")),
        "total_likes": to_int(stats.get("heartCount") or stats.get("heart")),
        "videos_count": to_int(stats.get("videoCount")),
        "liked_videos_count": to_int(stats.get("diggCount")),
        "friends_count": to_int(stats.get("friendCount")),
        "settings": {  # 0 = everyone
            "comments": author.get("commentSetting"),
            "duet": author.get("duetSetting"),
            "stitch": author.get("stitchSetting"),
            "download": author.get("downloadSetting"),
        },
        "ftc": author.get("ftc"),
        "is_embed_banned": author.get("isEmbedBanned"),
    }


def _images(item: dict) -> list[dict]:
    """Images of a photo post (empty for regular videos)."""
    images = []
    for img in (item.get("imagePost") or {}).get("images") or []:
        urls = (img.get("imageURL") or {}).get("urlList") or []
        images.append({"url": urls[0] if urls else None, "all_urls": urls,
                       "width": img.get("imageWidth"), "height": img.get("imageHeight")})
    return images


def _media(video: dict, images: list[dict]) -> dict:
    volume = video.get("volumeInfo") or {}
    cla = video.get("claInfo") or {}
    return {
        "cover": _str(video.get("cover")),
        "origin_cover": _str(video.get("originCover")),
        "dynamic_cover": _str(video.get("dynamicCover")),
        "zoom_covers": video.get("zoomCover") or {},
        "play_url": _str(video.get("playAddr")),
        "download_url": _str(video.get("downloadAddr")),
        "video_uri": _str(video.get("videoID")),
        "duration_sec": video.get("duration"),
        "width": video.get("width"),
        "height": video.get("height"),
        "ratio": video.get("ratio"),
        "definition": video.get("definition"),
        "format": video.get("format"),
        "codec": video.get("codecType"),
        "bitrate": video.get("bitrate"),
        "size_bytes": video.get("size"),
        "video_quality": video.get("videoQuality"),
        "vq_score": _str(video.get("VQScore")),
        "loudness": volume.get("Loudness"),
        "peak": volume.get("Peak"),
        "has_original_audio": cla.get("hasOriginalAudio"),
        "auto_caption_enabled": cla.get("enableAutoCaption"),
        "bitrate_variants": [
            {
                "gear": b.get("GearName"),
                "quality_type": b.get("QualityType"),
                "bitrate": b.get("Bitrate"),
                "codec": b.get("CodecType"),
                "width": (b.get("PlayAddr") or {}).get("Width"),
                "height": (b.get("PlayAddr") or {}).get("Height"),
                "size_bytes": (b.get("PlayAddr") or {}).get("DataSize"),
                "url": ((b.get("PlayAddr") or {}).get("UrlList") or [None])[0],
            }
            for b in video.get("bitrateInfo") or []
        ],
        "subtitles": [
            {"language": s.get("LanguageCodeName"), "format": s.get("Format"), "url": s.get("Url")}
            for s in video.get("subtitleInfos") or []
        ],
        "images": images,
    }


def _music(music: dict) -> dict:
    return {
        "id": music.get("id"),
        "title": music.get("title"),
        "author": music.get("authorName"),
        "album": _str(music.get("album")),
        "original": music.get("original"),
        "duration_sec": music.get("duration"),
        "is_copyrighted": music.get("isCopyrighted"),
        "is_private": music.get("private"),
        "play_url": _str(music.get("playUrl")),
        "cover": _str(music.get("coverLarge") or music.get("coverMedium") or music.get("coverThumb")),
    }


def _hashtags(item: dict) -> list[dict]:
    """Hashtags from the description (textExtra) and the challenges list, deduplicated by name."""
    tags: dict[str, dict] = {}
    for t in item.get("textExtra") or []:
        if t.get("hashtagName"):
            tags.setdefault(t["hashtagName"], {"id": _str(t.get("hashtagId")), "name": t["hashtagName"]})
    for ch in item.get("challenges") or []:
        if ch.get("title"):
            tag = tags.setdefault(ch["title"], {"id": _str(ch.get("id")), "name": ch["title"]})
            tag["id"] = tag["id"] or _str(ch.get("id"))
    return list(tags.values())


def _poi(poi: dict | None) -> dict | None:
    if not poi:
        return None
    return {
        "id": _str(poi.get("id")),
        "name": _str(poi.get("name")),
        "address": _str(poi.get("address")),
        "city": _str(poi.get("city")),
        "region": _str(poi.get("fatherPoiName")),
        "province": _str(poi.get("province")),
        "country": _str(poi.get("country")),
        "category": _str(poi.get("category") or poi.get("ttTypeNameSuper")),
        "type": _str(poi.get("ttTypeNameTiny")),
    }


def _suggested_words(item: dict) -> list[str]:
    """Search suggestions TikTok shows under the video, as a flat list of unique words."""
    words: list[str] = []
    for block in (item.get("videoSuggestWordsList") or {}).get("video_suggest_words_struct") or []:
        for w in block.get("words") or []:
            if w.get("word") and w["word"] not in words:
                words.append(w["word"])
    return words


# --------------------------------------------------------------------------- comment
def normalize_comment(c: dict, position: int) -> dict:
    user = c.get("user") or {}
    unique_id = user.get("unique_id")
    labels = c.get("label_list") or []
    return {
        "position": position,
        "comment_id": str(c.get("cid")),
        "video_id": str(c.get("aweme_id")),
        "text": c.get("text"),
        "create_time": c.get("create_time"),
        "create_time_iso": ts_to_iso(c.get("create_time")),
        "language": _str(c.get("comment_language")),
        "likes": c.get("digg_count"),
        "reply_count": c.get("reply_comment_total"),
        "author": {
            "uid": user.get("uid"),
            "unique_id": unique_id,
            "nickname": user.get("nickname"),
            "sec_uid": user.get("sec_uid"),
            "profile_url": _profile_url(unique_id),
            "avatar": first_url(user.get("avatar_thumb")),
            "custom_verify": _str(user.get("custom_verify")),
            "enterprise_verify_reason": _str(user.get("enterprise_verify_reason")),
            "is_video_author": any((lbl or {}).get("type") == 1 for lbl in labels),
        },
        "labels": [lbl["text"] for lbl in labels if (lbl or {}).get("text")],  # e.g. "Liked by creator"
        "is_liked_by_author": c.get("is_author_digged"),
        "is_pinned": bool(c.get("stick_position")),
        "is_pinned_by_author": c.get("author_pin"),
        "is_translatable": c.get("is_comment_translatable"),
        "mentions": [t["user_id"] for t in c.get("text_extra") or [] if t.get("user_id")],
        "images": [
            {
                "url": first_url(img.get("origin_url")),
                "width": (img.get("origin_url") or {}).get("width"),
                "height": (img.get("origin_url") or {}).get("height"),
            }
            for img in c.get("image_list") or []
        ],
        "sticker_url": first_url(
            ((c.get("cmt_sticker_struct") or {}).get("static_url") or {}).get("high_resolution_url")
        ),
        "share_url": _str((c.get("share_info") or {}).get("url")),
        "status": c.get("status"),
        "reply_preview": [
            {
                "comment_id": str(r.get("cid")),
                "text": r.get("text"),
                "author_unique_id": (r.get("user") or {}).get("unique_id"),
                "create_time_iso": ts_to_iso(r.get("create_time")),
                "likes": r.get("digg_count"),
            }
            for r in c.get("reply_comment") or []
        ],
    }
