from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from ..adapters.base import format_timestamp
from ..llm import OpenAICompatClient, UsageAccumulator
from ..llm.prompts import (
    CHINESE_DRIFT_REPAIR_PROMPT,
    GLOBAL_META_SYNTHESIS_PROMPT,
    STRUCTURED_NOTES_SYSTEM_PROMPT,
    TRANSCRIPT_EDIT_SYSTEM_PROMPT,
)
from ..models import (
    DraftArtifact,
    DraftSection,
    FigureRequest,
    MediaMetadata,
    TranscriptArtifact,
    TranscriptCue,
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def compute_cjk_ratio(text: str) -> float:
    """Return CJK character ratio over (CJK + ASCII Latin letters).
    Returns 1.0 when text has no alphabetic/CJK letters.
    """
    cjk = len(_CJK_RE.findall(text))
    latin = len(_LATIN_RE.findall(text))
    total = cjk + latin
    if total == 0:
        return 1.0
    return cjk / total


def is_section_language_drifted(
    heading: str,
    paragraphs: list[str],
    editor_notes: list[str],
) -> tuple[bool, float]:
    """Detect whether a section drifted into English instead of Simplified Chinese."""
    ratios: list[float] = []
    drifted = False

    heading_letters = len(_CJK_RE.findall(heading)) + len(_LATIN_RE.findall(heading))
    if heading_letters >= 10:
        h_ratio = compute_cjk_ratio(heading)
        ratios.append(h_ratio)
        if h_ratio < 0.20:
            drifted = True

    body_text = "\n".join(paragraphs + editor_notes)
    body_letters = len(_CJK_RE.findall(body_text)) + len(_LATIN_RE.findall(body_text))
    if body_letters >= 40:
        b_ratio = compute_cjk_ratio(body_text)
        ratios.append(b_ratio)
        if b_ratio < 0.30:
            drifted = True

    return drifted, (min(ratios) if ratios else 1.0)


def _chunk_has_language_drift(parsed: dict[str, Any]) -> tuple[bool, float]:
    sections = parsed.get("sections") or []
    if not isinstance(sections, list) or not sections:
        return False, 1.0
    min_ratio = 1.0
    drifted_any = False
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        heading = str(sec.get("heading") or "")
        paragraphs = [str(p) for p in (sec.get("paragraphs") or []) if str(p).strip()]
        notes = [str(n) for n in (sec.get("editor_notes") or []) if str(n).strip()]
        sec_drifted, ratio = is_section_language_drifted(heading, paragraphs, notes)
        min_ratio = min(min_ratio, ratio)
        if sec_drifted:
            drifted_any = True
    return drifted_any, min_ratio


def _sanitize_inline_markdown(text: str) -> str:
    """Fix unbalanced backticks, ** markers, or raw *italic* asterisks emitted by LLMs."""
    s = text.strip()
    # Convert stray single-asterisk *word* emphasis to plain text without touching **bold**
    s = re.sub(r"(?<!\*)\*(?!\*)([^*\n]+?)(?<!\*)\*(?!\*)", r"\1", s)
    if s.count("`") % 2 != 0:
        # Remove stray solitary backticks instead of corrupting the rest of the paragraph
        s = s.replace("`", "")
    if s.count("**") % 2 != 0:
        s = s.replace("**", "")
    return s


def _clamp_time_range(
    raw_start: object,
    raw_end: object,
    chunk_start: float,
    chunk_end: float,
) -> tuple[float, float]:
    """Clamp LLM-emitted timestamps strictly into the current chunk's absolute time window."""
    try:
        s = float(raw_start) if raw_start is not None else chunk_start
    except (TypeError, ValueError):
        s = chunk_start
    try:
        e = float(raw_end) if raw_end is not None else chunk_end
    except (TypeError, ValueError):
        e = chunk_end

    # Detect minutes-instead-of-seconds hallucination (e.g., 29.53 emitted for 00:29:32 = 1772s)
    if chunk_start > 120.0 and s < chunk_start - 60.0 and (chunk_start - 90.0) <= s * 60.0 <= (chunk_end + 90.0):
        s = s * 60.0
        if e < chunk_start - 60.0 and (chunk_start - 90.0) <= e * 60.0 <= (chunk_end + 90.0):
            e = e * 60.0
    else:
        # Detect relative-to-chunk timestamps (e.g., 34s inside a chunk starting at 3000s)
        chunk_span = max(chunk_end - chunk_start, 10.0)
        if chunk_start > 120.0 and s < chunk_start - 30.0 and s <= chunk_span + 30.0:
            s = chunk_start + s
            if e < chunk_start - 30.0 and e <= chunk_span + 30.0:
                e = chunk_start + e

    s = max(chunk_start, min(chunk_end, s))
    e = max(s + 5.0, min(chunk_end, e))
    if e <= s:
        s, e = chunk_start, max(chunk_end, chunk_start + 5.0)
    return round(s, 2), round(e, 2)


def _trim_to_sentence(text: str, max_len: int = 130) -> str:
    """Trim cleanly on sentence punctuation; never cut mid-clause or leave unclosed brackets."""
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= max_len:
        return clean
    candidate = clean[:max_len]
    min_cut = max(8, max_len // 3)
    for sep in ("。", "！", "？", ".", "!", "?"):
        idx = candidate.rfind(sep)
        if idx >= min_cut:
            return candidate[: idx + 1]
    # Remove any unclosed trailing bracket segment (e.g. "（RL、分布式")
    candidate = re.sub(r"[（(\[【][^）)\]】]*$", "", candidate)
    return candidate.rstrip("（([【，,、；;：: ") + "。"


def _chunk_cues(
    cues: list[TranscriptCue],
    max_cues_per_chunk: int = 200,
    max_window_sec: float = 900.0,
) -> list[list[TranscriptCue]]:
    if not cues:
        return []
    chunks: list[list[TranscriptCue]] = []
    cur: list[TranscriptCue] = []
    chunk_start = cues[0].start_sec

    for cue in cues:
        if cur and (
            len(cur) >= max_cues_per_chunk or (cue.end_sec - chunk_start) >= max_window_sec
        ):
            chunks.append(cur)
            cur = [cue]
            chunk_start = cue.start_sec
        else:
            cur.append(cue)
    if cur:
        chunks.append(cur)
    return chunks


def _format_cues_for_prompt(cues: list[TranscriptCue]) -> str:
    lines = []
    for c in cues:
        lines.append(
            f"[{format_timestamp(c.start_sec)}-{format_timestamp(c.end_sec)} | {int(c.start_sec)}s-{int(c.end_sec)}s] {c.text}"
        )
    return "\n".join(lines)


async def run_edit(
    meta: MediaMetadata,
    transcript: TranscriptArtifact,
    job_dir: Path,
    llm_client: OpenAICompatClient,
    usage_acc: UsageAccumulator,
    *,
    mode: str = "illustrated_transcript",
    max_figures: int = 8,
    text_model: str | None = None,
    log: Callable[[str], None],
) -> DraftArtifact:
    chunks = _chunk_cues(transcript.cues)
    if not chunks:
        raise RuntimeError("字幕内容为空，无法进行精读整理。")

    system_prompt = (
        STRUCTURED_NOTES_SYSTEM_PROMPT
        if mode == "structured_notes"
        else TRANSCRIPT_EDIT_SYSTEM_PROMPT
    )
    mode_label = "结构化总结笔记" if mode == "structured_notes" else "图文精读稿"
    log(
        f"[edit] Mode={mode_label} | Splitting {len(transcript.cues)} cues into {len(chunks)} chronological chunk(s)..."
    )
    all_sections: list[DraftSection] = []
    descriptions: list[str] = []
    tags_seen: list[str] = []

    sec_counter = 0
    fig_counter = 0
    repaired_chunks = 0
    per_chunk_fig_budget = max(1, (max_figures + len(chunks) - 1) // len(chunks))
    prev_heading = ""

    for idx, chunk in enumerate(chunks, start=1):
        chunk_start = chunk[0].start_sec
        chunk_end = max(chunk[-1].end_sec, chunk_start + 5.0)
        start_ts = format_timestamp(chunk_start)
        end_ts = format_timestamp(chunk_end)
        log(f"[edit] Chunk {idx}/{len(chunks)} ({start_ts} - {end_ts}, {len(chunk)} cues)...")

        prev_ctx = f"上一分段末尾章节标题：{prev_heading}\n" if prev_heading else ""
        user_prompt = (
            f"视频标题：{meta.title}\n"
            f"视频作者：{meta.channel}\n"
            f"当前分段：第 {idx}/{len(chunks)} 段（绝对时间范围 {start_ts} -- {end_ts}，即 {int(chunk_start)}s -- {int(chunk_end)}s）\n"
            f"{prev_ctx}"
            f"本段最多划分 2 个简体中文章节，最多建议配图数：{per_chunk_fig_budget}\n\n"
            f"原始时间戳字幕如下：\n{_format_cues_for_prompt(chunk)}"
        )

        parsed, call_usage = await llm_client.chat_json(
            system_prompt=system_prompt,
            user_content=user_prompt,
            model=text_model,
            temperature=0.2,
        )
        usage_acc.add(call_usage)
        log(
            f"[edit] Chunk {idx} done in {call_usage.duration_ms}ms "
            f"(in={call_usage.prompt_tokens}, out={call_usage.completion_tokens}, ¥{call_usage.cost_cny:.4f})"
        )

        # Deterministic Language Drift Guard: auto-repair English-drifted chunks to Simplified Chinese
        drifted, min_cjk = _chunk_has_language_drift(parsed)
        if drifted:
            log(
                f"[edit] Language drift detected in chunk {idx} (min section CJK={min_cjk:.1%}); "
                "running self-healing Chinese rewrite..."
            )
            try:
                repaired, repair_usage = await llm_client.chat_json(
                    system_prompt=CHINESE_DRIFT_REPAIR_PROMPT,
                    user_content=json.dumps(parsed, ensure_ascii=False),
                    model=text_model,
                    temperature=0.15,
                )
                usage_acc.add(repair_usage)
                _, repaired_min_cjk = _chunk_has_language_drift(repaired)
                if isinstance(repaired.get("sections"), list) and repaired["sections"] and repaired_min_cjk > min_cjk:
                    parsed = repaired
                    repaired_chunks += 1
                    log(
                        f"[edit] Chunk {idx} language drift repaired ({min_cjk:.1%} -> {repaired_min_cjk:.1%} CJK, "
                        f"+¥{repair_usage.cost_cny:.4f})."
                    )
                else:
                    log(f"[edit] Chunk {idx} repair did not improve CJK ratio; keeping original output.")
            except Exception as exc:
                log(f"[edit] Chunk {idx} language drift repair failed ({exc}); keeping original output.")

        if parsed.get("description"):
            descriptions.append(str(parsed["description"]).strip())
        for t in parsed.get("suggested_tags") or []:
            tag = str(t).strip()
            if tag and tag not in tags_seen:
                tags_seen.append(tag)

        raw_sections = parsed.get("sections") or []
        for raw_sec in raw_sections:
            sec_counter += 1
            s_start, s_end = _clamp_time_range(
                raw_sec.get("start_sec"),
                raw_sec.get("end_sec"),
                chunk_start,
                chunk_end,
            )
            paragraphs = [
                _sanitize_inline_markdown(str(p))
                for p in (raw_sec.get("paragraphs") or [])
                if str(p).strip()
            ]
            if not paragraphs:
                continue

            fig_reqs: list[FigureRequest] = []
            for raw_fig in raw_sec.get("figure_requests") or []:
                if fig_counter >= max_figures:
                    break
                fig_counter += 1
                f_start, f_end = _clamp_time_range(
                    raw_fig.get("start_sec"),
                    raw_fig.get("end_sec"),
                    s_start,
                    s_end,
                )
                fig_reqs.append(
                    FigureRequest(
                        slot_id=f"fig_{fig_counter:02d}",
                        start_sec=f_start,
                        end_sec=f_end,
                        reason=str(raw_fig.get("reason") or "").strip(),
                        caption_draft=str(
                            raw_fig.get("caption_draft") or raw_sec.get("heading") or "视频画面"
                        ).strip(),
                    )
                )

            heading = _sanitize_inline_markdown(str(raw_sec.get("heading") or f"第 {sec_counter} 节"))
            prev_heading = heading
            all_sections.append(
                DraftSection(
                    section_id=f"sec_{sec_counter:02d}",
                    heading=heading,
                    start_sec=s_start,
                    end_sec=s_end,
                    time_range=f"{format_timestamp(s_start)}--{format_timestamp(s_end)}",
                    paragraphs=paragraphs,
                    editor_notes=[
                        _sanitize_inline_markdown(str(n))
                        for n in (raw_sec.get("editor_notes") or [])
                        if str(n).strip()
                    ],
                    figure_requests=fig_reqs,
                )
            )

    if not all_sections:
        raise RuntimeError("模型未返回有效精读章节，请重试本步骤。")

    # Global synthesis pass for clean, complete, non-truncated description & deduplicated tags
    final_description = _trim_to_sentence(descriptions[0]) if descriptions else f"围绕《{meta.title}》整理的精读笔记。"
    final_tags = tags_seen[:5]

    if len(chunks) > 1 or len(final_description) > 115 or final_description.startswith("本段"):
        try:
            outline_str = "\n".join(f"- {s.heading} ({s.time_range})" for s in all_sections)
            synth_prompt = (
                f"文章标题：{meta.title}\n"
                f"作者：{meta.channel}\n"
                f"全部章节目录：\n{outline_str}\n\n"
                f"各分段摘要：\n" + "\n".join(f"- {d}" for d in descriptions)
            )
            synth_out, synth_usage = await llm_client.chat_json(
                system_prompt=GLOBAL_META_SYNTHESIS_PROMPT,
                user_content=synth_prompt,
                model=text_model,
                temperature=0.2,
            )
            usage_acc.add(synth_usage)
            if synth_out.get("description"):
                final_description = _trim_to_sentence(str(synth_out["description"]), max_len=140)
            if synth_out.get("tags"):
                cleaned_tags = [str(t).strip() for t in synth_out["tags"] if str(t).strip()]
                if cleaned_tags:
                    final_tags = cleaned_tags[:5]
            log(f"[edit] Global description & tags synthesized cleanly ({len(final_description)} chars).")
        except Exception as exc:
            log(f"[edit] Global meta synthesis skipped ({exc}); using clean sentence-trimmed summary.")

    draft = DraftArtifact(
        title=meta.title,
        description=final_description,
        suggested_tags=final_tags,
        sections=all_sections,
        language_drift_repaired_chunks=repaired_chunks,
    )
    out_file = job_dir / "03_draft.json"
    out_file.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
    log(
        f"[edit] Produced {len(all_sections)} sections and {fig_counter} figure slots "
        f"(language_drift_repaired_chunks={repaired_chunks})."
    )
    return draft
