from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from pathlib import Path
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
import httpx
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .adapters import list_supported_platforms, resolve_adapter
from .config import (
    JOBS_DIR,
    PROJECT_ROOT,
    get_public_settings,
    get_settings,
    install_toolchain_item,
    probe_toolchain,
    save_user_settings_file,
)
from .db import (
    create_job_record,
    delete_job_record,
    find_existing_job,
    get_job_record,
    init_db,
    list_job_records,
    reconcile_interrupted_jobs,
    update_job_fields,
)
from .models import (
    ConfirmReviewRequest,
    CreateJobRequest,
    DraftArtifact,
    FrameSlot,
    InstallToolRequest,
    JobDetail,
    JobStatus,
    MediaMetadata,
    PublishRequest,
    StepName,
    UpdateSettingsRequest,
)
from .llm import OpenAICompatClient
from .llm.prompts import SLUG_SUGGEST_PROMPT
from .pipeline import engine, publish_job_to_nailong_share
from .pipeline.s3_edit import normalize_slug

init_db()
reconcile_interrupted_jobs()

app = FastAPI(
    title="Nailong Publisher API",
    version="0.1.0",
    description="High-fidelity video-to-illustrated-transcript publisher with VLM verification, Human-in-the-loop frame review, and Nailong Share integration.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "supported_platforms": list_supported_platforms(),
        "toolchain": probe_toolchain(),
    }


@app.post("/api/toolchain/install")
async def install_tool(req: InstallToolRequest) -> dict[str, object]:
    """Run a whitelisted local package-manager command to install or update a required tool."""
    return await asyncio.to_thread(install_toolchain_item, req.tool)


@app.get("/api/settings")
def read_settings() -> dict[str, object]:
    return get_public_settings()


@app.put("/api/settings")
def update_settings(req: UpdateSettingsRequest) -> dict[str, object]:
    save_user_settings_file(req.model_dump(exclude_none=True))
    return get_public_settings()


@app.post("/api/settings/test")
async def test_settings_connection(req: UpdateSettingsRequest) -> dict[str, object]:
    """Live connectivity check so users verify their API Key & Base URL before running jobs."""
    current = get_settings()
    raw_key = (req.api_key or "").strip()
    api_key = current.api_key if (not raw_key or raw_key.startswith("••••")) else raw_key
    base_url = (req.base_url or current.base_url).strip().rstrip("/")
    text_model = (req.text_model or current.text_model).strip()
    vision_model = (req.vision_model or current.vision_model).strip()
    asr_model = (req.asr_model or current.asr_model).strip()

    if not api_key:
        return {"ok": False, "message": "请先填入 API Key。"}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{base_url}/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
        if resp.status_code == 401 or resp.status_code == 403:
            return {"ok": False, "message": f"鉴权失败（HTTP {resp.status_code}），请检查 API Key 是否有效。"}
        if resp.status_code >= 400:
            return {"ok": False, "message": f"接口返回异常（HTTP {resp.status_code}）：{resp.text[:160]}"}
        data = resp.json().get("data") or []
        available_ids = {str(m.get("id") or "") for m in data if isinstance(m, dict)}
        checked = {
            "text_model": text_model in available_ids if available_ids else True,
            "vision_model": vision_model in available_ids if available_ids else True,
            "asr_model": asr_model in available_ids if available_ids else True,
        }
        missing = [k for k, ok in checked.items() if not ok]
        if missing:
            return {
                "ok": True,
                "message": f"Key 鉴权通过（共检测到 {len(available_ids)} 个模型），但未在列表匹配到：{', '.join(missing)}，请核对模型名。",
                "checked": checked,
            }
        return {
            "ok": True,
            "message": f"连接成功！已验证 {text_model} · {vision_model} · {asr_model} 全部可用。",
            "checked": checked,
        }
    except Exception as exc:
        return {"ok": False, "message": f"网络请求失败：{exc}"}


@app.get("/api/jobs", response_model=list[JobDetail])
def list_jobs(limit: int = 30) -> list[JobDetail]:
    return list_job_records(limit=min(max(limit, 1), 100))


@app.post("/api/jobs", response_model=JobDetail)
async def create_job(req: CreateJobRequest) -> JobDetail:
    try:
        adapter = resolve_adapter(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    canonical_url = adapter.normalize_url(req.url)

    # Idempotency guard: prevent duplicate jobs for the same (canonical_url, mode)
    if not req.force_new:
        existing = find_existing_job(canonical_url, req.mode)
        if existing:
            if existing.status in (
                JobStatus.RUNNING,
                JobStatus.PENDING,
                JobStatus.WAITING_REVIEW,
                JobStatus.READY,
                JobStatus.PUBLISHED,
            ):
                return existing
            if existing.status == JobStatus.FAILED:
                if not engine.is_running(existing.id):
                    engine.resume_job(existing.id)
                return get_job_record(existing.id) or existing

    job_id = uuid.uuid4().hex[:10]
    job = create_job_record(
        job_id=job_id,
        url=canonical_url,
        platform=adapter.platform,
        pause_for_review=req.pause_for_review,
        max_figures=req.max_figures,
        config={
            "mode": req.mode,
            "text_model": req.text_model,
            "vision_model": req.vision_model,
        },
    )
    engine.start_job(job_id)
    return job


@app.get("/api/jobs/{job_id}", response_model=JobDetail)
def get_job(job_id: str) -> JobDetail:
    job = get_job_record(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return job


@app.get("/api/jobs/{job_id}/events")
async def stream_job_events(job_id: str) -> StreamingResponse:
    if not get_job_record(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")

    queue = engine.subscribe(job_id)

    async def event_gen() -> AsyncGenerator[str, None]:
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            engine.unsubscribe(job_id, queue)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/jobs/{job_id}/draft")
def get_job_draft(job_id: str) -> dict[str, object]:
    job_dir = JOBS_DIR / job_id
    draft_file = job_dir / "03_draft.json"
    if not draft_file.is_file():
        raise HTTPException(status_code=404, detail="Draft not generated yet")
    draft = DraftArtifact.model_validate_json(draft_file.read_text(encoding="utf-8"))
    return draft.model_dump()


@app.get("/api/jobs/{job_id}/article")
def get_job_article(job_id: str) -> dict[str, object]:
    """Return full WYSIWYG Nailong Share-style article reading payload with inline frame slots."""
    if not get_job_record(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    job_dir = JOBS_DIR / job_id
    draft_file = job_dir / "03_draft.json"
    probe_file = job_dir / "01_probe.json"
    if not draft_file.is_file() or not probe_file.is_file():
        raise HTTPException(status_code=404, detail="Article not ready yet")

    meta = MediaMetadata.model_validate_json(probe_file.read_text(encoding="utf-8"))
    draft = DraftArtifact.model_validate_json(draft_file.read_text(encoding="utf-8"))
    review_file = job_dir / "05_review.json"
    frames_file = review_file if review_file.is_file() else (job_dir / "04_frames.json")

    slots_by_sec: dict[str, list[dict[str, object]]] = {}
    if frames_file.is_file():
        raw_slots = json.loads(frames_file.read_text(encoding="utf-8"))
        for raw_s in raw_slots:
            slot = FrameSlot.model_validate(raw_s)
            d = slot.model_dump()
            for cand in d["candidates"]:
                cand["image_url"] = f"/api/jobs/{job_id}/files/frames/{slot.slot_id}/{cand['filename']}"
            slots_by_sec.setdefault(slot.section_id, []).append(d)

    cover_url = None
    if meta.cover_path and (job_dir / meta.cover_path).is_file():
        cover_url = f"/api/jobs/{job_id}/files/{meta.cover_path}"

    return {
        "meta": meta.model_dump(),
        "cover_url": cover_url,
        "title": draft.title,
        "description": draft.description,
        "suggested_slug": draft.suggested_slug,
        "suggested_tags": draft.suggested_tags,
        "sections": [
            {
                **sec.model_dump(),
                "slots": slots_by_sec.get(sec.section_id, []),
            }
            for sec in draft.sections
        ],
    }


@app.post("/api/jobs/{job_id}/suggest-slug")
async def suggest_job_slug(job_id: str, force: bool = False) -> dict[str, object]:
    """Generate and persist a concise English kebab-case slug via LLM for any job."""
    job = get_job_record(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    job_dir = JOBS_DIR / job_id
    draft_file = job_dir / "03_draft.json"
    if not draft_file.is_file():
        raise HTTPException(status_code=404, detail="Draft not generated yet")

    draft = DraftArtifact.model_validate_json(draft_file.read_text(encoding="utf-8"))
    if draft.suggested_slug and not force:
        return {"slug": draft.suggested_slug, "cached": True}

    settings = get_settings()
    slug = ""
    if settings.api_key:
        try:
            client = OpenAICompatClient(settings, timeout_sec=30.0)
            prompt = (
                f"文章标题：{draft.title}\n"
                f"文章简介：{draft.description}\n"
                f"主题标签：{', '.join(draft.suggested_tags)}\n"
            )
            out, _ = await client.chat_json(
                system_prompt=SLUG_SUGGEST_PROMPT,
                user_content=prompt,
                temperature=0.2,
                max_tokens=128,
            )
            slug = normalize_slug(str(out.get("slug") or ""))
        except Exception:
            slug = ""

    if not slug:
        slug = normalize_slug(draft.title) or normalize_slug(job_id) or "note"

    draft.suggested_slug = slug
    draft_file.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
    return {"slug": slug, "cached": False}


@app.get("/api/jobs/{job_id}/frames")
def get_job_frames(job_id: str) -> dict[str, object]:
    if not get_job_record(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    job_dir = JOBS_DIR / job_id
    review_file = job_dir / "05_review.json"
    frames_file = review_file if review_file.is_file() else (job_dir / "04_frames.json")
    if not frames_file.is_file():
        return {"slots": []}

    raw_slots = json.loads(frames_file.read_text(encoding="utf-8"))
    slots = [FrameSlot.model_validate(s) for s in raw_slots]
    enriched = []
    for slot in slots:
        d = slot.model_dump()
        for cand in d["candidates"]:
            cand["image_url"] = f"/api/jobs/{job_id}/files/frames/{slot.slot_id}/{cand['filename']}"
        enriched.append(d)
    return {"slots": enriched}


@app.post("/api/jobs/{job_id}/frames/confirm")
async def confirm_frames(job_id: str, req: ConfirmReviewRequest) -> dict[str, object]:
    if not get_job_record(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    try:
        slots = engine.apply_human_review(job_id, req.selections)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "resumed", "confirmed_slots": len(slots)}


@app.post("/api/jobs/{job_id}/steps/{step_name}/retry")
async def retry_step(job_id: str, step_name: str) -> dict[str, object]:
    if not get_job_record(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    try:
        step = StepName(step_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid step: {step_name}") from exc
    try:
        engine.start_job(job_id, from_step=step)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "retrying", "from_step": step.value}


@app.post("/api/jobs/{job_id}/resume")
async def resume_job(job_id: str) -> dict[str, object]:
    if not get_job_record(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    try:
        engine.resume_job(job_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "resumed", "job_id": job_id}


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict[str, object]:
    if not get_job_record(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    cancelled_live = engine.cancel_job(job_id)
    return {"status": "cancelled", "cancelled_live_task": cancelled_live}


@app.delete("/api/jobs/{job_id}")
async def delete_job(job_id: str) -> dict[str, object]:
    if not get_job_record(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    engine.cancel_job(job_id)
    deleted = delete_job_record(job_id)
    job_dir = JOBS_DIR / job_id
    if job_dir.is_dir():
        shutil.rmtree(job_dir, ignore_errors=True)
    return {"status": "deleted", "deleted": deleted, "job_id": job_id}


@app.post("/api/jobs/{job_id}/publish")
async def publish_job(job_id: str, req: PublishRequest) -> dict[str, object]:
    job = get_job_record(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    job_dir = JOBS_DIR / job_id
    if not (job_dir / "06_output" / "note.md").is_file():
        raise HTTPException(status_code=400, detail="请先完成编译与质检步骤再发布。")

    settings = get_settings()
    try:
        result = await asyncio.to_thread(
            publish_job_to_nailong_share,
            job_dir=job_dir,
            settings=settings,
            slug=req.slug,
            description=req.description,
            tags=req.tags,
            date_str=req.date,
            rebuild_mcp_index=req.rebuild_mcp_index,
            auto_git_push=req.auto_git_push,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    update_job_fields(job_id, status=JobStatus.PUBLISHED.value, published_slug=req.slug)
    engine.emit(job_id, "status", {"status": JobStatus.PUBLISHED.value, "slug": req.slug})
    return result


@app.get("/api/jobs/{job_id}/files/{file_path:path}")
def serve_job_file(job_id: str, file_path: str) -> FileResponse:
    job_dir = (JOBS_DIR / job_id).resolve()
    target = (job_dir / file_path).resolve()
    try:
        target.relative_to(job_dir)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Forbidden path") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path=str(target))


# Mount self-hosted Nailong Share fonts (Charter + Source Han Serif SC) for 1:1 typography
_SHARE_FONTS_DIR = PROJECT_ROOT.parent / "public" / "fonts"
if _SHARE_FONTS_DIR.is_dir():
    app.mount("/fonts", StaticFiles(directory=str(_SHARE_FONTS_DIR)), name="fonts")

# Mount built frontend if available (single-command production mode)
_FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
if _FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIST), html=True), name="frontend")
