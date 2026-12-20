# Nailong Publisher

**高保真图文精读核验与出版工作台** — 与 [Nailong Share](https://github.com/CxHsin/nailong-share) 配套的开源本地/自托管生产引擎。

与常见的“2 分钟视频速览总结工具”不同，Nailong Publisher 聚焦在**保留原讲者顺序与推导细节的精读出版链路**：

1. **多平台 `SourceAdapter` 扩展层**：内置 `BilibiliAdapter` 与 `YouTubeAdapter`，后续扩展 X / 快手 / 播客只需新增单个适配器文件，下游流水线零改动。
2. **6 步确定性异步状态机 + SQLite 断点续传**：`探测元数据 → 字幕/ASR → 分段精读 → 密集抽帧与 VLM 视觉核验 → 人工审帧微调 → LaTeX/PDF 编译质检`，每一步独立落盘，任意步骤失败可单步重试，不重复消耗 Token。
3. **Human-in-the-loop 极简人工审帧台**：VLM 自动打分并过滤模糊/转场/遮挡帧后，暂停交由人工 30 秒核对、一键换帧或改图注。
4. **全链路 Verify 质检与成本账单**：实时统计每步耗时、Token 与估算费用（¥），自动校验时间轴覆盖率、配图完整性、PDF 空白页与 VLM 过滤/人工替换率。
5. **一键发布到任意个人 Nailong Share 站点（一人一站）**：直接生成静态站 Markdown、高清配图与 PDF，并自动触发 `build-mcp-index.mjs` 重建混合检索 Remote MCP 索引。

## 快速启动（Fork 仓库开箱即用）

### 方式一：一键环境引导与启动（推荐）

首次 Fork / 克隆仓库后，在仓库根目录直接运行启动脚本即可自动安装 Python 依赖与最新 `yt-dlp`，自动检测并可选通过 `winget` / `brew` / `apt` 安装 `ffmpeg`、`Node.js`、`XeLaTeX`，并自动构建前端启动本地工作台：

```powershell
# Windows PowerShell
.\studio\start.ps1

# 如希望缺失工具全程免确认自动安装
.\studio\start.ps1 -AutoInstall
```

```bash
# macOS / Linux
chmod +x ./studio/start.sh
./studio/start.sh
```

启动后浏览器打开 `http://127.0.0.1:8000`，点击右上角「**设置与环境**」即可图形化配置：
- **模型服务（BYOK）**：支持阿里云百炼、OpenAI 官方，以及 OpenRouter / 硅基流动 / DeepSeek / 本地 Ollama 等任意自定义 OpenAI 兼容端点；
- **站点发布目标**：可自定义线上站点名称与 URL、指向自己的 Fork 仓库目录，或切换为「自定义 Markdown 目录」导出至 Obsidian / Hexo / 任意博客；
- **环境诊断**：查看本机工具版本，缺失工具支持一键安装或更新 `yt-dlp`。

### 方式二：手动构建与开发调试

```powershell
cd studio/frontend && npm install && npm run build
cd ../backend && python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

开发调试前端时可同时在 `studio/frontend/` 运行 `npm run dev`（端口 `5173`，自动代理 `/api` 到 `8000`）。

### 运行单元测试

```powershell
cd studio/backend
python -m pytest -v
```
