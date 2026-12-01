"""Constants: URLs, intercepted API endpoints, selectors and texts of TikTok popups."""
import re

BASE_URL = "https://www.tiktok.com"

# intercepted API endpoints
SEARCH_VIDEO_API = "/api/search/item/full/"  # "Videos" tab of the search results
COMMENT_API = "/api/comment/list/"           # first-level comments of a video
ITEM_DETAIL_API = "/api/item/detail/"        # video details (requested by some page layouts)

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

# modals TikTok shows to guests
LOGIN_MODAL_RE = re.compile(r"^\s*Log in to TikTok\s*$", re.I)
BIRTHDAY_RE = re.compile(r"When.s your birthday", re.I)
INTERESTS_RE = re.compile(r"What would you like to watch", re.I)
CLOSE_BUTTON_SELECTOR = ("[data-e2e*='close' i], [aria-label*='close' i], [aria-label*='закрыть' i], "
                         "[class*='CloseButton' i], [class*='close-button' i]")
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]
