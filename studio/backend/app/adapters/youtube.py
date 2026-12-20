from __future__ import annotations

import re
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..models import MediaMetadata, TranscriptArtifact
from .base import LogFn, YtDlpAdapterBase, parse_srt_file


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

    def _base_cmd(
        self,
        cookies_from_browser: str | None,
        cookie_header: str | None = None,
    ) -> list[str]:
        cmd = super()._base_cmd(cookies_from_browser, cookie_header)
        # Solve YouTube EJS / n-signature challenges reliably using local Node.js runtime
        if shutil.which("node"):
            cmd.extend(["--js-runtimes", "node", "--remote-components", "ejs:github"])
        return cmd

    def _select_subtitle_candidates(self, meta: MediaMetadata) -> list[tuple[str, bool]]:
        """Build an ordered list of (lang_code, is_auto) avoiding machine-translated
        auto-captions that trigger YouTube HTTP 429 rate limits.
        """
        manual: list[str] = []
        auto: list[str] = []
        for entry in meta.subtitle_langs or []:
            if entry.startswith("auto:"):
                code = entry[5:]
                if code != "live_chat":
                    auto.append(code)
            elif entry != "live_chat":
                manual.append(entry)

        candidates: list[tuple[str, bool]] = []
        seen: set[tuple[str, bool]] = set()

        def _add(lang: str, is_auto: bool) -> None:
            key = (lang, is_auto)
            if key not in seen:
                seen.add(key)
                candidates.append(key)

        # 1. Manual Chinese subtitles first
        for pref in ("zh-Hans", "zh-CN", "zh-Hant", "zh-TW", "zh"):
            if pref in manual:
                _add(pref, False)
        # 2. Manual English subtitles
        for pref in ("en", "en-US", "en-GB"):
            if pref in manual:
                _add(pref, False)
        # 3. Any other manual subtitle
        for lang in manual:
            _add(lang, False)
        # 4. Original-language auto-captions (*-orig never triggers 429 translation throttle)
        for pref in ("zh-Hans-orig", "zh-CN-orig", "zh-orig", "en-orig", "en-US-orig"):
            if pref in auto:
                _add(pref, True)
        for lang in auto:
            if lang.endswith("-orig"):
                _add(lang, True)
        # 5. Direct fallback if probe returned no subtitle list
        if not candidates:
            for lang, is_auto in (
                ("zh-Hans", False),
                ("en", False),
                ("zh-Hans-orig", True),
                ("en-orig", True),
                ("en", True),
            ):
                _add(lang, is_auto)
        return candidates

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
        candidates = self._select_subtitle_candidates(meta)
        preview = ", ".join(f"{'auto:' if a else ''}{l}" for l, a in candidates[:5])
        if log:
            log(f"[youtube] Checking captions in safe priority order ({preview})...")

        for lang, is_auto in candidates:
            # Clean previous attempt files so we always read the exact track fetched
            for old in subs_dir.glob("sub.*"):
                try:
                    old.unlink()
                except OSError:
                    pass

            sub_flag = "--write-auto-subs" if is_auto else "--write-subs"
            cmd = self._base_cmd(cookies_from_browser, cookie_header) + [
                sub_flag,
                "--sub-langs",
                lang,
                "--convert-subs",
                "srt",
                "--skip-download",
                "-o",
                "sub.%(ext)s",
                meta.url,
            ]
            res = self._run(cmd, subs_dir)
            srt_files = sorted(subs_dir.glob("*.srt"))
            if not srt_files:
                if res.returncode != 0 and log and "429" in (res.stderr or ""):
                    log(f"[youtube] Caption track '{lang}' hit HTTP 429; trying next candidate...")
                continue

            chosen = srt_files[0]
            raw_cues = parse_srt_file(chosen, dedupe_rolling=False)
            cues = parse_srt_file(chosen, dedupe_rolling=is_auto)
            if cues:
                track_kind = "自动原声字幕" if is_auto else "人工 CC 字幕"
                lang_family = "zh" if lang.lower().startswith("zh") else lang.split("-")[0].lower()
                if log:
                    dedupe_note = (
                        f"（滚动字幕去重 {len(raw_cues)} -> {len(cues)} 条）"
                        if is_auto and len(raw_cues) != len(cues)
                        else ""
                    )
                    log(
                        f"[youtube] Loaded {len(cues)} cues from {chosen.name} "
                        f"[{track_kind}]{dedupe_note}"
                    )
                return TranscriptArtifact(
                    source=f"YouTube {track_kind} ({lang})",
                    language=lang_family,
                    cues=cues,
                )
        return None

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
                log("[youtube] Reusing cached video.mp4")
            return existing

        if log:
            log("[youtube] Downloading video stream (up to 720p H.264 MP4 for fast crisp frame extraction)...")
        cmd = self._base_cmd(cookies_from_browser, cookie_header) + [
            "-f",
            "bestvideo[height<=720][fps<=30][vcodec^=avc1][ext=mp4]/bestvideo[height<=720][vcodec^=avc1][ext=mp4]/bestvideo[height<=720][ext=mp4]/best[height<=720][ext=mp4]/best[height<=720]/best",
            "--remux-video",
            "mp4",
            "-o",
            "video.%(ext)s",
            meta.url,
        ]
        res = self._run(cmd, work_dir)
        if res.returncode != 0 or not existing.is_file():
            err_tail = (res.stderr or res.stdout).strip()[-400:]
            raise RuntimeError(f"YouTube 视频下载失败: {err_tail}")
        if log:
            log(f"[youtube] Video downloaded: video.mp4 ({existing.stat().st_size // 1024} KB)")
        return existing
