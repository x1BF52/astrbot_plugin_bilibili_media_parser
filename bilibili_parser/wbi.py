"""Bilibili WBI request signing helpers.

Reference: Bilibili web frontend WBI signature algorithm (mixin key + MD5).
Kept free of AstrBot imports for direct unit testing.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any
from urllib.parse import quote, urlencode

MIXIN_KEY_ENC_TAB: tuple[int, ...] = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
)

_WBI_FILTER_CHARS = frozenset("!'()*")


def extract_wbi_key(url: str) -> str:
    """Extract the filename stem from a Bilibili WBI img_url or sub_url."""
    text = str(url or "").strip()
    if not text:
        return ""
    filename = text.rsplit("/", 1)[-1]
    return filename.split(".", 1)[0]


def mixin_key_from_urls(img_url: str, sub_url: str) -> str:
    """Derive the 32-character WBI mixin key from nav wbi_img URLs."""
    raw = extract_wbi_key(img_url) + extract_wbi_key(sub_url)
    if len(raw) < max(MIXIN_KEY_ENC_TAB) + 1:
        return ""
    return "".join(raw[index] for index in MIXIN_KEY_ENC_TAB)[:32]


def sign_wbi_params(
    params: dict[str, Any],
    mixin_key: str,
    *,
    now: int | None = None,
) -> dict[str, str]:
    """Return a new sorted parameter dict signed with ``wts`` and ``w_rid``."""
    timestamp = int(time.time()) if now is None else int(now)
    cleaned: dict[str, str] = {}
    for key, value in params.items():
        if value is None:
            continue
        str_value = "".join(
            ch for ch in str(value) if ch not in _WBI_FILTER_CHARS
        )
        cleaned[str(key)] = str_value
    cleaned["wts"] = str(timestamp)
    sorted_params = dict(sorted(cleaned.items()))
    query = urlencode(sorted_params, quote_via=quote)
    w_rid = hashlib.md5((query + mixin_key).encode()).hexdigest()
    sorted_params["w_rid"] = w_rid
    return sorted_params
