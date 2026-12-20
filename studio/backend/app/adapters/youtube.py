from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from .base import YtDlpAdapterBase


class YouTubeAdapter(YtDlpAdapterBase):
    platform = "youtube"
    preferred_sub_langs = ("zh-Hans", "zh-CN", "zh", "en")

    def can_handle(self, url: str) -> bool:
        low = url.strip().lower()
        return "youtube.com" in low or "youtu.be" in low

    def normalize_url(self, url: str) -> str:
        u = url.strip()
        try:
            parsed = urlparse(u)
            host = parsed.netloc.lower()
            if "youtu.be" in host:
                vid = parsed.path.strip("/").split("/")[0]
                if vid:
                    return f"https://www.youtube.com/watch?v={vid}"
            if "youtube.com" in host:
                qs = parse_qs(parsed.query)
                if qs.get("v"):
                    return f"https://www.youtube.com/watch?v={qs['v'][0]}"
                m = re.match(r"^/(?:shorts|live)/([A-Za-z0-9_-]+)", parsed.path)
                if m:
                    return f"https://www.youtube.com/watch?v={m.group(1)}"
        except Exception:
            pass
        return u
