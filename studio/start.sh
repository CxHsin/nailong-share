#!/usr/bin/env bash
set -euo pipefail

# Nailong Publisher (Studio) 一键引导安装与启动脚本（macOS / Linux）
# 用法: ./studio/start.sh [--auto-install] [--port 8000] [--skip-build]

PORT=8000
AUTO_INSTALL=0
SKIP_BUILD=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --auto-install) AUTO_INSTALL=1; shift ;;
    --skip-build) SKIP_BUILD=1; shift ;;
    --port) PORT="$2"; shift 2 ;;
    *) shift ;;
  esac
done

STUDIO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$STUDIO_DIR/backend"
FRONTEND_DIR="$STUDIO_DIR/frontend"

echo ""
echo "=== Nailong Publisher Studio — 环境引导与启动 ==="

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "[!] 未检测到 python3，请先安装 Python 3.10+。"
  exit 1
fi
echo "[OK] Python: $(command -v "$PYTHON_BIN")"

echo "[..] 同步后端 Python 依赖与最新 yt-dlp..."
"$PYTHON_BIN" -m pip install -q -r "$BACKEND_DIR/requirements.txt"
echo "[OK] Python 依赖与 yt-dlp 已就绪"

install_tool_if_missing() {
  local bin="$1"
  local brew_pkg="$2"
  local apt_pkg="$3"
  local desc="$4"

  if command -v "$bin" >/dev/null 2>&1; then
    echo "[OK] $bin: $(command -v "$bin")"
    return
  fi

  echo "[!] 未检测到 $bin（$desc）"
  local do_install=$AUTO_INSTALL
  if [[ $do_install -eq 0 ]]; then
    read -r -p "是否立即自动安装 $bin ? [Y/n] " ans || ans="n"
    if [[ -z "$ans" || "$ans" =~ ^[Yy]$ ]]; then
      do_install=1
    fi
  fi

  if [[ $do_install -eq 1 ]]; then
    if command -v brew >/dev/null 2>&1; then
      # shellcheck disable=SC2086
      brew install $brew_pkg
    elif command -v apt-get >/dev/null 2>&1; then
      # shellcheck disable=SC2086
      sudo apt-get update && sudo apt-get install -y $apt_pkg
    else
      echo "    未检测到 brew / apt-get，请手动安装 $bin。"
    fi
  fi
}

install_tool_if_missing "ffmpeg" "ffmpeg" "ffmpeg" "音视频切片与抽帧"
install_tool_if_missing "node" "node" "nodejs npm" "YouTube 签名解算与前端构建"
install_tool_if_missing "xelatex" "--cask basictex" "texlive-xetex texlive-lang-chinese" "出版级中文 PDF 编译"

if [[ $SKIP_BUILD -eq 0 && ! -f "$FRONTEND_DIR/dist/index.html" ]]; then
  if command -v npm >/dev/null 2>&1; then
    echo "[..] 首次启动：正在构建前端界面..."
    (cd "$FRONTEND_DIR" && [[ -d node_modules ]] || npm install; npm run build)
    echo "[OK] 前端构建完成"
  else
    echo "[!] 未检测到 npm，跳过前端构建。"
  fi
fi

echo ""
echo "[OK] 正在启动 Nailong Publisher Studio -> http://127.0.0.1:${PORT}"
echo "     首次使用请点击右上角「设置与环境」填入你的 API Key 与自定义站点信息。"
echo ""

cd "$BACKEND_DIR"
exec "$PYTHON_BIN" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
