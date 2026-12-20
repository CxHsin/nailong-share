from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from typing import Callable

from ..adapters import resolve_adapter
from ..config import Settings
from ..llm import OpenAICompatClient, UsageAccumulator
from ..models import MediaMetadata, TranscriptArtifact, TranscriptCue

CHUNK_SECONDS = 60


def _split_audio_to_mp3_chunks(audio_path: Path, chunks_dir: Path, chunk_sec: int = CHUNK_SECONDS) -> list[Path]:
    chunks_dir.mkdir(parents=True, exist_ok=True)
    for old in chunks_dir.glob("chunk_*.mp3"):
        old.unlink()

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(audio_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-b:a",
        "32k",
        "-f",
        "segment",
        "-segment_time",
        str(chunk_sec),
        str(chunks_dir / "chunk_%04d.mp3"),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    chunks = sorted(chunks_dir.glob("chunk_*.mp3"))
    if res.returncode != 0 or not chunks:
        raise RuntimeError(f"ffmpeg 音频切片失败: {(res.stderr or res.stdout)[-400:]}")
    return chunks


def _split_chunk_text_into_cues(
    text: str,
    chunk_idx: int,
    chunk_sec: int,
    max_duration: float,
    start_cue_index: int,
) -> list[TranscriptCue]:
    clean = re.sub(r"\s+", " ", text).strip()
    if not clean:
        return []
    # Split cleanly at Chinese/English sentence boundaries while keeping short clauses together
    parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;])", clean) if p.strip()]
    if not parts:
        parts = [clean]

    chunk_start = float(chunk_idx * chunk_sec)
    chunk_end = min(chunk_start + chunk_sec, max_duration) if max_duration > 0 else (chunk_start + chunk_sec)
    span = max(chunk_end - chunk_start, 2.0)
    total_chars = max(sum(len(p) for p in parts), 1)

    cues: list[TranscriptCue] = []
    cursor = chunk_start
    idx = start_cue_index
    for part in parts:
        dur = span * (len(part) / total_chars)
        end = min(chunk_end, cursor + dur)
        cues.append(
            TranscriptCue(
                index=idx,
                start_sec=round(cursor, 2),
                end_sec=round(max(end, cursor + 0.5), 2),
                text=part,
            )
        )
        cursor = end
        idx += 1
    return cues


async def run_transcribe(
    meta: MediaMetadata,
    job_dir: Path,
    settings: Settings,
    llm_client: OpenAICompatClient,
    usage_acc: UsageAccumulator,
    log: Callable[[str], None],
) -> TranscriptArtifact:
    adapter = resolve_adapter(meta.url)

    # Tier 1: Zero-cost CC subtitles when available
    artifact = await asyncio.to_thread(
        adapter.fetch_cc_subtitles,
        meta,
        job_dir,
        cookies_from_browser=settings.cookies_from_browser,
        cookie_header=settings.bilibili_cookie,
        log=log,
    )

    # Tier 2: Zero-cookie audio download + 60s MP3 slicing + Cloud ASR (qwen3-asr-flash)
    if artifact is None:
        log(f"[transcribe] 无公开 CC 字幕，自动切入「零登录音频提取 + 云端 ASR ({settings.asr_model})」通道...")
        audio_path = await asyncio.to_thread(
            adapter.download_audio,
            meta,
            job_dir,
            cookies_from_browser=settings.cookies_from_browser,
            cookie_header=settings.bilibili_cookie,
            log=log,
        )

        if settings.api_key and settings.asr_model:
            chunks_dir = job_dir / "audio_chunks"
            chunks = await asyncio.to_thread(_split_audio_to_mp3_chunks, audio_path, chunks_dir, CHUNK_SECONDS)
            log(f"[transcribe] Split audio into {len(chunks)} x {CHUNK_SECONDS}s MP3 chunks; transcribing via {settings.asr_model}...")

            sem = asyncio.Semaphore(3)
            chunk_texts: list[str] = [""] * len(chunks)

            async def _worker(i: int, chunk_path: Path) -> None:
                async with sem:
                    txt, call_usage = await llm_client.transcribe_audio_mp3(
                        chunk_path, model=settings.asr_model, language="zh"
                    )
                    usage_acc.add(call_usage)
                    chunk_texts[i] = txt
                    log(
                        f"[transcribe] ASR chunk {i + 1}/{len(chunks)} done ({call_usage.duration_ms}ms, {len(txt)} chars)"
                    )

            await asyncio.gather(*(_worker(i, p) for i, p in enumerate(chunks)))

            all_cues: list[TranscriptCue] = []
            cue_idx = 1
            for i, txt in enumerate(chunk_texts):
                built = _split_chunk_text_into_cues(
                    txt, i, CHUNK_SECONDS, float(meta.duration_sec), cue_idx
                )
                all_cues.extend(built)
                cue_idx += len(built)

            if all_cues:
                artifact = TranscriptArtifact(
                    source=f"云端 ASR ({settings.asr_model}, 零登录自动转写)",
                    language="zh",
                    cues=all_cues,
                )

        # Tier 3: Optional local faster-whisper fallback
        if artifact is None:
            try:
                from faster_whisper import WhisperModel  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "无 CC 字幕且云端 ASR 未产出有效文本，本机亦未安装 faster-whisper。请在右上角「设置」确认 API Key 与 ASR 模型（默认 qwen3-asr-flash）。"
                ) from exc

            log("[transcribe] Falling back to local faster-whisper...")
            model = WhisperModel("small", device="auto", compute_type="int8")
            segments, _info = await asyncio.to_thread(model.transcribe, str(audio_path), language="zh")
            cues = [
                TranscriptCue(index=i, start_sec=float(s.start), end_sec=float(s.end), text=s.text.strip())
                for i, s in enumerate(segments, start=1)
                if (s.text or "").strip()
            ]
            if not cues:
                raise RuntimeError("本地 Whisper ASR 未识别出有效语音内容。")
            artifact = TranscriptArtifact(source="本地 Whisper ASR", language="zh", cues=cues)

    out_file = job_dir / "02_transcript.json"
    out_file.write_text(artifact.model_dump_json(indent=2), encoding="utf-8")
    log(f"[transcribe] Source: {artifact.source} | {len(artifact.cues)} cues saved.")
    return artifact
