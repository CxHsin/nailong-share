from __future__ import annotations

from .base import SourceAdapter
from .bilibili import BilibiliAdapter
from .youtube import YouTubeAdapter

_ADAPTERS: list[SourceAdapter] = [
    BilibiliAdapter(),
    YouTubeAdapter(),
]


def resolve_adapter(url: str) -> SourceAdapter:
    for adapter in _ADAPTERS:
        if adapter.can_handle(url):
            return adapter
    supported = ", ".join(a.platform for a in _ADAPTERS)
    raise ValueError(f"暂不支持该链接来源（当前已注册适配器：{supported}；可在 backend/app/adapters/ 按 SourceAdapter 接口扩展新平台）。")


def list_supported_platforms() -> list[str]:
    return [a.platform for a in _ADAPTERS]
