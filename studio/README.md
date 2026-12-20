# Nailong Publisher

**高保真图文精读核验与出版工作台** — 与 [Nailong Share](https://github.com/CxHsin/nailong-share) 配套的开源本地/自托管生产引擎。

与常见的“2 分钟视频速览总结工具”不同，Nailong Publisher 聚焦在**保留原讲者顺序与推导细节的精读出版链路**：

1. **多平台 `SourceAdapter` 扩展层**：内置 `BilibiliAdapter` 与 `YouTubeAdapter`，后续扩展 X / 快手 / 播客只需新增单个适配器文件，下游流水线零改动。
2. **6 步确定性异步状态机 + SQLite 断点续传**：`探测元数据 → 字幕/ASR → 分段精读 → 密集抽帧与 VLM 视觉核验 → 人工审帧微调 → LaTeX/PDF 编译质检`，每一步独立落盘，任意步骤失败可单步重试，不重复消耗 Token。
3. **Human-in-the-loop 极简人工审帧台**：VLM 自动打分并过滤模糊/转场/遮挡帧后，暂停交由人工 30 秒核对、一键换帧或改图注。
4. **全链路 Verify 质检与成本账单**：实时统计每步耗时、Token 与估算费用（¥），自动校验时间轴覆盖率、配图完整性、PDF 空白页与 VLM 过滤/人工替换率。
5. **一键发布到任意个人 Nailong Share 站点（一人一站）**：直接生成静态站 Markdown、高清配图与 PDF，并自动触发 `build-mcp-index.mjs` 重建混合检索 Remote MCP 索引。

## 快速启动

### 1. 配置环境变量
复制 `.env.example` 为 `.env.local` 并填入 OpenAI 兼容 API Key（默认支持阿里云百炼千问 `qwen-plus` + `qwen-vl-plus`；若与 `nailong-share` 同目录部署，也会自动回退读取 `../website/.env`）：

```powershell
Copy-Item .env.example .env.local
```

### 2. 构建前端并启动单端口服务（推荐）

```powershell
cd frontend
npm install
npm run build
cd ..\backend
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开浏览器访问 `http://127.0.0.1:8000` 即可使用。开发调试前端时可同时在 `frontend/` 运行 `npm run dev`（端口 `5173`，自动代理 `/api` 到 `8000`）。

### 3. 运行单元测试

```powershell
cd backend
pytest -v
```
