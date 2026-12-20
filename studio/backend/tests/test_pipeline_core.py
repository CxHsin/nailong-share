from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.adapters import list_supported_platforms, resolve_adapter
from app.adapters.base import format_duration, format_timestamp, parse_srt_file
from app.db import create_job_record, get_job_record, init_db, update_step_run
from app.llm.client import estimate_cost_cny, extract_json_object
from app.main import app
from app.models import (
    DraftArtifact,
    DraftSection,
    FrameCandidate,
    FrameSlot,
    MediaMetadata,
    TranscriptArtifact,
    TranscriptCue,
)
from app.pipeline.s6_render_verify import _render_latex_source, _render_website_markdown, _run_verify_checks


def test_adapter_registry_routing():
    assert "bilibili" in list_supported_platforms()
    assert "youtube" in list_supported_platforms()

    b1 = resolve_adapter("BV1aZpi6UEF6")
    assert b1.platform == "bilibili"
    assert b1.normalize_url("BV1aZpi6UEF6") == "https://www.bilibili.com/video/BV1aZpi6UEF6/"

    b2 = resolve_adapter("https://b23.tv/abc123")
    assert b2.platform == "bilibili"

    yt = resolve_adapter("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert yt.platform == "youtube"

    try:
        resolve_adapter("https://example.com/unknown")
        assert False, "Expected ValueError for unsupported URL"
    except ValueError as exc:
        assert "SourceAdapter" in str(exc)


def test_srt_parser_and_time_formatters(tmp_path: Path):
    srt = tmp_path / "sample.srt"
    srt.write_text(
        "1\n00:00:01,500 --> 00:00:05,200\n大家好，今天聊聊混合检索。\n\n"
        "2\n00:00:05,300 --> 00:00:10,000\n<b>BM25</b> 加上向量 RRF 非常稳。\n",
        encoding="utf-8",
    )
    cues = parse_srt_file(srt)
    assert len(cues) == 2
    assert cues[0].start_sec == 1.5
    assert cues[1].text == "BM25 加上向量 RRF 非常稳。"
    assert format_timestamp(3661) == "01:01:01"
    assert format_duration(125) == "02:05"


def test_llm_helpers():
    parsed = extract_json_object('Here is result:\n```json\n{"best_label": "B", "score": 9.1}\n```')
    assert parsed["best_label"] == "B"
    cost = estimate_cost_cny("qwen-plus", 10_000, 2_000)
    assert cost > 0


def test_sqlite_checkpoint_and_cost_aggregation(tmp_path: Path):
    db_file = tmp_path / "test.db"
    init_db(db_file)
    job = create_job_record("job001", "https://www.bilibili.com/video/BV1aZpi6UEF6/", "bilibili", True, 6, {}, db_path=db_file)
    assert job.id == "job001"
    assert len(job.steps) == 6

    update_step_run("job001", "edit", status="done", duration_ms=1200, prompt_tokens=5000, completion_tokens=1500, cost_cny=0.007, db_path=db_file)
    update_step_run("job001", "frames", status="done", duration_ms=3400, prompt_tokens=3000, completion_tokens=500, cost_cny=0.00675, db_path=db_file)

    reloaded = get_job_record("job001", db_path=db_file)
    assert reloaded is not None
    assert reloaded.total_prompt_tokens == 8000
    assert reloaded.total_completion_tokens == 2000
    assert abs(reloaded.total_cost_cny - 0.01375) < 1e-6


def test_render_markdown_latex_and_verify(tmp_path: Path):
    out_dir = tmp_path / "06_output"
    fig_dir = out_dir / "figures"
    fig_dir.mkdir(parents=True)

    # Create valid cover & figure images
    Image.new("RGB", (1280, 720), color=(30, 80, 120)).save(out_dir / "cover.jpg")
    Image.new("RGB", (1280, 720), color=(60, 110, 150)).save(fig_dir / "fig_01.jpg")

    meta = MediaMetadata(
        platform="bilibili",
        source_id="BV1test",
        url="https://www.bilibili.com/video/BV1test/",
        title="测试精读视频",
        channel="测试UP主",
        publish_date="2026-12-20",
        duration_sec=120,
        duration_label="02:00",
        cover_path="cover.jpg",
    )
    transcript = TranscriptArtifact(
        source="人工 CC",
        cues=[
            TranscriptCue(index=1, start_sec=0.0, end_sec=60.0, text="第一段讲解"),
            TranscriptCue(index=2, start_sec=60.0, end_sec=120.0, text="第二段讲解"),
        ],
    )
    draft = DraftArtifact(
        title="测试精读视频：图文精读稿",
        description="这是一段测试简介。",
        suggested_tags=["智能体", "测试"],
        sections=[
            DraftSection(
                section_id="sec_01",
                heading="核心架构讲解",
                start_sec=0.0,
                end_sec=120.0,
                time_range="00:00:00--00:02:00",
                paragraphs=["讲者先给出了架构图并说明边界条件（100% 覆盖 & 验证）。"],
                editor_notes=["编者补充说明。"],
            )
        ],
    )
    slots = [
        FrameSlot(
            slot_id="fig_01",
            section_id="sec_01",
            section_heading="核心架构讲解",
            time_range="00:00:15--00:00:45",
            start_sec=15.0,
            end_sec=45.0,
            excerpt="讲者先给出了架构图",
            caption="核心架构总览图",
            included=True,
            selected_filename="B_00030.jpg",
            vlm_recommended_filename="A_00020.jpg",
            candidates=[
                FrameCandidate(frame_ts=20.0, frame_label="00:00:20", filename="A_00020.jpg", width=1280, height=720, vlm_score=8.0, rejected=False),
                FrameCandidate(frame_ts=30.0, frame_label="00:00:30", filename="B_00030.jpg", width=1280, height=720, vlm_score=9.1, rejected=False),
                FrameCandidate(frame_ts=40.0, frame_label="00:00:40", filename="C_00040.jpg", width=1280, height=720, vlm_score=3.0, rejected=True),
            ],
        )
    ]

    tex_path = _render_latex_source(meta, transcript, draft, slots, out_dir)
    tex_text = tex_path.read_text(encoding="utf-8")
    assert r"\section{核心架构讲解}" in tex_text
    assert r"100\% 覆盖 \& 验证" in tex_text

    md_text = _render_website_markdown(meta, draft, slots, out_dir, slug="test-note")
    assert 'cover: "/media/test-note/cover.jpg"' in md_text
    assert 'src="/media/test-note/fig_01.jpg"' in md_text

    report = _run_verify_checks(meta, transcript, draft, slots, out_dir, pdf_path=None)
    assert report.transcript_coverage_pct == 100.0
    assert report.vlm_rejected_candidates == 1
    assert report.human_overridden_slots == 1


def test_api_health_and_validation():
    client = TestClient(app)
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "bilibili" in body["supported_platforms"]

    s = client.get("/api/settings")
    assert s.status_code == 200
    assert "asr_model" in s.json()

    bad = client.post("/api/jobs", json={"url": "https://unsupported.invalid/123"})
    assert bad.status_code == 400


def test_asr_chunk_splitter_and_ahash(tmp_path: Path):
    from app.pipeline.s2_transcribe import _split_chunk_text_into_cues
    from app.pipeline.s4_frames import _compute_ahash, _hamming_distance

    cues = _split_chunk_text_into_cues("第一句话讲解背景。第二句话给出结论！", 1, 60, 180.0, 1)
    assert len(cues) == 2
    assert cues[0].start_sec == 60.0
    assert cues[1].end_sec <= 120.0

    p1 = tmp_path / "a.jpg"
    p2 = tmp_path / "b.jpg"
    Image.new("RGB", (64, 64), color=(100, 100, 100)).save(p1)
    Image.new("RGB", (64, 64), color=(102, 102, 102)).save(p2)
    assert _hamming_distance(_compute_ahash(p1), _compute_ahash(p2)) <= 2

    from app.pipeline.s6_render_verify import _render_inline_latex
    tex = _render_inline_latex("重点是 **BM25 + RRF**，模型用 `qwen3-vl-plus`（100% 稳定）。")
    assert r"\textbf{BM25 + RRF}" in tex
    assert r"\texttt{qwen3-vl-plus}" in tex
    assert r"100\%" in tex


def test_canonical_urls_idempotency_and_crash_recovery(tmp_path: Path):
    from app.db import (
        delete_job_record,
        find_existing_job,
        reconcile_interrupted_jobs,
        update_job_fields,
    )
    from app.models import JobStatus

    b = resolve_adapter("https://www.bilibili.com/video/BV1w6mQz9ECM/?vd_source=abc&spm_id_from=333")
    assert b.normalize_url("https://www.bilibili.com/video/BV1w6mQz9ECM/?vd_source=abc") == "https://www.bilibili.com/video/BV1w6mQz9ECM/"
    assert b.normalize_url("https://www.bilibili.com/video/BV1w6mQz9ECM/?p=2&vd_source=abc") == "https://www.bilibili.com/video/BV1w6mQz9ECM/?p=2"

    y = resolve_adapter("https://youtu.be/dQw4w9WgXcQ?si=xyz&t=42")
    assert y.normalize_url("https://youtu.be/dQw4w9WgXcQ?si=xyz&t=42") == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    db_file = tmp_path / "recovery.db"
    init_db(db_file)
    canonical = "https://www.bilibili.com/video/BV1w6mQz9ECM/"
    create_job_record("j1", canonical, "bilibili", False, 6, {"mode": "illustrated_transcript"}, db_path=db_file)
    update_job_fields("j1", status=JobStatus.RUNNING.value, current_step="transcribe", db_path=db_file)
    update_step_run("j1", "probe", status="done", db_path=db_file)
    update_step_run("j1", "transcribe", status="running", db_path=db_file)

    # Idempotency lookup matches same URL+mode, ignores different mode
    assert find_existing_job(canonical, "illustrated_transcript", db_path=db_file) is not None
    assert find_existing_job(canonical, "structured_notes", db_path=db_file) is None

    # Crash recovery reconciles stale running job while preserving completed probe step
    recovered = reconcile_interrupted_jobs(db_path=db_file)
    assert recovered == 1
    j1 = get_job_record("j1", db_path=db_file)
    assert j1 is not None and j1.status == JobStatus.FAILED
    step_statuses = {s.step_name: s.status for s in j1.steps}
    assert step_statuses["probe"] == "done"
    assert step_statuses["transcribe"] == "failed"

    # Delete removes record cleanly
    assert delete_job_record("j1", db_path=db_file) is True
    assert get_job_record("j1", db_path=db_file) is None


def test_timestamp_clamping_sanitization_and_sentence_trim():
    from app.pipeline.s3_edit import (
        _clamp_time_range,
        _sanitize_inline_markdown,
        _trim_to_sentence,
    )

    # Relative timestamp (34s) inside a 3000s..3900s chunk should be shifted into absolute range
    s, e = _clamp_time_range(34.0, 42.0, 3000.0, 3900.0)
    assert s == 3034.0 and e == 3042.0

    # Stray unclosed backtick should be sanitized rather than corrupting inline code spans
    cleaned = _sanitize_inline_markdown("在 `Grok Build 中配置 `webhook` 触发器")
    assert "`" not in cleaned

    # Description trim should never cut mid-parenthesis without closing punctuation
    trimmed = _trim_to_sentence("第一句完整概括核心观点。第二句解释工程底层（RL、分布式训练与验证", max_len=24)
    assert trimmed == "第一句完整概括核心观点。"

    # Minutes-instead-of-seconds hallucination (29.53 inside 1773s..2673s chunk) should scale x60
    ms, me = _clamp_time_range(29.53, 31.0, 1773.0, 2673.0)
    assert ms == 1773.0 and abs(me - 1860.0) < 0.01

    # Single-asterisk *italic* should be stripped while preserving **bold**
    italic_cleaned = _sanitize_inline_markdown("构建 **high-trust loop**，其中 Agent 写出 *good* code *and* 自检。")
    assert "**high-trust loop**" in italic_cleaned
    assert "*good*" not in italic_cleaned
    assert "good code and" in italic_cleaned


def test_youtube_srt_dedupe_and_subtitle_priority(tmp_path: Path):
    from app.adapters.youtube import YouTubeAdapter

    yt_srt = tmp_path / "sub.en-orig.srt"
    yt_srt.write_text(
        "1\n00:00:13,000 --> 00:00:15,310\n\n>> Okay. Hello everyone.\n\n"
        "2\n00:00:15,310 --> 00:00:15,320\n>> Okay. Hello everyone.\n \n\n"
        "3\n00:00:15,320 --> 00:00:18,350\n>> Okay. Hello everyone.\nhere. My name is Zach Lloyd.\n\n"
        "4\n00:00:18,350 --> 00:00:18,360\nhere. My name is Zach Lloyd.\n \n\n"
        "5\n00:00:18,360 --> 00:00:20,030\nhere. My name is Zach Lloyd.\nToday I'm talking about factories.\n",
        encoding="utf-8",
    )
    raw = parse_srt_file(yt_srt, dedupe_rolling=False)
    deduped = parse_srt_file(yt_srt, dedupe_rolling=True)
    assert len(raw) == 5
    assert len(deduped) == 3
    assert [c.text for c in deduped] == [
        ">> Okay. Hello everyone.",
        "here. My name is Zach Lloyd.",
        "Today I'm talking about factories.",
    ]

    adapter = YouTubeAdapter()
    meta = MediaMetadata(
        platform="youtube",
        source_id="tUPPVhBBcoM",
        url="https://www.youtube.com/watch?v=tUPPVhBBcoM",
        title="Software Factory",
        subtitle_langs=["auto:zh-Hans", "auto:en", "auto:en-orig", "auto:ja"],
    )
    cands = adapter._select_subtitle_candidates(meta)
    # Must pick original auto-caption en-orig first and never request 429-prone machine-translated auto:zh-Hans
    assert cands[0] == ("en-orig", True)
    assert ("zh-Hans", True) not in cands


def test_language_drift_detection_and_verify_gate(tmp_path: Path):
    from app.pipeline.s3_edit import compute_cjk_ratio, is_section_language_drifted

    # Bilingual tech Chinese prose should NOT trigger language drift
    ok_drifted, ok_ratio = is_section_language_drifted(
        "工程师的新杠杆点：用 DSL 与 Agent 提升工程效率",
        ["基于 React 与 TypeScript 生态，构建高信任闭环（high-trust loop）是软件工厂的核心前提。"],
        [],
    )
    assert ok_drifted is False
    assert ok_ratio > 0.35

    # Pure English drifted section (real Lauren Tan 100-min bad case) MUST trigger drift detector
    bad_drifted, bad_ratio = is_section_language_drifted(
        "Why 'software factory' is a misleading term",
        [
            "Lauren explicitly resists the term software factory — not because automation is bad, "
            "but because it falsely implies that scale can precede quality. Don't automate a bad loop."
        ],
        ["The potato pyramid is an inverted hierarchy shifting review from humans to deterministic tools."],
    )
    assert bad_drifted is True
    assert bad_ratio == 0.0
    assert compute_cjk_ratio("Hello world") == 0.0

    # Verify gate catches drifted sections deterministically
    out_dir = tmp_path / "06_output"
    (out_dir / "figures").mkdir(parents=True)
    meta = MediaMetadata(
        platform="youtube",
        source_id="vid1",
        url="https://www.youtube.com/watch?v=vid1",
        title="Software Factory",
        duration_sec=600,
    )
    transcript = TranscriptArtifact(
        source="YouTube 自动原声字幕 (en-orig)",
        language="en",
        cues=[TranscriptCue(index=1, start_sec=0.0, end_sec=600.0, text="Software engineering factory loop " * 30)],
    )
    drifted_draft = DraftArtifact(
        title="Software Factory",
        description="测试英文漂移拦截。",
        sections=[
            DraftSection(
                section_id="sec_01",
                heading="Why 'software factory' is misleading",
                start_sec=0.0,
                end_sec=600.0,
                time_range="00:00:00--00:10:00",
                paragraphs=[
                    "Instead, she pivots to trust as the foundational metric. A true factory is about "
                    "achieving a high-trust loop where the agent writes good code and verifies its own work."
                ],
            )
        ],
    )
    bad_report = _run_verify_checks(meta, transcript, drifted_draft, [], out_dir, pdf_path=None)
    assert bad_report.drifted_sections == 1
    assert bad_report.chinese_ratio_pct == 0.0
    lang_check = next(c for c in bad_report.checks if "语言漂移" in c.name)
    assert lang_check.passed is False

    # Repaired Chinese draft passes the language consistency check (and English-source retention check)
    repaired_draft = DraftArtifact(
        title="Software Factory",
        description="关于高信任闭环与软件工厂的精读笔记。",
        mode="illustrated_transcript",
        language_drift_repaired_chunks=1,
        sections=[
            DraftSection(
                section_id="sec_01",
                heading="为什么“软件工厂”容易误导：核心是高信任闭环",
                start_sec=0.0,
                end_sec=600.0,
                time_range="00:00:00--00:10:00",
                paragraphs=[
                    "我其实一直对“软件工厂”这个词保持警惕，并不是因为自动化不好，而是因为它很容易让人误以为只要堆吞吐量就行。真正决定自动化成败的不是吞吐量，而是我们能不能先建立一个高信任闭环（high-trust loop）：让 Agent 不仅能写代码，还能通过单元测试、静态分析、类型检查与运行时校验完成自我验证。",
                    "只有当这个内环足够可靠时，我们在外环加上 webhook 触发器或定时 routine 才不会把低质量产物成倍放大。就像做 T 恤的工厂，如果次品率很高，首要任务绝不是加快流水线速度，而是先把质量根基打牢，把人工逐条盯梢的成本逐步上移到确定性的自动化工具链里。"
                ],
            )
        ],
    )
    good_report = _run_verify_checks(meta, transcript, repaired_draft, [], out_dir, pdf_path=None)
    assert good_report.drifted_sections == 0
    assert good_report.chinese_ratio_pct >= 70.0
    assert good_report.language_drift_repaired_chunks == 1
    good_lang_check = next(c for c in good_report.checks if "语言漂移" in c.name)
    assert good_lang_check.passed is True
    good_cov_check = next(c for c in good_report.checks if "时间轴覆盖率" in c.name)
    assert good_cov_check.passed is True


def test_custom_publish_target_and_toolchain_api(tmp_path: Path):
    from app.config import Settings
    from app.pipeline.s6_render_verify import publish_job_to_nailong_share

    client = TestClient(app)
    health = client.get("/api/health").json()
    assert "purpose" in health["toolchain"]["yt-dlp"]
    assert "install_hint" in health["toolchain"]["yt-dlp"]

    from app.models import PublishRequest
    req = PublishRequest(slug="Factory_Engineering ", description="自动规范化大小写 slug 测试")
    assert req.slug == "factory-engineering"

    # Non-whitelisted tool name must be rejected with 422
    bad_install = client.post("/api/toolchain/install", json={"tool": "rm -rf /"})
    assert bad_install.status_code == 422

    # Custom Markdown directory publish mode writes relative asset paths cleanly
    job_dir = tmp_path / "job_custom"
    out_dir = job_dir / "06_output"
    (out_dir / "figures").mkdir(parents=True)
    Image.new("RGB", (640, 360), color=(40, 90, 140)).save(out_dir / "cover.jpg")
    (out_dir / "note.pdf").write_bytes(b"%PDF-1.4 mock")

    meta = MediaMetadata(
        platform="youtube",
        source_id="abc",
        url="https://www.youtube.com/watch?v=abc",
        title="自定义发布测试",
        channel="测试作者",
        duration_sec=120,
        duration_label="02:00",
        cover_path="cover.jpg",
    )
    draft = DraftArtifact(
        title="自定义发布测试",
        description="测试导出至任意 Markdown 知识库目录。",
        suggested_tags=["测试"],
        sections=[
            DraftSection(
                section_id="sec_01",
                heading="第一节",
                start_sec=0.0,
                end_sec=120.0,
                time_range="00:00:00--00:02:00",
                paragraphs=["这是正文。"],
            )
        ],
    )
    (job_dir / "01_probe.json").write_text(meta.model_dump_json(), encoding="utf-8")
    (job_dir / "03_draft.json").write_text(draft.model_dump_json(), encoding="utf-8")
    (job_dir / "04_frames.json").write_text("[]", encoding="utf-8")

    custom_root = tmp_path / "my_obsidian_vault"
    custom_settings = Settings(
        api_key="",
        base_url="https://api.openai.com/v1",
        text_model="gpt-4o-mini",
        vision_model="gpt-4o-mini",
        asr_model="whisper-1",
        nailong_share_dir=custom_root,
        site_name="My Vault",
        site_url="https://my-vault.example.com",
        publish_mode="custom_markdown",
        custom_notes_subdir="articles",
        custom_media_subdir="assets",
        cookies_from_browser=None,
        bilibili_cookie=None,
    )
    res = publish_job_to_nailong_share(
        job_dir=job_dir,
        settings=custom_settings,
        slug="custom-test",
        description="自定义发布简介。",
        tags=["测试"],
    )
    assert res["publish_mode"] == "custom_markdown"
    assert res["mcp_rebuilt"] is False
    note_file = custom_root / "articles" / "custom-test.md"
    assert note_file.is_file()
    md_content = note_file.read_text(encoding="utf-8")
    assert '"../assets/custom-test/cover.jpg"' in md_content
    assert (custom_root / "assets" / "custom-test" / "note.pdf").is_file()


def test_lossless_chunking_and_anti_compression_guard(tmp_path: Path):
    from app.pipeline.s3_edit import _chunk_cues, is_chunk_over_compressed

    # 1. Char-bounded chunking splits a dense 12-minute talk into focused lossless slices
    cues = [
        TranscriptCue(index=i + 1, start_sec=i * 30.0, end_sec=(i + 1) * 30.0, text="这是一段完整的技术原话讲解细节。" * 15)
        for i in range(24)
    ]
    chunks = _chunk_cues(cues, max_cues_per_chunk=120, max_window_sec=240.0, max_chunk_chars=2400)
    assert len(chunks) >= 3
    for ch in chunks:
        assert (ch[-1].end_sec - ch[0].start_sec) <= 270.0

    # 2. Over-compressed English chunk (11.7% real bad case) triggers guard
    en_chunk = [
        TranscriptCue(index=1, start_sec=0.0, end_sec=240.0, text="We built a software factory loop with agents and verifiers. " * 40)
    ]
    compressed_out = {
        "sections": [
            {"paragraphs": ["本文总结了软件工厂的核心闭环和代理协作机制。"]}
        ]
    }
    flagged, ratio, reason = is_chunk_over_compressed(en_chunk, compressed_out)
    assert flagged is True
    assert ratio < 0.24
    assert "保留率" in reason

    # 3. Third-person summary-voice leakage triggers guard even when length is moderate
    zh_chunk = [
        TranscriptCue(index=1, start_sec=0.0, end_sec=60.0, text="我今天想聊一下为什么我们需要把心智模式从写代码切到建系统，这背后有三个非常具体的工程挑战。")
    ]
    third_person_out = {
        "sections": [
            {
                "paragraphs": [
                    "讲者强调工程师必须主动切换心智模式，从写代码转向构建自动化系统。",
                    "他指出这一新范式被称为元工程，并介绍了三个具体的工程挑战与实践路径。",
                ]
            }
        ]
    }
    flagged_tp, _, reason_tp = is_chunk_over_compressed(zh_chunk, third_person_out)
    assert flagged_tp is True
    assert "第三人称" in reason_tp

    # 4. Faithful first-person light-edited transcript passes cleanly
    faithful_out = {
        "sections": [
            {
                "paragraphs": [
                    "我今天想聊一下，为什么我们需要把心智模式从“亲手写代码”切到“建系统”，这背后其实有三个非常具体的工程挑战。",
                ]
            }
        ]
    }
    flagged_ok, _, _ = is_chunk_over_compressed(zh_chunk, faithful_out)
    assert flagged_ok is False

    # 5. Verify gate catches "detailed front half + compressed back half"
    out_dir = tmp_path / "06_output"
    (out_dir / "figures").mkdir(parents=True)
    meta = MediaMetadata(platform="bilibili", source_id="BVx", url="https://b23.tv/x", title="测试保真")
    tr = TranscriptArtifact(
        source="人工 CC",
        cues=[
            TranscriptCue(index=1, start_sec=0.0, end_sec=120.0, text="前半段原话内容非常完整详实。" * 25),
            TranscriptCue(index=2, start_sec=120.0, end_sec=240.0, text="后半段原话同样包含大量例子与推导。" * 25),
        ],
    )
    half_compressed = DraftArtifact(
        title="测试保真",
        description="测试前后保真不一致拦截。",
        mode="illustrated_transcript",
        sections=[
            DraftSection(
                section_id="sec_01",
                heading="前半段完整保留",
                start_sec=0.0,
                end_sec=120.0,
                time_range="00:00:00--00:02:00",
                paragraphs=["前半段原话内容非常完整详实。" * 22],
            ),
            DraftSection(
                section_id="sec_02",
                heading="后半段被偷懒压缩",
                start_sec=120.0,
                end_sec=240.0,
                time_range="00:02:00--00:04:00",
                paragraphs=["后半段简单总结了几句结论。"],
            ),
        ],
    )
    rep = _run_verify_checks(meta, tr, half_compressed, [], out_dir, pdf_path=None)
    assert rep.min_section_retention_pct < 20.0
    cov_check = next(c for c in rep.checks if "时间轴覆盖率" in c.name)
    assert cov_check.passed is False


def test_outline_consolidation_lossless_and_guards():
    from app.models import FigureRequest
    from app.pipeline.s3_edit import _target_max_sections, apply_outline_consolidation

    assert _target_max_sections(600) == 5
    assert 5 <= _target_max_sections(1200) <= 6
    assert _target_max_sections(5640) == 12

    sections = [
        DraftSection(
            section_id=f"sec_{i:02d}",
            heading=f"小节 {i}",
            start_sec=(i - 1) * 240.0,
            end_sec=i * 240.0,
            time_range=f"{format_timestamp((i - 1) * 240.0)}--{format_timestamp(i * 240.0)}",
            paragraphs=[f"第 {i} 节完整正文段落。"],
            editor_notes=[f"注 {i}"] if i % 2 == 0 else [],
            figure_requests=[
                FigureRequest(slot_id=f"fig_{i:02d}", start_sec=(i - 1) * 240.0 + 10, end_sec=(i - 1) * 240.0 + 30, reason="图", caption_draft="图注")
            ] if i in (2, 5) else [],
        )
        for i in range(1, 7)
    ]

    # Valid contiguous consolidation preserves 100% of paragraphs, notes, and figure slots
    plan = [
        {"heading": "大章一：背景与起点", "section_ids": ["sec_01", "sec_02", "sec_03"]},
        {"heading": "大章二：闭环与落地", "section_ids": ["sec_04", "sec_05", "sec_06"]},
    ]
    merged = apply_outline_consolidation(sections, plan)
    assert merged is not None
    assert len(merged) == 2
    assert merged[0].section_id == "sec_01"
    assert merged[0].start_sec == 0.0 and merged[0].end_sec == 720.0
    assert merged[1].start_sec == 720.0 and merged[1].end_sec == 1440.0
    assert sum(len(s.paragraphs) for s in merged) == 6
    assert sum(len(s.editor_notes) for s in merged) == 3
    assert [f.slot_id for s in merged for f in s.figure_requests] == ["fig_02", "fig_05"]

    # Invalid plan (missing sec_06) MUST be rejected with zero data loss
    assert apply_outline_consolidation(sections, [{"heading": "缺一节", "section_ids": ["sec_01", "sec_02", "sec_03", "sec_04", "sec_05"]}]) is None
    # Invalid plan (out of order) MUST be rejected
    assert apply_outline_consolidation(sections, [
        {"heading": "乱序", "section_ids": ["sec_02", "sec_01", "sec_03", "sec_04", "sec_05", "sec_06"]}
    ]) is None
