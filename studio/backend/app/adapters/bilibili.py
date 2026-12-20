from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import httpx

from ..models import MediaMetadata
from .base import LogFn, YtDlpAdapterBase

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

FALLBACK_MIRROR_HOSTS = (
    "upos-sz-mirrorcos.bilivideo.com",
    "upos-sz-mirrorhw.bilivideo.com",
    "upos-sz-mirrorali.bilivideo.com",
)


def _expand_mirror_urls(primary_url: str) -> list[str]:
    urls = [primary_url]
    parsed = urlparse(primary_url)
    host = parsed.netloc.lower()
    if "bilivideo" in host or "akamaized.net" in host:
        for mirror in FALLBACK_MIRROR_HOSTS:
            if mirror != host:
                urls.append(urlunparse(parsed._replace(netloc=mirror)))
    return urls


def _stream_download_with_mirrors(
    candidate_urls: list[str],
    dest: Path,
    *,
    cookie_header: str | None = None,
    log: LogFn | None = None,
) -> Path:
    headers = {
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
        "User-Agent": BROWSER_UA,
    }
    if cookie_header:
        c = cookie_header.strip()
        headers["Cookie"] = c if "=" in c else f"SESSDATA={c}"

    tmp_dest = dest.with_suffix(dest.suffix + ".part")
    last_err = "unknown error"
    seen: set[str] = set()

    for raw_url in candidate_urls:
        for url in _expand_mirror_urls(raw_url):
            if url in seen:
                continue
            seen.add(url)
            try:
                with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(20.0, read=60.0)) as client:
                    with client.stream("GET", url, headers=headers) as resp:
                        if resp.status_code not in (200, 206):
                            last_err = f"HTTP {resp.status_code} ({urlparse(url).netloc})"
                            continue
                        with tmp_dest.open("wb") as f:
                            for chunk in resp.iter_bytes(chunk_size=131072):
                                if chunk:
                                    f.write(chunk)
                if tmp_dest.is_file() and tmp_dest.stat().st_size > 10_000:
                    tmp_dest.replace(dest)
                    if log:
                        log(f"[bilibili] Stream downloaded via {urlparse(url).netloc} ({dest.stat().st_size // 1024} KB)")
                    return dest
            except Exception as exc:
                last_err = f"{exc} ({urlparse(url).netloc})"
                if tmp_dest.is_file():
                    tmp_dest.unlink(missing_ok=True)

    raise RuntimeError(f"B 站媒体流下载失败（已尝试多镜像回退）: {last_err}")


class BilibiliAdapter(YtDlpAdapterBase):
    platform = "bilibili"
    preferred_sub_langs = ("zh-Hans", "zh-CN", "zh", "ai-zh")

    _BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")

    def can_handle(self, url: str) -> bool:
        u = url.strip()
        return (
            "bilibili.com" in u.lower()
            or "b23.tv" in u.lower()
            or bool(re.fullmatch(r"BV[0-9A-Za-z]{10}", u))
        )

    def normalize_url(self, url: str) -> str:
        u = url.strip()
        # Canonicalize tracking params (?vd_source=..., ?spm_id_from=...) while preserving multi-part ?p=N
        m = self._BV_RE.search(u)
        if m:
            bv = m.group(1)
            p_match = re.search(r"[?&]p=(\d+)", u)
            suffix = f"?p={p_match.group(1)}" if p_match and p_match.group(1) != "1" else ""
            return f"https://www.bilibili.com/video/{bv}/{suffix}"
        return u

    def _extract_formats(
        self,
        url: str,
        work_dir: Path,
        cookies_from_browser: str | None,
        cookie_header: str | None,
    ) -> list[dict]:
        cmd = self._base_cmd(cookies_from_browser, cookie_header) + ["-J", url]
        res = self._run(cmd, work_dir)
        if res.returncode != 0:
            raise RuntimeError(f"yt-dlp 获取流信息失败: {(res.stderr or res.stdout)[-400:]}")
        info = json.loads(res.stdout)
        return list(info.get("formats") or [])

    def download_audio(
        self,
        meta: MediaMetadata,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> Path:
        dest = work_dir / "audio.m4a"
        if dest.is_file() and dest.stat().st_size > 10_000:
            if log:
                log(f"[bilibili] Reusing cached {dest.name}")
            return dest

        if log:
            log("[bilibili] Resolving direct audio stream URLs (httpx + Referer + mirror fallback)...")
        formats = self._extract_formats(meta.url, work_dir, cookies_from_browser, cookie_header)
        audio_fmts = [
            f for f in formats if f.get("url") and f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
        ]
        # Prefer medium bitrate (~75k/66k) first for fast ASR upload, fallback to highest
        audio_fmts.sort(key=lambda f: float(f.get("abr") or f.get("tbr") or 0))
        candidate_urls = [f["url"] for f in audio_fmts]
        if not candidate_urls:
            return super().download_audio(
                meta,
                work_dir,
                cookies_from_browser=cookies_from_browser,
                cookie_header=cookie_header,
                log=log,
            )
        return _stream_download_with_mirrors(candidate_urls, dest, cookie_header=cookie_header, log=log)

    def download_video(
        self,
        meta: MediaMetadata,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> Path:
        dest = work_dir / "video.mp4"
        if dest.is_file() and dest.stat().st_size > 10_000:
            if log:
                log("[bilibili] Reusing cached video.mp4")
            return dest

        if log:
            log("[bilibili] Resolving 720p/1080p H.264 video stream for crisp frame extraction...")
        formats = self._extract_formats(meta.url, work_dir, cookies_from_browser, cookie_header)
        video_fmts = [
            f
            for f in formats
            if f.get("url")
            and f.get("vcodec") not in (None, "none")
            and int(f.get("height") or 0) <= 1080
        ]
        # Prefer avc1 (H.264) 720p/1080p for fastest/cleanest ffmpeg seeking
        video_fmts.sort(
            key=lambda f: (
                1 if str(f.get("vcodec") or "").startswith("avc") else 0,
                int(f.get("height") or 0),
            ),
            reverse=True,
        )
        candidate_urls = [f["url"] for f in video_fmts]
        if not candidate_urls:
            return super().download_video(
                meta,
                work_dir,
                cookies_from_browser=cookies_from_browser,
                cookie_header=cookie_header,
                log=log,
            )
        return _stream_download_with_mirrors(candidate_urls, dest, cookie_header=cookie_header, log=log)
