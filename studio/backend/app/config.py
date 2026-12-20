from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_DIR = PROJECT_ROOT / "workspace"
JOBS_DIR = WORKSPACE_DIR / "jobs"
DB_PATH = WORKSPACE_DIR / "publisher.db"
USER_SETTINGS_PATH = WORKSPACE_DIR / "settings.json"
COOKIE_TXT_PATH = WORKSPACE_DIR / "bilibili_cookies.txt"
TEMPLATE_PATH = BACKEND_ROOT / "templates" / "notes-template.tex"


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ and val:
            os.environ[key] = val


def load_env() -> None:
    for candidate in (
        PROJECT_ROOT / ".env.local",
        PROJECT_ROOT / ".env",
        PROJECT_ROOT.parent / ".env.local",
        PROJECT_ROOT.parent / ".env",
        PROJECT_ROOT.parent / "website" / ".env.local",
        PROJECT_ROOT.parent / "website" / ".env",
    ):
        _load_env_file(candidate)


def load_user_settings_file() -> dict[str, Any]:
    if not USER_SETTINGS_PATH.is_file():
        return {}
    try:
        data = json.loads(USER_SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_user_settings_file(patch: dict[str, Any]) -> dict[str, Any]:
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    current = load_user_settings_file()
    for k, v in patch.items():
        if v is None:
            continue
        if isinstance(v, str):
            v = v.strip()
        # Preserve existing secret if UI sends empty string or masked placeholder
        if k in ("api_key", "bilibili_cookie") and (not v or v.startswith("••••")):
            continue
        current[k] = v
    USER_SETTINGS_PATH.write_text(
        json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return current


@dataclass(frozen=True)
class Settings:
    api_key: str
    base_url: str
    text_model: str
    vision_model: str
    asr_model: str
    nailong_share_dir: Path | None
    cookies_from_browser: str | None
    bilibili_cookie: str | None


def get_settings() -> Settings:
    load_env()
    user = load_user_settings_file()

    api_key = (
        str(user.get("api_key") or "").strip()
        or os.getenv("LLM_API_KEY")
        or os.getenv("DASHSCOPE_API_KEY")
        or os.getenv("EMBEDDING_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    ).strip()
    base_url = (
        str(user.get("base_url") or "").strip()
        or os.getenv("LLM_BASE_URL")
        or os.getenv("EMBEDDING_BASE_URL")
        or "https://dashscope.aliyuncs.com/compatible-mode/v1"
    ).strip().rstrip("/")
    text_model = (
        str(user.get("text_model") or "").strip()
        or os.getenv("LLM_TEXT_MODEL")
        or "qwen-plus"
    ).strip()
    vision_model = (
        str(user.get("vision_model") or "").strip()
        or os.getenv("LLM_VISION_MODEL")
        or "qwen3-vl-plus"
    ).strip()
    if vision_model == "qwen-vl-plus":
        vision_model = "qwen3-vl-plus"
    asr_model = (
        str(user.get("asr_model") or "").strip()
        or os.getenv("LLM_ASR_MODEL")
        or "qwen3-asr-flash"
    ).strip()

    share_raw = (
        str(user.get("nailong_share_dir") or "").strip()
        or os.getenv("NAILONG_SHARE_DIR")
        or ""
    ).strip()
    if share_raw:
        share_dir: Path | None = Path(share_raw)
    elif (PROJECT_ROOT.parent / "src" / "content" / "notes").is_dir():
        # Monorepo mode: studio/ lives directly inside the Nailong Share repo root
        share_dir = PROJECT_ROOT.parent
    elif (PROJECT_ROOT.parent / "website" / "src" / "content" / "notes").is_dir():
        share_dir = PROJECT_ROOT.parent / "website"
    else:
        share_dir = None

    cookies_browser = (
        str(user.get("cookies_from_browser") or "").strip()
        or os.getenv("YTDLP_COOKIES_FROM_BROWSER")
        or ""
    ).strip() or None

    bili_cookie = (
        str(user.get("bilibili_cookie") or "").strip()
        or os.getenv("BILIBILI_COOKIE")
        or ""
    ).strip() or None

    return Settings(
        api_key=api_key,
        base_url=base_url,
        text_model=text_model,
        vision_model=vision_model,
        asr_model=asr_model,
        nailong_share_dir=share_dir,
        cookies_from_browser=cookies_browser,
        bilibili_cookie=bili_cookie,
    )


def get_public_settings() -> dict[str, Any]:
    s = get_settings()
    return {
        "api_key_configured": bool(s.api_key),
        "api_key_masked": f"••••{s.api_key[-4:]}" if len(s.api_key) >= 4 else "",
        "base_url": s.base_url,
        "text_model": s.text_model,
        "vision_model": s.vision_model,
        "asr_model": s.asr_model,
        "nailong_share_dir": str(s.nailong_share_dir) if s.nailong_share_dir else "",
        "cookies_from_browser": s.cookies_from_browser or "",
        "bilibili_cookie_configured": bool(s.bilibili_cookie),
    }


def probe_toolchain() -> dict[str, dict[str, object]]:
    settings = get_settings()
    tools = {}
    for name in ("yt-dlp", "ffmpeg", "xelatex", "node"):
        resolved = shutil.which(name)
        tools[name] = {"available": bool(resolved), "path": resolved}
    tools["llm_api"] = {
        "available": bool(settings.api_key),
        "base_url": settings.base_url,
        "text_model": settings.text_model,
        "vision_model": settings.vision_model,
        "asr_model": settings.asr_model,
    }
    tools["nailong_share"] = {
        "available": bool(settings.nailong_share_dir and settings.nailong_share_dir.is_dir()),
        "path": str(settings.nailong_share_dir) if settings.nailong_share_dir else None,
    }
    return tools
