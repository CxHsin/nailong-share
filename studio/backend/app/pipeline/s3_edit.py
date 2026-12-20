from __future__ import annotations

from pathlib import Path
from typing import Callable

from ..adapters.base import format_timestamp
from ..llm import OpenAICompatClient, UsageAccumulator
from ..llm.prompts import STRUCTURED_NOTES_SYSTEM_PROMPT, TRANSCRIPT_EDIT_SYSTEM_PROMPT
from ..models import (
    DraftArtifact,
    DraftSection,
    FigureRequest,
    MediaMetadata,
    TranscriptArtifact,
    TranscriptCue,
)


def _chunk_cues(
    cues: list[TranscriptCue],
    max_cues_per_chunk: int = 180,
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
        lines.append(f"[{format_timestamp(c.start_sec)}-{format_timestamp(c.end_sec)}] {c.text}")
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
    per_chunk_fig_budget = max(1, (max_figures + len(chunks) - 1) // len(chunks))

    for idx, chunk in enumerate(chunks, start=1):
        start_ts = format_timestamp(chunk[0].start_sec)
        end_ts = format_timestamp(chunk[-1].end_sec)
        log(f"[edit] Chunk {idx}/{len(chunks)} ({start_ts} - {end_ts}, {len(chunk)} cues)...")

        user_prompt = (
            f"视频标题：{meta.title}\n"
            f"视频作者：{meta.channel}\n"
            f"当前分段：第 {idx}/{len(chunks)} 段（时间范围 {start_ts} -- {end_ts}）\n"
            f"本段最多建议配图数：{per_chunk_fig_budget}\n\n"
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

        if parsed.get("description"):
            descriptions.append(str(parsed["description"]).strip())
        for t in parsed.get("suggested_tags") or []:
            tag = str(t).strip()
            if tag and tag not in tags_seen:
                tags_seen.append(tag)

        raw_sections = parsed.get("sections") or []
        for raw_sec in raw_sections:
            sec_counter += 1
            s_start = float(raw_sec.get("start_sec") or chunk[0].start_sec)
            s_end = float(raw_sec.get("end_sec") or chunk[-1].end_sec)
            if s_end < s_start:
                s_end = max(s_start + 5.0, chunk[-1].end_sec)
            paragraphs = [str(p).strip() for p in (raw_sec.get("paragraphs") or []) if str(p).strip()]
            if not paragraphs:
                continue

            fig_reqs: list[FigureRequest] = []
            for raw_fig in raw_sec.get("figure_requests") or []:
                if fig_counter >= max_figures:
                    break
                fig_counter += 1
                f_start = float(raw_fig.get("start_sec") or s_start)
                f_end = float(raw_fig.get("end_sec") or min(f_start + 15.0, s_end))
                if f_end <= f_start:
                    f_end = f_start + 8.0
                fig_reqs.append(
                    FigureRequest(
                        slot_id=f"fig_{fig_counter:02d}",
                        start_sec=max(0.0, f_start),
                        end_sec=f_end,
                        reason=str(raw_fig.get("reason") or "").strip(),
                        caption_draft=str(raw_fig.get("caption_draft") or raw_sec.get("heading") or "视频画面").strip(),
                    )
                )

            all_sections.append(
                DraftSection(
                    section_id=f"sec_{sec_counter:02d}",
                    heading=str(raw_sec.get("heading") or f"第 {sec_counter} 节").strip(),
                    start_sec=max(0.0, s_start),
                    end_sec=s_end,
                    time_range=f"{format_timestamp(s_start)}--{format_timestamp(s_end)}",
                    paragraphs=paragraphs,
                    editor_notes=[
                        str(n).strip() for n in (raw_sec.get("editor_notes") or []) if str(n).strip()
                    ],
                    figure_requests=fig_reqs,
                )
            )

    if not all_sections:
        raise RuntimeError("模型未返回有效精读章节，请重试本步骤。")

    draft = DraftArtifact(
        title=meta.title,
        description=" ".join(descriptions[:2]).strip()[:180] or f"围绕《{meta.title}》整理的笔记。",
        suggested_tags=tags_seen[:6],
        sections=all_sections,
    )
    out_file = job_dir / "03_draft.json"
    out_file.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
    log(f"[edit] Produced {len(all_sections)} sections and {fig_counter} figure slots.")
    return draft
