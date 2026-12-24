from __future__ import annotations

from enum import Enum
import re
from typing import Any
from pydantic import BaseModel, Field, field_validator


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_REVIEW = "waiting_review"
    READY = "ready"
    PUBLISHED = "published"
    FAILED = "failed"


class StepName(str, Enum):
    PROBE = "probe"
    TRANSCRIBE = "transcribe"
    EDIT = "edit"
    FRAMES = "frames"
    REVIEW = "review"
    RENDER = "render"


STEP_ORDER: list[StepName] = [
    StepName.PROBE,
    StepName.TRANSCRIBE,
    StepName.EDIT,
    StepName.FRAMES,
    StepName.REVIEW,
    StepName.RENDER,
]


class MediaMetadata(BaseModel):
    platform: str
    source_id: str
    url: str
    title: str
    channel: str = "未知作者"
    publish_date: str = "未知"
    duration_sec: int = 0
    duration_label: str = "未知"
    cover_url: str = ""
    cover_path: str | None = None
    subtitle_langs: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)


class TranscriptCue(BaseModel):
    index: int
    start_sec: float
    end_sec: float
    text: str


class TranscriptArtifact(BaseModel):
    source: str  # e.g. "人工 CC (zh-CN)" | "自动字幕 (ai-zh)" | "Whisper ASR"
    language: str = "zh"
    cues: list[TranscriptCue] = Field(default_factory=list)


class FigureRequest(BaseModel):
    slot_id: str
    start_sec: float
    end_sec: float
    reason: str
    caption_draft: str


class DraftSection(BaseModel):
    section_id: str
    heading: str
    start_sec: float
    end_sec: float
    time_range: str
    paragraphs: list[str] = Field(default_factory=list)
    editor_notes: list[str] = Field(default_factory=list)
    figure_requests: list[FigureRequest] = Field(default_factory=list)


class DraftArtifact(BaseModel):
    title: str
    description: str
    mode: str = "illustrated_transcript"
    suggested_slug: str = ""
    suggested_tags: list[str] = Field(default_factory=list)
    sections: list[DraftSection] = Field(default_factory=list)
    language_drift_repaired_chunks: int = 0
    over_compressed_repaired_chunks: int = 0


class FrameCandidate(BaseModel):
    frame_ts: float
    frame_label: str
    filename: str
    width: int = 0
    height: int = 0
    vlm_score: float = 0.0
    vlm_reason: str = ""
    rejected: bool = False


class FrameSlot(BaseModel):
    slot_id: str
    section_id: str
    section_heading: str
    time_range: str
    start_sec: float
    end_sec: float
    excerpt: str
    caption: str
    included: bool = True
    selected_filename: str | None = None
    vlm_recommended_filename: str | None = None
    candidates: list[FrameCandidate] = Field(default_factory=list)


class VerifyCheckItem(BaseModel):
    name: str
    passed: bool
    detail: str


class VerifyReport(BaseModel):
    passed: bool
    transcript_coverage_pct: float = 0.0
    chinese_ratio_pct: float = 0.0
    drifted_sections: int = 0
    language_drift_repaired_chunks: int = 0
    over_compressed_repaired_chunks: int = 0
    min_section_retention_pct: float = 100.0
    total_figures_requested: int = 0
    total_candidates_extracted: int = 0
    vlm_rejected_candidates: int = 0
    human_overridden_slots: int = 0
    final_figures_included: int = 0
    pdf_pages: int = 0
    empty_pdf_pages: int = 0
    checks: list[VerifyCheckItem] = Field(default_factory=list)


class StepRunRecord(BaseModel):
    step_name: str
    status: str = "pending"
    duration_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_cny: float = 0.0
    artifact_path: str | None = None
    error_message: str | None = None
    updated_at: str = ""


class CreateJobRequest(BaseModel):
    url: str = Field(..., min_length=4)
    mode: str = Field(default="illustrated_transcript", pattern=r"^(illustrated_transcript|structured_notes)$")
    pause_for_review: bool = False
    max_figures: int = Field(default=8, ge=1, le=20)
    force_new: bool = False
    text_model: str | None = None
    vision_model: str | None = None


class UpdateSettingsRequest(BaseModel):
    api_key: str | None = None
    base_url: str | None = None
    text_model: str | None = None
    vision_model: str | None = None
    asr_model: str | None = None
    nailong_share_dir: str | None = None
    site_name: str | None = None
    site_url: str | None = None
    publish_mode: str | None = None
    custom_notes_subdir: str | None = None
    custom_media_subdir: str | None = None
    cookies_from_browser: str | None = None
    bilibili_cookie: str | None = None


class InstallToolRequest(BaseModel):
    tool: str = Field(..., pattern=r"^(yt-dlp|ffmpeg|xelatex|node)$")


class FrameSelectionItem(BaseModel):
    slot_id: str
    selected_filename: str | None = None
    caption: str
    included: bool = True


class ConfirmReviewRequest(BaseModel):
    selections: list[FrameSelectionItem]


class PublishRequest(BaseModel):
    slug: str = Field(..., pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str = Field(..., min_length=4)
    tags: list[str] = Field(default_factory=list)
    date: str | None = None
    rebuild_mcp_index: bool = True
    auto_git_push: bool = False

    @field_validator("slug", mode="before")
    @classmethod
    def _normalize_slug(cls, v: Any) -> Any:
        if isinstance(v, str):
            s = v.strip().lower()
            s = re.sub(r"[\s_]+", "-", s)
            s = re.sub(r"[^a-z0-9-]+", "-", s)
            s = re.sub(r"-{2,}", "-", s).strip("-")
            return s
        return v


class JobDetail(BaseModel):
    id: str
    url: str
    platform: str
    mode: str = "illustrated_transcript"
    title: str
    description: str = ""
    channel: str = ""
    publish_date: str = ""
    duration_label: str = ""
    tags: list[str] = Field(default_factory=list)
    cover_url: str | None = None
    status: JobStatus
    current_step: str | None = None
    pause_for_review: bool = True
    max_figures: int = 8
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cost_cny: float = 0.0
    pdf_url: str | None = None
    markdown_url: str | None = None
    published_slug: str | None = None
    verify_report: VerifyReport | None = None
    steps: list[StepRunRecord] = Field(default_factory=list)
    created_at: str
    updated_at: str
