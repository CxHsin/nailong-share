from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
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
    site_name: str
    site_url: str
    publish_mode: str
    custom_notes_subdir: str
    custom_media_subdir: str
    cookies_from_browser: str | None
    bilibili_cookie: str | None


def detect_default_repo_dir() -> Path | None:
    if (PROJECT_ROOT.parent / "src" / "content" / "notes").is_dir():
        return PROJECT_ROOT.parent
    if (PROJECT_ROOT.parent / "website" / "src" / "content" / "notes").is_dir():
        return PROJECT_ROOT.parent / "website"
    return None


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
    else:
        share_dir = detect_default_repo_dir()

    site_name = (
        str(user.get("site_name") or "").strip()
        or os.getenv("NAILONG_SITE_NAME")
        or "Nailong Share"
    ).strip()
    # Allow explicit empty string in settings.json to hide external site link
    if "site_url" in user:
        site_url = str(user.get("site_url") or "").strip()
    else:
        site_url = (os.getenv("NAILONG_SITE_URL") or "https://nailong-share.vercel.app/").strip()

    raw_pub_mode = str(user.get("publish_mode") or "nailong_share").strip()
    publish_mode = raw_pub_mode if raw_pub_mode in ("nailong_share", "custom_markdown") else "nailong_share"
    custom_notes_subdir = (str(user.get("custom_notes_subdir") or "notes").strip().strip("/\\")) or "notes"
    custom_media_subdir = (str(user.get("custom_media_subdir") or "media").strip().strip("/\\")) or "media"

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
        site_name=site_name,
        site_url=site_url,
        publish_mode=publish_mode,
        custom_notes_subdir=custom_notes_subdir,
        custom_media_subdir=custom_media_subdir,
        cookies_from_browser=cookies_browser,
        bilibili_cookie=bili_cookie,
    )


def get_public_settings() -> dict[str, Any]:
    s = get_settings()
    default_repo = detect_default_repo_dir()
    return {
        "api_key_configured": bool(s.api_key),
        "api_key_masked": f"••••{s.api_key[-4:]}" if len(s.api_key) >= 4 else "",
        "base_url": s.base_url,
        "text_model": s.text_model,
        "vision_model": s.vision_model,
        "asr_model": s.asr_model,
        "nailong_share_dir": str(s.nailong_share_dir) if s.nailong_share_dir else "",
        "default_repo_dir": str(default_repo) if default_repo else "",
        "site_name": s.site_name,
        "site_url": s.site_url,
        "publish_mode": s.publish_mode,
        "custom_notes_subdir": s.custom_notes_subdir,
        "custom_media_subdir": s.custom_media_subdir,
        "cookies_from_browser": s.cookies_from_browser or "",
        "bilibili_cookie_configured": bool(s.bilibili_cookie),
    }


_TOOL_META: dict[str, dict[str, str]] = {
    "yt-dlp": {
        "purpose": "拉取 Bilibili / YouTube 元数据、字幕与音视频流",
        "download_url": "https://github.com/yt-dlp/yt-dlp/releases",
        "version_flag": "--version",
    },
    "ffmpeg": {
        "purpose": "音频 60 秒切片转写与高精度视频抽帧",
        "download_url": "https://ffmpeg.org/download.html",
        "version_flag": "-version",
    },
    "xelatex": {
        "purpose": "编译出版级中文精读 PDF（MiKTeX / TeX Live）",
        "download_url": "https://miktex.org/download",
        "version_flag": "--version",
    },
    "node": {
        "purpose": "解算 YouTube EJS 签名挑战并重建 Hybrid MCP 检索索引",
        "download_url": "https://nodejs.org/",
        "version_flag": "--version",
    },
}


def _get_install_spec(tool_name: str) -> tuple[list[str] | None, str]:
    """Return (whitelisted_cmd, human_install_hint) for current OS."""
    sys_name = platform.system().lower()
    if tool_name == "yt-dlp":
        return (
            [sys.executable, "-m", "pip", "install", "-U", "yt-dlp"],
            "python -m pip install -U yt-dlp",
        )
    if sys_name == "windows":
        has_winget = bool(shutil.which("winget"))
        winget_map = {
            "ffmpeg": ("Gyan.FFmpeg", "winget install -e --id Gyan.FFmpeg"),
            "xelatex": ("MiKTeX.MiKTeX", "winget install -e --id MiKTeX.MiKTeX"),
            "node": ("OpenJS.NodeJS.LTS", "winget install -e --id OpenJS.NodeJS.LTS"),
        }
        pkg_id, hint = winget_map[tool_name]
        cmd = (
            ["winget", "install", "-e", "--id", pkg_id, "--accept-package-agreements", "--accept-source-agreements"]
            if has_winget
            else None
        )
        return cmd, hint
    if sys_name == "darwin":
        has_brew = bool(shutil.which("brew"))
        brew_map = {
            "ffmpeg": (["brew", "install", "ffmpeg"], "brew install ffmpeg"),
            "xelatex": (["brew", "install", "--cask", "basictex"], "brew install --cask basictex"),
            "node": (["brew", "install", "node"], "brew install node"),
        }
        cmd_list, hint = brew_map[tool_name]
        return (cmd_list if has_brew else None), hint
    # Linux fallback hint
    linux_hints = {
        "ffmpeg": "sudo apt-get install -y ffmpeg",
        "xelatex": "sudo apt-get install -y texlive-xetex texlive-lang-chinese",
        "node": "https://nodejs.org/ (Node.js 20+ LTS)",
    }
    return None, linux_hints[tool_name]


def _read_tool_version(resolved_path: str, version_flag: str) -> str | None:
    try:
        res = subprocess.run(
            [resolved_path, version_flag],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        first = ((res.stdout or res.stderr).strip().splitlines() or [""])[0].strip()
        return first[:80] if first else None
    except Exception:
        return None


def probe_toolchain() -> dict[str, dict[str, object]]:
    settings = get_settings()
    tools: dict[str, dict[str, object]] = {}
    for name, meta in _TOOL_META.items():
        resolved = shutil.which(name)
        cmd, hint = _get_install_spec(name)
        version = _read_tool_version(resolved, meta["version_flag"]) if resolved else None
        tools[name] = {
            "available": bool(resolved),
            "path": resolved,
            "version": version,
            "purpose": meta["purpose"],
            "can_auto_install": cmd is not None,
            "install_hint": hint,
            "download_url": meta["download_url"],
        }
    tools["llm_api"] = {
        "available": bool(settings.api_key),
        "purpose": "精读文本整理、视觉选帧核验与云端语音转写",
        "base_url": settings.base_url,
        "text_model": settings.text_model,
        "vision_model": settings.vision_model,
        "asr_model": settings.asr_model,
    }
    target_dir = settings.nailong_share_dir
    is_astro = bool(target_dir and (target_dir / "src" / "content" / "notes").is_dir())
    dir_ok = bool(target_dir and (is_astro if settings.publish_mode == "nailong_share" else target_dir.is_dir()))
    tools["nailong_share"] = {
        "available": dir_ok,
        "purpose": "自定义站点发布目标目录与资源同步路径",
        "path": str(target_dir) if target_dir else None,
        "publish_mode": settings.publish_mode,
        "is_astro_repo": is_astro,
        "site_name": settings.site_name,
        "site_url": settings.site_url,
    }
    return tools


def install_toolchain_item(tool_name: str) -> dict[str, object]:
    if tool_name not in _TOOL_META:
        raise ValueError(f"Unsupported tool: {tool_name}")
    cmd, hint = _get_install_spec(tool_name)
    if not cmd:
        return {
            "ok": False,
            "tool": tool_name,
            "message": f"当前系统未检测到自动包管理器，请手动执行：{hint}",
            "log_tail": "",
            "toolchain": probe_toolchain(),
        }
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        tail = combined[-600:]
        ok = res.returncode == 0
        updated = probe_toolchain()
        now_avail = bool(updated.get(tool_name, {}).get("available"))
        if ok and now_avail:
            msg = f"{tool_name} 安装/更新成功，已就绪。"
        elif ok:
            msg = f"{tool_name} 安装命令已完成；如状态仍未更新，请重启 Studio 终端以刷新系统 PATH。"
        else:
            msg = f"{tool_name} 安装失败（退出码 {res.returncode}），可尝试手动执行：{hint}"
        return {
            "ok": ok,
            "tool": tool_name,
            "message": msg,
            "log_tail": tail,
            "toolchain": updated,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "tool": tool_name,
            "message": f"{tool_name} 安装超时（>5分钟），建议在终端手动执行：{hint}",
            "log_tail": "",
            "toolchain": probe_toolchain(),
        }
    except Exception as exc:
        return {
            "ok": False,
            "tool": tool_name,
            "message": f"{tool_name} 安装异常：{exc}",
            "log_tail": "",
            "toolchain": probe_toolchain(),
        }
