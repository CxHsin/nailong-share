from __future__ import annotations

import asyncio
import datetime as dt
import html
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable

import fitz  # PyMuPDF
from PIL import Image

from ..config import Settings, TEMPLATE_PATH
from ..models import (
    DraftArtifact,
    FrameSlot,
    MediaMetadata,
    TranscriptArtifact,
    VerifyCheckItem,
    VerifyReport,
)
from .s3_edit import compute_cjk_ratio, is_section_language_drifted


def _escape_latex(text: str) -> str:
    replacements = [
        ("\\", r"\textbackslash{}"),
        ("&", r"\&"),
        ("%", r"\%"),
        ("$", r"\$"),
        ("#", r"\#"),
        ("_", r"\_"),
        ("{", r"\{"),
        ("}", r"\}"),
        ("~", r"\textasciitilde{}"),
        ("^", r"\textasciicircum{}"),
    ]
    out = text
    for old, new in replacements:
        out = out.replace(old, new)
    return out


def _render_inline_latex(text: str) -> str:
    """Safely convert inline **bold** and `code` into LaTeX while escaping all other special chars."""
    tokens = re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", text)
    parts: list[str] = []
    for tok in tokens:
        if not tok:
            continue
        if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
            parts.append(r"\textbf{" + _escape_latex(tok[2:-2]) + "}")
        elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
            parts.append(r"\texttt{" + _escape_latex(tok[1:-1]) + "}")
        else:
            parts.append(_escape_latex(tok))
    return "".join(parts)


def _replace_macro(template: str, macro_name: str, value: str) -> str:
    pattern = re.compile(r"(\\newcommand\{\\" + re.escape(macro_name) + r"\})\{[^}]*\}")
    return pattern.sub(lambda m: f"{m.group(1)}{{{value}}}", template, count=1)


def _render_latex_source(
    meta: MediaMetadata,
    transcript: TranscriptArtifact,
    draft: DraftArtifact,
    slots: list[FrameSlot],
    out_dir: Path,
) -> Path:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    template = _replace_macro(template, "notetitle", _escape_latex(draft.title))
    template = _replace_macro(template, "noteauthors", _escape_latex("Nailong Publisher"))
    template = _replace_macro(template, "videochannel", _escape_latex(meta.channel))
    template = _replace_macro(template, "videopublishdate", _escape_latex(meta.publish_date))
    template = _replace_macro(template, "videoduration", _escape_latex(meta.duration_label))
    template = _replace_macro(template, "videourl", meta.url.replace("%", r"\%").replace("#", r"\#"))
    template = _replace_macro(template, "subtitlesource", _escape_latex(transcript.source))

    cover_rel = ""
    if meta.cover_path and (out_dir / "cover.jpg").is_file():
        cover_rel = "cover.jpg"
    template = _replace_macro(template, "videocoverpath", cover_rel)

    slot_by_sec: dict[str, list[FrameSlot]] = {}
    for s in slots:
        if s.included and s.selected_filename:
            slot_by_sec.setdefault(s.section_id, []).append(s)

    body_lines: list[str] = []
    for sec in draft.sections:
        body_lines.append(f"\\section{{{_escape_latex(sec.heading)}}}")
        body_lines.append(f"\\sourcetime{{{_escape_latex(sec.time_range)}}}")
        body_lines.append("")

        sec_slots = slot_by_sec.get(sec.section_id, [])
        for p_idx, para in enumerate(sec.paragraphs):
            body_lines.append(_render_inline_latex(para))
            body_lines.append("")
            if p_idx == 0 and sec_slots:
                for slot in sec_slots:
                    img_rel = f"figures/{slot.slot_id}.jpg"
                    cand = next(
                        (c for c in slot.candidates if c.filename == slot.selected_filename),
                        None,
                    )
                    frame_ts = cand.frame_label if cand else slot.time_range.split("--")[0]
                    caption_full = f"{slot.caption}。源帧：{frame_ts}；讲解区间：{slot.time_range}。"
                    body_lines.extend(
                        [
                            r"\begin{figure}[H]",
                            r"\centering",
                            f"\\includegraphics[width=0.92\\textwidth]{{{img_rel}}}",
                            f"\\caption{{{_escape_latex(caption_full)}}}",
                            r"\end{figure}",
                            "",
                        ]
                    )

        for note in sec.editor_notes:
            body_lines.extend(
                [
                    r"\begin{editornote}",
                    _render_inline_latex(note),
                    r"\end{editornote}",
                    "",
                ]
            )

    marker_start = "%% --- 正文内容开始 --- %%"
    marker_end = "%% --- 正文内容结束 --- %%"
    if marker_start in template and marker_end in template:
        head = template.split(marker_start, 1)[0]
        tail = template.split(marker_end, 1)[1]
        tex_content = f"{head}{marker_start}\n\n" + "\n".join(body_lines) + f"\n{marker_end}{tail}"
    else:
        tex_content = template.replace(r"\end{document}", "\n".join(body_lines) + "\n\\end{document}")

    tex_path = out_dir / "note.tex"
    tex_path.write_text(tex_content, encoding="utf-8")
    return tex_path


def _render_website_markdown(
    meta: MediaMetadata,
    draft: DraftArtifact,
    slots: list[FrameSlot],
    out_dir: Path,
    *,
    slug: str = "preview-slug",
    description: str | None = None,
    tags: list[str] | None = None,
    date_str: str | None = None,
    media_url_prefix: str | None = None,
) -> str:
    slot_by_sec: dict[str, list[FrameSlot]] = {}
    for s in slots:
        if s.included and s.selected_filename:
            slot_by_sec.setdefault(s.section_id, []).append(s)

    prefix = (media_url_prefix if media_url_prefix is not None else f"/media/{slug}").rstrip("/")
    fm_data = {
        "title": draft.title,
        "description": (description or draft.description).strip(),
        "date": date_str or dt.date.today().isoformat(),
        "author": meta.channel,
        "source": meta.url,
        "duration": meta.duration_label,
        "tags": tags if tags is not None else draft.suggested_tags,
        "cover": f"{prefix}/cover.jpg",
        "pdf": f"{prefix}/note.pdf",
    }
    frontmatter = "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in fm_data.items())

    md_lines: list[str] = [f"---\n{frontmatter}\n---\n"]
    for sec in draft.sections:
        md_lines.append(f"## {sec.heading}\n")
        md_lines.append(f'<p class="source-note">视频时间：{html.escape(sec.time_range)}</p>\n')
        sec_slots = slot_by_sec.get(sec.section_id, [])

        for p_idx, para in enumerate(sec.paragraphs):
            md_lines.append(f"{para}\n")
            if p_idx == 0 and sec_slots:
                for slot in sec_slots:
                    fig_file = out_dir / "figures" / f"{slot.slot_id}.jpg"
                    w, h = 1280, 720
                    if fig_file.is_file():
                        with Image.open(fig_file) as im:
                            w, h = im.size
                    cand = next(
                        (c for c in slot.candidates if c.filename == slot.selected_filename),
                        None,
                    )
                    frame_ts = cand.frame_label if cand else slot.time_range.split("--")[0]
                    caption_full = f"{slot.caption}（源帧 {frame_ts}；讲解区间 {slot.time_range}）"
                    img_src = f"{prefix}/{slot.slot_id}.jpg"
                    md_lines.append(
                        "<figure>\n"
                        f'<img src="{img_src}" alt="{html.escape(caption_full, quote=True)}" loading="lazy" decoding="async" width="{w}" height="{h}" />\n'
                        f"<figcaption>{html.escape(caption_full)}</figcaption>\n"
                        "</figure>\n"
                    )

        for note in sec.editor_notes:
            md_lines.append(f"> **编者注**：{note}\n")

    return "\n".join(md_lines)


def _compile_pdf(tex_path: Path, log: Callable[[str], None]) -> Path | None:
    engine = shutil.which("xelatex")
    if not engine:
        log("[render] xelatex not found on PATH; skipping PDF compilation.")
        return None

    for run_no in (1, 2):
        log(f"[render] Compiling LaTeX pass {run_no}/2 via xelatex...")
        res = subprocess.run(
            [engine, "-interaction=nonstopmode", "-halt-on-error", tex_path.name],
            cwd=str(tex_path.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if res.returncode != 0:
            tail = (res.stdout or res.stderr)[-1200:]
            raise RuntimeError(f"XeLaTeX 编译失败 (pass {run_no}):\n{tail}")

    pdf_path = tex_path.with_suffix(".pdf")
    return pdf_path if pdf_path.is_file() else None


def _run_verify_checks(
    meta: MediaMetadata,
    transcript: TranscriptArtifact,
    draft: DraftArtifact,
    slots: list[FrameSlot],
    out_dir: Path,
    pdf_path: Path | None,
) -> VerifyReport:
    checks: list[VerifyCheckItem] = []

    # 1. Transcript time-range coverage & fidelity check (prevent over-compressed summaries)
    cue_span = 0.0
    if transcript.cues:
        cue_span = max(transcript.cues[-1].end_sec - transcript.cues[0].start_sec, 1.0)
    covered_sec = sum(max(0.0, s.end_sec - s.start_sec) for s in draft.sections)
    coverage_pct = min(100.0, round((covered_sec / cue_span) * 100.0, 1)) if cue_span > 0 else 0.0
    raw_text = " ".join(c.text for c in transcript.cues)
    raw_chars = len(raw_text)
    edited_chars = sum(len(p) for s in draft.sections for p in s.paragraphs)
    retention_pct = round((edited_chars / max(raw_chars, 1)) * 100.0, 1) if raw_chars > 0 else 100.0
    is_english_source = compute_cjk_ratio(raw_text) < 0.20
    is_lossless_mode = draft.mode != "structured_notes"
    if is_lossless_mode:
        min_retention = 22.0 if is_english_source else 52.0
    else:
        min_retention = 12.0 if is_english_source else 20.0

    # Per-section minimum retention guard (catches "detailed front half + compressed back half")
    sec_retentions: list[float] = []
    min_src_guard = 400 if is_english_source else 250
    for s in draft.sections:
        sec_src = sum(
            len(c.text)
            for c in transcript.cues
            if c.start_sec >= s.start_sec - 2.0 and c.end_sec <= s.end_sec + 2.0
        )
        if sec_src >= min_src_guard:
            sec_ed = sum(len(p) for p in s.paragraphs)
            sec_retentions.append(round((sec_ed / sec_src) * 100.0, 1))
    min_section_retention_pct = min(sec_retentions) if sec_retentions else retention_pct
    per_sec_floor = (18.0 if is_english_source else 40.0) if is_lossless_mode else 0.0

    checks.append(
        VerifyCheckItem(
            name="时间轴覆盖率与信息保真度",
            passed=(
                coverage_pct >= 75.0
                and retention_pct >= min_retention
                and min_section_retention_pct >= per_sec_floor
            ),
            detail=(
                f"时间覆盖 {coverage_pct}%（目标 >= 75%），全文信息保留率 {retention_pct}%"
                f"（{edited_chars}/{raw_chars} 字，{'英译中' if is_english_source else '中文'}基准 >= {min_retention:.0f}%），"
                f"单节最低保留 {min_section_retention_pct}%，防压缩自动展开 {draft.over_compressed_repaired_chunks} 段"
            ),
        )
    )

    # 1b. Chinese language consistency & language-drift self-healing check
    all_prose = "\n".join(
        [s.heading for s in draft.sections]
        + [p for s in draft.sections for p in s.paragraphs]
        + [n for s in draft.sections for n in s.editor_notes]
    )
    chinese_ratio_pct = round(compute_cjk_ratio(all_prose) * 100.0, 1)
    drifted_sec_ids: list[str] = []
    for s in draft.sections:
        sec_drifted, _ = is_section_language_drifted(s.heading, s.paragraphs, s.editor_notes)
        if sec_drifted:
            drifted_sec_ids.append(s.section_id)
    checks.append(
        VerifyCheckItem(
            name="中文一致性与语言漂移自愈",
            passed=len(drifted_sec_ids) == 0 and chinese_ratio_pct >= 35.0,
            detail=(
                f"全文中文占比 {chinese_ratio_pct}%（目标 >= 35%），"
                f"残留英文漂移章节 {len(drifted_sec_ids)} 节"
                + (f"（{', '.join(drifted_sec_ids)}）" if drifted_sec_ids else "")
                + f"，流水线自动自愈 {draft.language_drift_repaired_chunks} 个分段"
            ),
        )
    )

    # 2. Image & cover asset existence + resolution check
    included_slots = [s for s in slots if s.included and s.selected_filename]
    missing_imgs = []
    low_res_imgs = []
    for s in included_slots:
        p = out_dir / "figures" / f"{s.slot_id}.jpg"
        if not p.is_file():
            missing_imgs.append(s.slot_id)
        else:
            with Image.open(p) as im:
                if im.width < 480:
                    low_res_imgs.append(f"{s.slot_id}({im.width}px)")

    checks.append(
        VerifyCheckItem(
            name="配图资产完整性",
            passed=len(missing_imgs) == 0 and len(low_res_imgs) == 0,
            detail=(
                f"全部 {len(included_slots)} 张配图文件存在且清晰度达标"
                if not missing_imgs and not low_res_imgs
                else f"缺失={missing_imgs}, 低分辨率={low_res_imgs}"
            ),
        )
    )

    # 3. PDF page & blank-page check via PyMuPDF
    pdf_pages = 0
    empty_pages = 0
    if pdf_path and pdf_path.is_file():
        with fitz.open(str(pdf_path)) as doc:
            pdf_pages = len(doc)
            for idx, page in enumerate(doc):
                txt = (page.get_text("text") or "").strip()
                imgs = page.get_images()
                if len(txt) < 12 and len(imgs) == 0:
                    empty_pages += 1
                # Render first 2 pages preview thumbnails for quick spot-check
                if idx < 2:
                    pix = page.get_pixmap(matrix=fitz.Matrix(1.2, 1.2))
                    pix.save(str(out_dir / f"pdf_preview_p{idx + 1}.png"))

        checks.append(
            VerifyCheckItem(
                name="PDF 编译与空白页校验",
                passed=pdf_pages >= 2 and empty_pages == 0,
                detail=f"共生成 {pdf_pages} 页 PDF，空白页 {empty_pages} 页",
            )
        )
    else:
        checks.append(
            VerifyCheckItem(
                name="PDF 编译与空白页校验",
                passed=False,
                detail="未生成 PDF 文件（请检查本机 xelatex 环境）",
            )
        )

    # 4. VLM filtering & Human-in-the-loop override telemetry
    total_cands = sum(len(s.candidates) for s in slots)
    vlm_rejected = sum(1 for s in slots for c in s.candidates if c.rejected)
    human_overridden = sum(
        1
        for s in slots
        if (s.selected_filename != s.vlm_recommended_filename) or (not s.included)
    )
    checks.append(
        VerifyCheckItem(
            name="VLM 选帧与人工复核统计",
            passed=True,
            detail=(
                f"共抽帧 {total_cands} 张，VLM 过滤劣质帧 {vlm_rejected} 张，"
                f"人工调整/剔除 {human_overridden}/{len(slots)} 个插图位"
            ),
        )
    )

    return VerifyReport(
        passed=all(c.passed for c in checks),
        transcript_coverage_pct=coverage_pct,
        chinese_ratio_pct=chinese_ratio_pct,
        drifted_sections=len(drifted_sec_ids),
        language_drift_repaired_chunks=draft.language_drift_repaired_chunks,
        over_compressed_repaired_chunks=draft.over_compressed_repaired_chunks,
        min_section_retention_pct=min_section_retention_pct,
        total_figures_requested=len(slots),
        total_candidates_extracted=total_cands,
        vlm_rejected_candidates=vlm_rejected,
        human_overridden_slots=human_overridden,
        final_figures_included=len(included_slots),
        pdf_pages=pdf_pages,
        empty_pdf_pages=empty_pages,
        checks=checks,
    )


async def run_render_and_verify(
    meta: MediaMetadata,
    transcript: TranscriptArtifact,
    draft: DraftArtifact,
    slots: list[FrameSlot],
    job_dir: Path,
    log: Callable[[str], None],
) -> VerifyReport:
    out_dir = job_dir / "06_output"
    fig_dir = out_dir / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    fig_dir.mkdir(parents=True, exist_ok=True)

    # Copy cover and selected full-res frames into 06_output
    if meta.cover_path:
        src_cover = job_dir / meta.cover_path
        if src_cover.is_file():
            shutil.copy2(src_cover, out_dir / "cover.jpg")

    for slot in slots:
        if slot.included and slot.selected_filename:
            src_frame = job_dir / "frames" / slot.slot_id / slot.selected_filename
            if src_frame.is_file():
                shutil.copy2(src_frame, fig_dir / f"{slot.slot_id}.jpg")

    tex_path = await asyncio.to_thread(_render_latex_source, meta, transcript, draft, slots, out_dir)
    md_preview = await asyncio.to_thread(_render_website_markdown, meta, draft, slots, out_dir)
    (out_dir / "note.md").write_text(md_preview, encoding="utf-8")

    pdf_path = await asyncio.to_thread(_compile_pdf, tex_path, log)
    report = await asyncio.to_thread(
        _run_verify_checks, meta, transcript, draft, slots, out_dir, pdf_path
    )
    (out_dir / "verify_report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    log(
        f"[verify] Passed={report.passed} | Coverage={report.transcript_coverage_pct}% "
        f"| PDF={report.pdf_pages}p | Figures={report.final_figures_included}/{report.total_figures_requested}"
    )
    return report


def _git_commit_and_push_published(
    repo_dir: Path,
    slug: str,
    rel_paths: list[str],
) -> tuple[bool, str | None, str]:
    """Safely stage & commit ONLY the published note's paths and push to trigger Vercel deploy."""
    if not shutil.which("git"):
        return False, None, "本机未检测到 git，已仅写入本地目录。"
    if not (repo_dir / ".git").exists():
        return False, None, "目标目录不是 Git 仓库，已仅写入本地目录。"

    existing_rel = [p for p in rel_paths if (repo_dir / p).exists()]
    if not existing_rel:
        return False, None, "未找到可提交的发布文件。"

    def _run_git(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    add_res = _run_git(["add", "--", *existing_rel], timeout=30)
    if add_res.returncode != 0:
        return False, None, f"git add 失败：{(add_res.stderr or add_res.stdout).strip()[-240:]}"

    diff_res = _run_git(["diff", "--cached", "--name-only", "--", *existing_rel], timeout=15)
    commit_hash: str | None = None
    if (diff_res.stdout or "").strip():
        commit_res = _run_git(
            ["commit", "-m", f"content(notes): publish {slug}", "--", *existing_rel],
            timeout=30,
        )
        if commit_res.returncode != 0:
            return False, None, f"git commit 失败：{(commit_res.stderr or commit_res.stdout).strip()[-240:]}"
        rev_res = _run_git(["rev-parse", "--short", "HEAD"], timeout=10)
        commit_hash = (rev_res.stdout or "").strip() or None

    push_res = _run_git(["push"], timeout=90)
    if push_res.returncode != 0:
        err_tail = (push_res.stderr or push_res.stdout).strip()[-240:]
        return False, commit_hash, f"本地已提交但 git push 失败：{err_tail}"

    if not commit_hash:
        rev_res = _run_git(["rev-parse", "--short", "HEAD"], timeout=10)
        commit_hash = (rev_res.stdout or "").strip() or None
    return True, commit_hash, f"已推送至远程 Git 仓库（{commit_hash or 'pushed'}），Vercel 约 30–60 秒内自动上线。"


def publish_job_to_nailong_share(
    *,
    job_dir: Path,
    settings: Settings,
    slug: str,
    description: str,
    tags: list[str],
    date_str: str | None = None,
    rebuild_mcp_index: bool = True,
    auto_git_push: bool = False,
) -> dict[str, object]:
    if not settings.nailong_share_dir:
        raise RuntimeError("未配置发布目标目录，请在「设置 → 站点发布」填入本地目录路径。")

    share_dir = settings.nailong_share_dir
    is_custom = settings.publish_mode == "custom_markdown"
    if not is_custom and not share_dir.is_dir():
        raise RuntimeError(f"发布目录不存在：{share_dir}。请在「设置 → 站点发布」检查路径。")
    share_dir.mkdir(parents=True, exist_ok=True)

    out_dir = job_dir / "06_output"
    meta = MediaMetadata.model_validate_json((job_dir / "01_probe.json").read_text(encoding="utf-8"))
    draft = DraftArtifact.model_validate_json((job_dir / "03_draft.json").read_text(encoding="utf-8"))
    review_path = job_dir / "05_review.json"
    frames_path = review_path if review_path.is_file() else (job_dir / "04_frames.json")
    slots = [FrameSlot.model_validate(x) for x in json.loads(frames_path.read_text(encoding="utf-8"))]

    if is_custom:
        notes_dir = share_dir / settings.custom_notes_subdir
        media_target = share_dir / settings.custom_media_subdir / slug
        media_prefix = f"../{settings.custom_media_subdir}/{slug}"
    else:
        notes_dir = share_dir / "src" / "content" / "notes"
        media_target = share_dir / "public" / "media" / slug
        media_prefix = f"/media/{slug}"

    media_target.mkdir(parents=True, exist_ok=True)
    copied_assets: list[str] = []

    if (out_dir / "cover.jpg").is_file():
        shutil.copy2(out_dir / "cover.jpg", media_target / "cover.jpg")
        copied_assets.append("cover.jpg")
    if (out_dir / "note.pdf").is_file():
        shutil.copy2(out_dir / "note.pdf", media_target / "note.pdf")
        copied_assets.append("note.pdf")
    for slot in slots:
        if slot.included and slot.selected_filename:
            fig_src = out_dir / "figures" / f"{slot.slot_id}.jpg"
            if fig_src.is_file():
                shutil.copy2(fig_src, media_target / f"{slot.slot_id}.jpg")
                copied_assets.append(f"{slot.slot_id}.jpg")

    md_text = _render_website_markdown(
        meta,
        draft,
        slots,
        out_dir,
        slug=slug,
        description=description,
        tags=tags,
        date_str=date_str,
        media_url_prefix=media_prefix,
    )
    note_target = notes_dir / f"{slug}.md"
    note_target.parent.mkdir(parents=True, exist_ok=True)
    note_target.write_text(md_text, encoding="utf-8")

    mcp_rebuilt = False
    mcp_output = ""
    if (
        not is_custom
        and rebuild_mcp_index
        and (share_dir / "scripts" / "build-mcp-index.mjs").is_file()
    ):
        res = subprocess.run(
            ["node", "scripts/build-mcp-index.mjs"],
            cwd=str(share_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        mcp_rebuilt = res.returncode == 0
        mcp_output = (res.stdout or res.stderr).strip()[-600:]

    git_pushed = False
    git_commit: str | None = None
    git_message = "仅写入本地目录（未开启自动推送至远程 Git / Vercel）。"
    if not is_custom and auto_git_push:
        rel_paths = [
            f"src/content/notes/{slug}.md",
            f"public/media/{slug}",
            "data/embedding-cache.json",
        ]
        git_pushed, git_commit, git_message = _git_commit_and_push_published(
            share_dir, slug, rel_paths
        )

    base_site = (settings.site_url or "").strip().rstrip("/")
    live_note_url = f"{base_site}/notes/{slug}" if (base_site and not is_custom) else None

    return {
        "slug": slug,
        "publish_mode": settings.publish_mode,
        "site_url": settings.site_url,
        "live_note_url": live_note_url,
        "note_path": str(note_target),
        "media_dir": str(media_target),
        "copied_assets": copied_assets,
        "mcp_rebuilt": mcp_rebuilt,
        "mcp_output": mcp_output,
        "git_pushed": git_pushed,
        "git_commit": git_commit,
        "git_message": git_message,
    }
