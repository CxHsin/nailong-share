from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from ..config import JOBS_DIR, get_settings
from ..db import get_job_config, get_job_record, update_job_fields, update_step_run, utc_now
from ..llm import OpenAICompatClient, UsageAccumulator
from ..models import (
    DraftArtifact,
    FrameSelectionItem,
    FrameSlot,
    JobStatus,
    MediaMetadata,
    STEP_ORDER,
    StepName,
    TranscriptArtifact,
)
from .s1_probe import run_probe
from .s2_transcribe import run_transcribe
from .s3_edit import run_edit
from .s4_frames import run_frames
from .s6_render_verify import run_render_and_verify


class PipelineEngine:
    """Resumable 6-step async state machine with per-job SSE event broadcasting."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._log_history: dict[str, list[dict[str, Any]]] = {}

    def subscribe(self, job_id: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.setdefault(job_id, set()).add(q)
        # Replay recent logs for late-joining SSE clients
        for ev in self._log_history.get(job_id, [])[-60:]:
            q.put_nowait(ev)
        return q

    def unsubscribe(self, job_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self._subscribers.get(job_id)
        if subs:
            subs.discard(q)

    def emit(self, job_id: str, event_type: str, data: dict[str, Any]) -> None:
        payload = {"type": event_type, "ts": utc_now(), **data}
        hist = self._log_history.setdefault(job_id, [])
        hist.append(payload)
        if len(hist) > 300:
            del hist[:100]
        for q in list(self._subscribers.get(job_id, set())):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    def start_job(self, job_id: str, *, from_step: StepName | None = None) -> None:
        existing = self._tasks.get(job_id)
        if existing and not existing.done():
            raise RuntimeError(f"任务 {job_id} 正在运行中。")
        task = asyncio.create_task(self._run_pipeline(job_id, from_step=from_step))
        self._tasks[job_id] = task

    def is_running(self, job_id: str) -> bool:
        t = self._tasks.get(job_id)
        return bool(t and not t.done())

    def cancel_job(self, job_id: str) -> bool:
        task = self._tasks.get(job_id)
        cancelled_live = False
        if task and not task.done():
            task.cancel()
            cancelled_live = True
        cur = get_job_record(job_id)
        if cur and cur.status in (JobStatus.RUNNING, JobStatus.PENDING):
            failing_step = cur.current_step or StepName.PROBE.value
            update_step_run(
                job_id,
                failing_step,
                status="failed",
                error_message="任务已被用户取消（已完成步骤缓存已保留，可随时断点续跑）",
            )
            update_job_fields(job_id, status=JobStatus.FAILED.value)
            self.emit(job_id, "status", {"status": JobStatus.FAILED.value, "message": "任务已取消"})
        return cancelled_live

    def resume_job(self, job_id: str) -> None:
        """Resume from the first incomplete step without re-running completed checkpoints."""
        self.start_job(job_id, from_step=None)

    def apply_human_review(
        self,
        job_id: str,
        selections: list[FrameSelectionItem],
    ) -> list[FrameSlot]:
        job_dir = JOBS_DIR / job_id
        frames_file = job_dir / "04_frames.json"
        if not frames_file.is_file():
            raise FileNotFoundError("尚未生成候选帧数据，请先完成抽帧核验步骤。")

        slots = [FrameSlot.model_validate(x) for x in json.loads(frames_file.read_text(encoding="utf-8"))]
        sel_map = {s.slot_id: s for s in selections}
        for slot in slots:
            pick = sel_map.get(slot.slot_id)
            if not pick:
                continue
            slot.included = pick.included
            slot.caption = pick.caption.strip() or slot.caption
            if pick.selected_filename:
                slot.selected_filename = pick.selected_filename

        review_file = job_dir / "05_review.json"
        review_file.write_text(
            json.dumps([s.model_dump() for s in slots], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        update_step_run(
            job_id,
            StepName.REVIEW.value,
            status="done",
            artifact_path="05_review.json",
            error_message=None,
        )
        self.emit(job_id, "step", {"step": StepName.REVIEW.value, "status": "done"})
        self.start_job(job_id, from_step=StepName.RENDER)
        return slots

    async def _run_pipeline(self, job_id: str, *, from_step: StepName | None = None) -> None:
        job = get_job_record(job_id)
        if not job:
            return

        settings = get_settings()
        cfg = get_job_config(job_id)
        llm_client = OpenAICompatClient(settings)
        job_dir = JOBS_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)

        def log(msg: str) -> None:
            self.emit(job_id, "log", {"message": msg})

        start_idx = STEP_ORDER.index(from_step) if from_step else 0
        # Reset downstream steps when retrying from a specific step
        if from_step is not None:
            for s in STEP_ORDER[start_idx:]:
                update_step_run(job_id, s.value, status="pending", error_message=None)

        update_job_fields(job_id, status=JobStatus.RUNNING.value)
        self.emit(job_id, "status", {"status": JobStatus.RUNNING.value})

        try:
            for step in STEP_ORDER[start_idx:]:
                # Skip already-completed steps unless retrying from this step
                cur_job = get_job_record(job_id)
                step_rec = next((r for r in cur_job.steps if r.step_name == step.value), None) if cur_job else None
                if from_step is None and step_rec and step_rec.status == "done":
                    log(f"[engine] Skipping completed checkpoint: {step.value}")
                    continue

                update_job_fields(job_id, current_step=step.value)
                update_step_run(job_id, step.value, status="running", error_message=None)
                self.emit(job_id, "step", {"step": step.value, "status": "running"})

                t0 = time.perf_counter()
                usage_acc = UsageAccumulator()

                if step == StepName.PROBE:
                    meta = await run_probe(job.url, job_dir, settings, log)
                    update_job_fields(job_id, title=meta.title, platform=meta.platform)
                    artifact = "01_probe.json"

                elif step == StepName.TRANSCRIBE:
                    meta = MediaMetadata.model_validate_json((job_dir / "01_probe.json").read_text(encoding="utf-8"))
                    await run_transcribe(meta, job_dir, settings, llm_client, usage_acc, log)
                    artifact = "02_transcript.json"

                elif step == StepName.EDIT:
                    meta = MediaMetadata.model_validate_json((job_dir / "01_probe.json").read_text(encoding="utf-8"))
                    transcript = TranscriptArtifact.model_validate_json(
                        (job_dir / "02_transcript.json").read_text(encoding="utf-8")
                    )
                    await run_edit(
                        meta,
                        transcript,
                        job_dir,
                        llm_client,
                        usage_acc,
                        mode=str(cfg.get("mode") or "illustrated_transcript"),
                        max_figures=job.max_figures,
                        text_model=cfg.get("text_model"),
                        log=log,
                    )
                    artifact = "03_draft.json"

                elif step == StepName.FRAMES:
                    meta = MediaMetadata.model_validate_json((job_dir / "01_probe.json").read_text(encoding="utf-8"))
                    draft = DraftArtifact.model_validate_json((job_dir / "03_draft.json").read_text(encoding="utf-8"))
                    await run_frames(
                        meta,
                        draft,
                        job_dir,
                        settings,
                        llm_client,
                        usage_acc,
                        vision_model=cfg.get("vision_model"),
                        log=log,
                    )
                    artifact = "04_frames.json"

                elif step == StepName.REVIEW:
                    frames_file = job_dir / "04_frames.json"
                    slots_raw = json.loads(frames_file.read_text(encoding="utf-8")) if frames_file.is_file() else []
                    if job.pause_for_review and len(slots_raw) > 0:
                        update_job_fields(job_id, status=JobStatus.WAITING_REVIEW.value, current_step=step.value)
                        update_step_run(job_id, step.value, status="waiting", error_message=None)
                        log(f"[review] Paused for Human-in-the-loop frame review ({len(slots_raw)} slots).")
                        self.emit(job_id, "status", {"status": JobStatus.WAITING_REVIEW.value, "step": step.value})
                        return
                    # Auto-approve path
                    (job_dir / "05_review.json").write_text(
                        json.dumps(slots_raw, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    artifact = "05_review.json"

                elif step == StepName.RENDER:
                    meta = MediaMetadata.model_validate_json((job_dir / "01_probe.json").read_text(encoding="utf-8"))
                    transcript = TranscriptArtifact.model_validate_json(
                        (job_dir / "02_transcript.json").read_text(encoding="utf-8")
                    )
                    draft = DraftArtifact.model_validate_json((job_dir / "03_draft.json").read_text(encoding="utf-8"))
                    review_file = job_dir / "05_review.json"
                    frames_file = review_file if review_file.is_file() else (job_dir / "04_frames.json")
                    slots = [
                        FrameSlot.model_validate(x)
                        for x in json.loads(frames_file.read_text(encoding="utf-8"))
                    ]
                    report = await run_render_and_verify(meta, transcript, draft, slots, job_dir, log)
                    update_job_fields(job_id, verify_report_json=report.model_dump_json())
                    artifact = "06_output/verify_report.json"

                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                update_step_run(
                    job_id,
                    step.value,
                    status="done",
                    duration_ms=elapsed_ms,
                    prompt_tokens=usage_acc.prompt_tokens,
                    completion_tokens=usage_acc.completion_tokens,
                    cost_cny=usage_acc.cost_cny,
                    artifact_path=artifact,
                    error_message=None,
                )
                self.emit(
                    job_id,
                    "step",
                    {
                        "step": step.value,
                        "status": "done",
                        "duration_ms": elapsed_ms,
                        "prompt_tokens": usage_acc.prompt_tokens,
                        "completion_tokens": usage_acc.completion_tokens,
                        "cost_cny": round(usage_acc.cost_cny, 6),
                    },
                )

            update_job_fields(job_id, status=JobStatus.READY.value, current_step=None)
            log("[engine] Pipeline completed! Ready for PDF inspection and one-click publishing.")
            self.emit(job_id, "status", {"status": JobStatus.READY.value})

        except asyncio.CancelledError:
            cur = get_job_record(job_id)
            failing_step = cur.current_step if cur and cur.current_step else StepName.PROBE.value
            update_step_run(
                job_id,
                failing_step,
                status="failed",
                error_message="任务已被用户取消（已完成步骤缓存已保留，可随时断点续跑）",
            )
            update_job_fields(job_id, status=JobStatus.FAILED.value)
            log(f"[cancel] Step '{failing_step}' cancelled by user.")
            self.emit(job_id, "status", {"status": JobStatus.FAILED.value, "message": "任务已取消"})
            raise
        except Exception as exc:
            err_msg = str(exc)
            cur = get_job_record(job_id)
            failing_step = cur.current_step if cur and cur.current_step else StepName.PROBE.value
            update_step_run(job_id, failing_step, status="failed", error_message=err_msg)
            update_job_fields(job_id, status=JobStatus.FAILED.value)
            log(f"[error] Step '{failing_step}' failed: {err_msg}")
            self.emit(job_id, "error", {"step": failing_step, "message": err_msg})


engine = PipelineEngine()
