from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DB_PATH, JOBS_DIR, WORKSPACE_DIR
from .models import JobDetail, JobStatus, STEP_ORDER, StepRunRecord, VerifyReport


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                platform TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                current_step TEXT,
                pause_for_review INTEGER NOT NULL DEFAULT 1,
                max_figures INTEGER NOT NULL DEFAULT 8,
                config_json TEXT NOT NULL DEFAULT '{}',
                published_slug TEXT,
                verify_report_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS step_runs (
                job_id TEXT NOT NULL,
                step_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                duration_ms INTEGER NOT NULL DEFAULT 0,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                cost_cny REAL NOT NULL DEFAULT 0.0,
                artifact_path TEXT,
                error_message TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (job_id, step_name),
                FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
            );
            """
        )


def create_job_record(
    job_id: str,
    url: str,
    platform: str,
    pause_for_review: bool,
    max_figures: int,
    config: dict[str, Any],
    db_path: Path = DB_PATH,
) -> JobDetail:
    now = utc_now()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO jobs (id, url, platform, title, status, current_step, pause_for_review, max_figures, config_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                url,
                platform,
                url,
                JobStatus.PENDING.value,
                None,
                1 if pause_for_review else 0,
                max_figures,
                json.dumps(config, ensure_ascii=False),
                now,
                now,
            ),
        )
        for step in STEP_ORDER:
            conn.execute(
                """
                INSERT INTO step_runs (job_id, step_name, status, updated_at)
                VALUES (?, ?, 'pending', ?)
                """,
                (job_id, step.value, now),
            )
    return get_job_record(job_id, db_path=db_path)  # type: ignore[return-value]


def update_job_fields(job_id: str, db_path: Path = DB_PATH, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = utc_now()
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [job_id]
    with _connect(db_path) as conn:
        conn.execute(f"UPDATE jobs SET {cols} WHERE id = ?", vals)


def update_step_run(
    job_id: str,
    step_name: str,
    *,
    status: str,
    duration_ms: int | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    cost_cny: float | None = None,
    artifact_path: str | None = None,
    error_message: str | None = None,
    db_path: Path = DB_PATH,
) -> None:
    now = utc_now()
    with _connect(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM step_runs WHERE job_id = ? AND step_name = ?",
            (job_id, step_name),
        ).fetchone()
        if not existing:
            conn.execute(
                """
                INSERT INTO step_runs (job_id, step_name, status, duration_ms, prompt_tokens, completion_tokens, cost_cny, artifact_path, error_message, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    step_name,
                    status,
                    duration_ms or 0,
                    prompt_tokens or 0,
                    completion_tokens or 0,
                    cost_cny or 0.0,
                    artifact_path,
                    error_message,
                    now,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE step_runs
                SET status = ?,
                    duration_ms = COALESCE(?, duration_ms),
                    prompt_tokens = COALESCE(?, prompt_tokens),
                    completion_tokens = COALESCE(?, completion_tokens),
                    cost_cny = COALESCE(?, cost_cny),
                    artifact_path = COALESCE(?, artifact_path),
                    error_message = ?,
                    updated_at = ?
                WHERE job_id = ? AND step_name = ?
                """,
                (
                    status,
                    duration_ms,
                    prompt_tokens,
                    completion_tokens,
                    cost_cny,
                    artifact_path,
                    error_message,
                    now,
                    job_id,
                    step_name,
                ),
            )


def get_job_config(job_id: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT config_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return {}
        return json.loads(row["config_json"] or "{}")


def _row_to_job(row: sqlite3.Row, step_rows: list[sqlite3.Row]) -> JobDetail:
    step_map = {r["step_name"]: r for r in step_rows}
    steps: list[StepRunRecord] = []
    total_prompt = 0
    total_comp = 0
    total_cost = 0.0

    for step in STEP_ORDER:
        r = step_map.get(step.value)
        if r:
            total_prompt += int(r["prompt_tokens"])
            total_comp += int(r["completion_tokens"])
            total_cost += float(r["cost_cny"])
            steps.append(
                StepRunRecord(
                    step_name=r["step_name"],
                    status=r["status"],
                    duration_ms=int(r["duration_ms"]),
                    prompt_tokens=int(r["prompt_tokens"]),
                    completion_tokens=int(r["completion_tokens"]),
                    cost_cny=round(float(r["cost_cny"]), 6),
                    artifact_path=r["artifact_path"],
                    error_message=r["error_message"],
                    updated_at=r["updated_at"],
                )
            )
        else:
            steps.append(StepRunRecord(step_name=step.value))

    verify_report = None
    if row["verify_report_json"]:
        try:
            verify_report = VerifyReport.model_validate_json(row["verify_report_json"])
        except Exception:
            verify_report = None

    job_dir = JOBS_DIR / row["id"]
    pdf_file = job_dir / "06_output" / "note.pdf"
    md_file = job_dir / "06_output" / "note.md"
    cover_file = job_dir / "cover.jpg"
    cfg = json.loads(row["config_json"] or "{}")
    mode = str(cfg.get("mode") or "illustrated_transcript")

    description = ""
    channel = ""
    publish_date = ""
    duration_label = ""
    tags: list[str] = []

    probe_file = job_dir / "01_probe.json"
    if probe_file.is_file():
        try:
            p_data = json.loads(probe_file.read_text(encoding="utf-8"))
            channel = str(p_data.get("channel") or "")
            publish_date = str(p_data.get("publish_date") or "")
            duration_label = str(p_data.get("duration_label") or "")
        except Exception:
            pass

    draft_file = job_dir / "03_draft.json"
    if draft_file.is_file():
        try:
            d_data = json.loads(draft_file.read_text(encoding="utf-8"))
            description = str(d_data.get("description") or "")
            raw_tags = d_data.get("suggested_tags") or []
            tags = [str(t) for t in raw_tags if t][:4]
        except Exception:
            pass

    return JobDetail(
        id=row["id"],
        url=row["url"],
        platform=row["platform"],
        mode=mode,
        title=row["title"] or row["url"],
        description=description,
        channel=channel,
        publish_date=publish_date,
        duration_label=duration_label,
        tags=tags,
        cover_url=f"/api/jobs/{row['id']}/files/cover.jpg" if cover_file.is_file() else None,
        status=JobStatus(row["status"]),
        current_step=row["current_step"],
        pause_for_review=bool(row["pause_for_review"]),
        max_figures=int(row["max_figures"]),
        total_prompt_tokens=total_prompt,
        total_completion_tokens=total_comp,
        total_cost_cny=round(total_cost, 6),
        pdf_url=f"/api/jobs/{row['id']}/files/06_output/note.pdf" if pdf_file.is_file() else None,
        markdown_url=f"/api/jobs/{row['id']}/files/06_output/note.md" if md_file.is_file() else None,
        published_slug=row["published_slug"],
        verify_report=verify_report,
        steps=steps,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def get_job_record(job_id: str, db_path: Path = DB_PATH) -> JobDetail | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return None
        step_rows = conn.execute(
            "SELECT * FROM step_runs WHERE job_id = ?", (job_id,)
        ).fetchall()
    return _row_to_job(row, step_rows)


def list_job_records(limit: int = 30, db_path: Path = DB_PATH) -> list[JobDetail]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        results: list[JobDetail] = []
        for row in rows:
            step_rows = conn.execute(
                "SELECT * FROM step_runs WHERE job_id = ?", (row["id"],)
            ).fetchall()
            results.append(_row_to_job(row, step_rows))
        return results


def find_existing_job(
    canonical_url: str,
    mode: str,
    db_path: Path = DB_PATH,
) -> JobDetail | None:
    """Idempotency lookup: match most recent job by normalized URL + output mode."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE url = ? ORDER BY created_at DESC",
            (canonical_url,),
        ).fetchall()
        for row in rows:
            cfg = json.loads(row["config_json"] or "{}")
            row_mode = str(cfg.get("mode") or "illustrated_transcript")
            if row_mode == mode:
                step_rows = conn.execute(
                    "SELECT * FROM step_runs WHERE job_id = ?", (row["id"],)
                ).fetchall()
                return _row_to_job(row, step_rows)
    return None


def reconcile_interrupted_jobs(db_path: Path = DB_PATH) -> int:
    """Startup crash recovery: convert stale running/pending jobs left by process exit into resumable failed state."""
    now = utc_now()
    recovery_msg = "服务重启或异常中断（已完成步骤缓存已保留，点击「断点续跑」即可从当前步继续）"
    with _connect(db_path) as conn:
        stale_rows = conn.execute(
            "SELECT id, current_step FROM jobs WHERE status IN (?, ?)",
            (JobStatus.RUNNING.value, JobStatus.PENDING.value),
        ).fetchall()
        for row in stale_rows:
            job_id = row["id"]
            cur_step = row["current_step"] or STEP_ORDER[0].value
            conn.execute(
                "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
                (JobStatus.FAILED.value, now, job_id),
            )
            conn.execute(
                """
                UPDATE step_runs
                SET status = 'failed', error_message = ?, updated_at = ?
                WHERE job_id = ? AND (status = 'running' OR step_name = ?)
                  AND status != 'done'
                """,
                (recovery_msg, now, job_id, cur_step),
            )
        return len(stale_rows)


def delete_job_record(job_id: str, db_path: Path = DB_PATH) -> bool:
    with _connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("DELETE FROM step_runs WHERE job_id = ?", (job_id,))
        cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        return cur.rowcount > 0
