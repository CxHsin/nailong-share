from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable

from ..adapters import resolve_adapter
from ..config import Settings
from ..models import MediaMetadata


async def run_probe(
    url: str,
    job_dir: Path,
    settings: Settings,
    log: Callable[[str], None],
) -> MediaMetadata:
    adapter = resolve_adapter(url)
    meta = await asyncio.to_thread(
        adapter.probe,
        url,
        job_dir,
        cookies_from_browser=settings.cookies_from_browser,
        cookie_header=settings.bilibili_cookie,
        log=log,
    )
    out_file = job_dir / "01_probe.json"
    out_file.write_text(meta.model_dump_json(indent=2), encoding="utf-8")
    log(f"[probe] Title: {meta.title} | Channel: {meta.channel} | Duration: {meta.duration_label}")
    return meta
