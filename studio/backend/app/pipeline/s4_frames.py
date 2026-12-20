from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Callable

from PIL import Image

from ..adapters import resolve_adapter
from ..adapters.base import format_timestamp
from ..config import Settings
from ..llm import OpenAICompatClient, UsageAccumulator
from ..llm.prompts import FRAME_VERIFY_SYSTEM_PROMPT
from ..models import DraftArtifact, FrameCandidate, FrameSlot, MediaMetadata

LABELS = ["A", "B", "C", "D", "E"]


def _compute_ahash(image_path: Path) -> int:
    """Compute a 64-bit average perceptual hash for fast duplicate-slide detection."""
    with Image.open(image_path) as im:
        gray = im.convert("L").resize((8, 8), Image.Resampling.BILINEAR)
        pixels = list(gray.tobytes())
    avg = sum(pixels) / len(pixels)
    bits = 0
    for idx, px in enumerate(pixels):
        if px >= avg:
            bits |= 1 << idx
    return bits


def _hamming_distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _extract_candidate_frames(
    video_path: Path,
    slot_dir: Path,
    start_sec: float,
    end_sec: float,
    num_candidates: int = 4,
    prefix: str = "",
) -> list[FrameCandidate]:
    slot_dir.mkdir(parents=True, exist_ok=True)
    span = max(end_sec - start_sec, 4.0)
    timestamps = [
        round(max(0.0, start_sec + span * (i + 0.5) / num_candidates), 2)
        for i in range(num_candidates)
    ]

    candidates: list[FrameCandidate] = []
    for idx, ts in enumerate(timestamps):
        label = LABELS[idx]
        filename = f"{prefix}{label}_{int(ts):05d}.jpg"
        out_path = slot_dir / filename
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{ts:.2f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-q:v",
            "3",
            str(out_path),
        ]
        subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if out_path.is_file() and out_path.stat().st_size > 1000:
            with Image.open(out_path) as im:
                width, height = im.size
            candidates.append(
                FrameCandidate(
                    frame_ts=ts,
                    frame_label=format_timestamp(ts),
                    filename=filename,
                    width=width,
                    height=height,
                )
            )
    return candidates


def _make_vlm_thumbnail(src: Path, dst: Path, max_width: int = 768) -> Path:
    with Image.open(src) as im:
        rgb = im.convert("RGB")
        if rgb.width > max_width:
            ratio = max_width / float(rgb.width)
            rgb = rgb.resize((max_width, int(rgb.height * ratio)), Image.Resampling.LANCZOS)
        rgb.save(dst, format="JPEG", quality=78)
    return dst


async def _verify_candidates_with_vlm(
    *,
    slot_id: str,
    sec_heading: str,
    excerpt: str,
    reason: str,
    caption_draft: str,
    slot_dir: Path,
    candidates: list[FrameCandidate],
    llm_client: OpenAICompatClient,
    usage_acc: UsageAccumulator,
    vision_model: str,
    log: Callable[[str], None],
) -> tuple[str | None, str, bool]:
    content_parts: list[dict[str, object]] = [
        {
            "type": "text",
            "text": (
                f"章节标题：{sec_heading}\n"
                f"正文片段：{excerpt}\n"
                f"配图目的：{reason}\n"
                f"初稿图注：{caption_draft}\n"
                f"候选画面数量：{len(candidates)}（按顺序为 {', '.join(LABELS[:len(candidates)])}）"
            ),
        }
    ]
    label_to_cand: dict[str, FrameCandidate] = {}
    thumb_dir = slot_dir / "_thumbs"
    thumb_dir.mkdir(exist_ok=True)

    for i, cand in enumerate(candidates):
        lbl = LABELS[i]
        label_to_cand[lbl] = cand
        thumb_path = await asyncio.to_thread(
            _make_vlm_thumbnail,
            slot_dir / cand.filename,
            thumb_dir / cand.filename,
        )
        content_parts.append({"type": "text", "text": f"候选帧 {lbl}（源帧时间 {cand.frame_label}）："})
        content_parts.append(
            {
                "type": "image_url",
                "image_url": {"url": llm_client.encode_image_data_url(thumb_path)},
            }
        )

    try:
        vlm_out, vlm_usage = await llm_client.chat_json(
            system_prompt=FRAME_VERIFY_SYSTEM_PROMPT,
            user_content=content_parts,
            model=vision_model,
            temperature=0.1,
        )
        usage_acc.add(vlm_usage)
        log(
            f"[frames] VLM verified {slot_id} in {vlm_usage.duration_ms}ms "
            f"(best={vlm_out.get('best_label')}, ¥{vlm_usage.cost_cny:.4f})"
        )

        for ev in vlm_out.get("evaluations") or []:
            lbl = str(ev.get("label") or "").strip().upper()
            cand = label_to_cand.get(lbl)
            if not cand:
                continue
            cand.vlm_score = float(ev.get("score") or 0.0)
            cand.rejected = bool(ev.get("rejected"))
            cand.vlm_reason = str(ev.get("reason") or "").strip()

        caption = str(vlm_out.get("caption") or caption_draft).strip()
        best_lbl = vlm_out.get("best_label")
        if best_lbl and str(best_lbl).strip().upper() in label_to_cand:
            picked = label_to_cand[str(best_lbl).strip().upper()]
            return picked.filename, caption, (not picked.rejected)
        if all(c.rejected for c in candidates):
            return candidates[0].filename, caption, False
        best_non_rej = max(candidates, key=lambda c: c.vlm_score)
        return best_non_rej.filename, caption, True
    except Exception as exc:
        log(f"[frames] VLM verify failed for {slot_id} ({exc}); falling back to middle candidate.")
        return candidates[len(candidates) // 2].filename, caption_draft, True


async def run_frames(
    meta: MediaMetadata,
    draft: DraftArtifact,
    job_dir: Path,
    settings: Settings,
    llm_client: OpenAICompatClient,
    usage_acc: UsageAccumulator,
    *,
    vision_model: str | None = None,
    log: Callable[[str], None],
) -> list[FrameSlot]:
    total_reqs = sum(len(s.figure_requests) for s in draft.sections)
    frames_root = job_dir / "frames"
    frames_root.mkdir(parents=True, exist_ok=True)

    if total_reqs == 0:
        log("[frames] No figure requests proposed; skipping video download and VLM verification.")
        (job_dir / "04_frames.json").write_text("[]", encoding="utf-8")
        return []

    adapter = resolve_adapter(meta.url)
    video_path = await asyncio.to_thread(
        adapter.download_video,
        meta,
        job_dir,
        cookies_from_browser=settings.cookies_from_browser,
        cookie_header=settings.bilibili_cookie,
        log=log,
    )

    target_vlm = vision_model or settings.vision_model
    slots: list[FrameSlot] = []
    accepted_hashes: list[int] = []

    for sec in draft.sections:
        excerpt = "\n".join(sec.paragraphs)[:500]
        for fig in sec.figure_requests:
            slot_dir = frames_root / fig.slot_id
            log(
                f"[frames] Extracting 4 candidate frames for {fig.slot_id} "
                f"({format_timestamp(fig.start_sec)}-{format_timestamp(fig.end_sec)})..."
            )
            candidates = await asyncio.to_thread(
                _extract_candidate_frames,
                video_path,
                slot_dir,
                fig.start_sec,
                fig.end_sec,
                4,
            )
            if not candidates:
                log(f"[frames] Warning: no frames extracted for {fig.slot_id}, skipping slot.")
                continue

            selected_filename, caption, included = await _verify_candidates_with_vlm(
                slot_id=fig.slot_id,
                sec_heading=sec.heading,
                excerpt=excerpt,
                reason=fig.reason,
                caption_draft=fig.caption_draft,
                slot_dir=slot_dir,
                candidates=candidates,
                llm_client=llm_client,
                usage_acc=usage_acc,
                vision_model=target_vlm,
                log=log,
            )

            # Quality Guardrail 1: If all initial frames are rejected, auto-expand window ±6s once
            if not included:
                exp_start = max(0.0, fig.start_sec - 6.0)
                exp_end = min(float(meta.duration_sec or (fig.end_sec + 6.0)), fig.end_sec + 6.0)
                log(
                    f"[frames] All initial frames rejected for {fig.slot_id}; "
                    f"auto-expanding window to {format_timestamp(exp_start)}-{format_timestamp(exp_end)} for retry..."
                )
                retry_cands = await asyncio.to_thread(
                    _extract_candidate_frames,
                    video_path,
                    slot_dir,
                    exp_start,
                    exp_end,
                    4,
                    "R_",
                )
                if retry_cands:
                    r_sel, r_cap, r_inc = await _verify_candidates_with_vlm(
                        slot_id=f"{fig.slot_id}-retry",
                        sec_heading=sec.heading,
                        excerpt=excerpt,
                        reason=fig.reason,
                        caption_draft=fig.caption_draft,
                        slot_dir=slot_dir,
                        candidates=retry_cands,
                        llm_client=llm_client,
                        usage_acc=usage_acc,
                        vision_model=target_vlm,
                        log=log,
                    )
                    if r_inc:
                        candidates = retry_cands
                        selected_filename, caption, included = r_sel, r_cap, True
                    else:
                        log(f"[frames] Retry still rejected for {fig.slot_id}; dropping low-value slot automatically.")

            # Quality Guardrail 2: Perceptual hash deduplication to avoid repeating identical slides
            if included and selected_filename:
                chosen_path = slot_dir / selected_filename
                if chosen_path.is_file():
                    h = await asyncio.to_thread(_compute_ahash, chosen_path)
                    is_dup = any(_hamming_distance(h, prev) <= 4 for prev in accepted_hashes)
                    if is_dup:
                        alt = next(
                            (
                                c
                                for c in sorted(candidates, key=lambda x: x.vlm_score, reverse=True)
                                if not c.rejected
                                and c.filename != selected_filename
                                and all(
                                    _hamming_distance(_compute_ahash(slot_dir / c.filename), prev) > 4
                                    for prev in accepted_hashes
                                )
                            ),
                            None,
                        )
                        if alt:
                            log(f"[frames] Dedup swapped {fig.slot_id} -> {alt.filename} to avoid repeating previous slide.")
                            selected_filename = alt.filename
                            accepted_hashes.append(await asyncio.to_thread(_compute_ahash, slot_dir / alt.filename))
                        else:
                            log(f"[frames] Dedup dropped {fig.slot_id} (near-identical to already included slide).")
                            included = False
                    else:
                        accepted_hashes.append(h)

            slots.append(
                FrameSlot(
                    slot_id=fig.slot_id,
                    section_id=sec.section_id,
                    section_heading=sec.heading,
                    time_range=f"{format_timestamp(fig.start_sec)}--{format_timestamp(fig.end_sec)}",
                    start_sec=fig.start_sec,
                    end_sec=fig.end_sec,
                    excerpt=excerpt,
                    caption=caption,
                    included=included,
                    selected_filename=selected_filename,
                    vlm_recommended_filename=selected_filename,
                    candidates=candidates,
                )
            )

    (job_dir / "04_frames.json").write_text(
        json.dumps([s.model_dump() for s in slots], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    rejected_total = sum(1 for s in slots for c in s.candidates if c.rejected)
    cand_total = sum(len(s.candidates) for s in slots)
    kept_total = sum(1 for s in slots if s.included)
    log(
        f"[frames] Completed {len(slots)} slots ({kept_total} kept, {cand_total} candidates, "
        f"VLM filtered {rejected_total} low-quality frames)."
    )
    return slots
