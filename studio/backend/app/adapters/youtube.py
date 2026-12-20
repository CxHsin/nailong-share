from __future__ import annotations

from .base import YtDlpAdapterBase


class YouTubeAdapter(YtDlpAdapterBase):
    platform = "youtube"
    preferred_sub_langs = ("zh-Hans", "zh-CN", "zh", "en")

    def can_handle(self, url: str) -> bool:
        low = url.strip().lower()
        return "youtube.com" in low or "youtu.be" in low

    def normalize_url(self, url: str) -> str:
        return url.strip()
