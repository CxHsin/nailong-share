from __future__ import annotations

import json
import re
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable

from ..models import MediaMetadata, TranscriptArtifact, TranscriptCue

LogFn = Callable[[str], None]


def format_duration(seconds: int) -> str:
    if seconds <= 0:
        return "未知"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_timestamp(seconds: float) -> str:
    sec_int = max(0, int(round(seconds)))
    h, rem = divmod(sec_int, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def parse_srt_timestamp(ts: str) -> float:
    m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", ts.strip())
    if not m:
        return 0.0
    h, mi, s, ms = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    return h * 3600 + mi * 60 + s + ms / 1000.0


def _normalize_caption_line(line: str) -> str:
    cleaned = re.sub(r"<[^>]+>", "", line)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def parse_srt_file(path: Path, *, dedupe_rolling: bool = False) -> list[TranscriptCue]:
    """Parse SRT files cleanly, including YouTube VTT->SRT exports that contain
    blank lines after timestamps and 2-line rolling duplicate captions.
    """
    raw = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    ts_re = re.compile(
        r"^\s*(\d+:\d+:\d+[,.]\d+)\s*-->\s*(\d+:\d+:\d+[,.]\d+)(?:\s+.*)?$"
    )

    raw_entries: list[tuple[float, float, list[str]]] = []
    cur_start: float | None = None
    cur_end: float | None = None
    cur_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur_start, cur_end, cur_lines
        if cur_start is None or cur_end is None:
            return
        # Drop trailing numeric cue index line belonging to the next block
        while cur_lines and not cur_lines[-1].strip():
            cur_lines.pop()
        if cur_lines and cur_lines[-1].strip().isdigit():
            cur_lines.pop()
        cleaned_lines = [
            _normalize_caption_line(l) for l in cur_lines if _normalize_caption_line(l)
        ]
        if cleaned_lines:
            raw_entries.append((cur_start, cur_end, cleaned_lines))
        cur_start = None
        cur_end = None
        cur_lines = []

    for line in raw.splitlines():
        m = ts_re.match(line)
        if m:
            _flush()
            cur_start = parse_srt_timestamp(m.group(1))
            cur_end = parse_srt_timestamp(m.group(2))
            cur_lines = []
        elif cur_start is not None:
            cur_lines.append(line)
    _flush()

    cues: list[TranscriptCue] = []
    recent_norm_lines: list[str] = []
    idx = 0
    for start_sec, end_sec, lines in raw_entries:
        if dedupe_rolling:
            # Skip near-zero flash frames that only mirror the previous rolling line
            fresh_lines: list[str] = []
            for ln in lines:
                norm_ln = ln.lower()
                if norm_ln in recent_norm_lines:
                    continue
                if recent_norm_lines and recent_norm_lines[-1].endswith(norm_ln):
                    continue
                fresh_lines.append(ln)
            if not fresh_lines:
                continue
            text = " ".join(fresh_lines).strip()
            for ln in fresh_lines:
                recent_norm_lines.append(ln.lower())
            recent_norm_lines = recent_norm_lines[-4:]
        else:
            text = " ".join(lines).strip()

        if not text:
            continue
        idx += 1
        cues.append(
            TranscriptCue(
                index=idx,
                start_sec=start_sec,
                end_sec=end_sec,
                text=text,
            )
        )
    return cues


class SourceAdapter(ABC):
    """Multi-platform ingestion adapter interface.

    Add new platforms (e.g. X, Kuaishou, Podcast, Local MP4) by implementing this interface
    and registering in adapters/registry.py — downstream edit/frames/review/render steps
    stay completely unchanged.
    """

    platform: str = "generic"

    @abstractmethod
    def can_handle(self, url: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def normalize_url(self, url: str) -> str:
        raise NotImplementedError

    @abstractmethod
    def probe(
        self,
        url: str,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> MediaMetadata:
        raise NotImplementedError

    @abstractmethod
    def fetch_cc_subtitles(
        self,
        meta: MediaMetadata,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> TranscriptArtifact | None:
        raise NotImplementedError

    @abstractmethod
    def download_audio(
        self,
        meta: MediaMetadata,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> Path:
        raise NotImplementedError

    @abstractmethod
    def download_video(
        self,
        meta: MediaMetadata,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> Path:
        raise NotImplementedError


class YtDlpAdapterBase(SourceAdapter):
    """Shared yt-dlp implementation for video platforms (Bilibili, YouTube, etc.)."""

    preferred_sub_langs: tuple[str, ...] = ("zh-Hans", "zh-CN", "zh", "ai-zh", "en")

    def _base_cmd(
        self,
        cookies_from_browser: str | None,
        cookie_header: str | None = None,
    ) -> list[str]:
        cmd = ["yt-dlp", "--no-playlist", "--no-warnings"]
        if cookies_from_browser:
            cmd.extend(["--cookies-from-browser", cookies_from_browser])
        if cookie_header:
            cleaned = cookie_header.strip()
            if "=" not in cleaned:
                cleaned = f"SESSDATA={cleaned}"
            cmd.extend(["--add-headers", f"Cookie:{cleaned}"])
        return cmd

    def _run(self, cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def probe(
        self,
        url: str,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> MediaMetadata:
        norm_url = self.normalize_url(url)
        if log:
            log(f"[{self.platform}] Probing metadata via yt-dlp: {norm_url}")
        cmd = self._base_cmd(cookies_from_browser, cookie_header) + ["--dump-single-json", norm_url]
        res = self._run(cmd, work_dir)
        if res.returncode != 0:
            raise RuntimeError(f"yt-dlp probe failed: {res.stderr.strip()[-600:]}")

        info = json.loads(res.stdout)
        upload_date = str(info.get("upload_date") or "")
        if len(upload_date) == 8 and upload_date.isdigit():
            publish_date = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"
        else:
            publish_date = upload_date or "未知"

        duration_sec = int(info.get("duration") or 0)
        manual_subs = list((info.get("subtitles") or {}).keys())
        auto_subs = list((info.get("automatic_captions") or {}).keys())

        cover_path: str | None = None
        thumb_url = str(info.get("thumbnail") or "")
        if thumb_url:
            if log:
                log(f"[{self.platform}] Downloading original cover image...")
            cov_cmd = self._base_cmd(cookies_from_browser, cookie_header) + [
                "--skip-download",
                "--write-thumbnail",
                "--convert-thumbnails",
                "jpg",
                "-o",
                "cover.%(ext)s",
                norm_url,
            ]
            cov_res = self._run(cov_cmd, work_dir)
            if cov_res.returncode == 0 and (work_dir / "cover.jpg").is_file():
                cover_path = "cover.jpg"

        return MediaMetadata(
            platform=self.platform,
            source_id=str(info.get("id") or "unknown"),
            url=str(info.get("webpage_url") or norm_url),
            title=str(info.get("title") or norm_url).strip(),
            channel=str(info.get("uploader") or info.get("channel") or "未知作者").strip(),
            publish_date=publish_date,
            duration_sec=duration_sec,
            duration_label=format_duration(duration_sec),
            cover_url=thumb_url,
            cover_path=cover_path,
            subtitle_langs=manual_subs + [f"auto:{x}" for x in auto_subs if x not in manual_subs],
        )

    def fetch_cc_subtitles(
        self,
        meta: MediaMetadata,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> TranscriptArtifact | None:
        subs_dir = work_dir / "subs"
        subs_dir.mkdir(parents=True, exist_ok=True)
        langs = ",".join(self.preferred_sub_langs)
        if log:
            log(f"[{self.platform}] Checking CC subtitles ({langs})...")
        cmd = self._base_cmd(cookies_from_browser, cookie_header) + [
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs",
            langs,
            "--convert-subs",
            "srt",
            "--skip-download",
            "-o",
            "sub.%(ext)s",
            meta.url,
        ]
        self._run(cmd, subs_dir)

        srt_files = sorted(subs_dir.glob("*.srt"))
        if srt_files:
            chosen = srt_files[0]
            for pref in self.preferred_sub_langs:
                match = next((p for p in srt_files if f".{pref}." in p.name), None)
                if match:
                    chosen = match
                    break
            cues = parse_srt_file(chosen)
            if cues:
                if log:
                    log(f"[{self.platform}] Loaded {len(cues)} CC subtitle cues from {chosen.name}")
                return TranscriptArtifact(
                    source=f"CC 字幕 ({chosen.name})",
                    language="zh",
                    cues=cues,
                )
        return None

    def download_audio(
        self,
        meta: MediaMetadata,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> Path:
        for existing in sorted(work_dir.glob("audio.*")):
            if existing.is_file() and existing.stat().st_size > 10_000:
                if log:
                    log(f"[{self.platform}] Reusing cached audio file: {existing.name}")
                return existing

        if log:
            log(f"[{self.platform}] Downloading raw audio stream (zero-cookie compatible)...")
        cmd = self._base_cmd(cookies_from_browser, cookie_header) + [
            "-f",
            "bestaudio[ext=m4a]/bestaudio/best",
            "-o",
            "audio.%(ext)s",
            meta.url,
        ]
        res = self._run(cmd, work_dir)
        audio_files = [
            p for p in sorted(work_dir.glob("audio.*")) if p.is_file() and p.stat().st_size > 10_000
        ]
        if res.returncode != 0 or not audio_files:
            err_tail = (res.stderr or res.stdout).strip()[-400:]
            raise RuntimeError(f"音频下载失败: {err_tail}")
        if log:
            log(f"[{self.platform}] Audio downloaded: {audio_files[0].name} ({audio_files[0].stat().st_size // 1024} KB)")
        return audio_files[0]

    def download_video(
        self,
        meta: MediaMetadata,
        work_dir: Path,
        *,
        cookies_from_browser: str | None = None,
        cookie_header: str | None = None,
        log: LogFn | None = None,
    ) -> Path:
        existing = work_dir / "video.mp4"
        if existing.is_file() and existing.stat().st_size > 10_000:
            if log:
                log(f"[{self.platform}] Reusing cached video.mp4")
            return existing

        if log:
            log(f"[{self.platform}] Downloading video (up to 1080p for crisp frame extraction)...")
        cmd = self._base_cmd(cookies_from_browser, cookie_header) + [
            "-f",
            "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best",
            "--merge-output-format",
            "mp4",
            "-o",
            "video.%(ext)s",
            meta.url,
        ]
        res = self._run(cmd, work_dir)
        if res.returncode != 0 or not existing.is_file():
            err_tail = (res.stderr or res.stdout).strip()[-400:]
            raise RuntimeError(f"视频下载失败: {err_tail}")
        return existing
