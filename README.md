# Nailong Share

**留下值得重读的内容。**

Nailong Share 是一套**一体化开源精读知识基础设施（All-in-One Monorepo）**——既包含线上可直接访问的高保真阅读站（[nailong-share.vercel.app](https://nailong-share.vercel.app)）与**零数据库混合检索 Remote MCP**，也在同一仓库内内置了本地出版工作台 **`studio/`**（支持 Bilibili / YouTube 链接一键生成图文精读稿或结构化课程 PDF，并自动发布回本站）。

你可以按两种方式使用本仓库：

- **直接作为读者 / Agent 用户**：打开在线阅读站免费读全文、下 PDF，或将 Remote MCP（`https://nailong-share.vercel.app/api/mcp`）接入 Codex / Antigravity / Cursor / Claude 直接语义检索全部精读知识。
- **Fork 搭建你自己的精读站（一人一站一条龙）**：点击一键部署到 Vercel 获得你的个人静态站与专属 Remote MCP；在本地运行本仓库自带的 `studio/`，贴入视频链接即可自动完成转写、视觉审帧、PDF 编译并一键发布到你自己的仓库。

相比常见的“2 分钟视频速览总结工具”，Nailong Share 聚焦在**高保真精读出版**与**人机双端知识基础设施**：

- **双风格出版引擎（`studio/`）**：支持「图文精读（保留原讲解顺序与推导）」与「结构化总结笔记（课程讲义）」两种成稿风格，支持多平台可插拔 `SourceAdapter`、零登录云端 ASR 兜底、VLM 视觉核验选帧（扩窗自愈 + 感知哈希去重）、文章沉浸式审校与自动化 Verify 质检。
- **书本级排版与双端消费**：XeLaTeX 精排 PDF + Astro 静态阅读页（时间戳直达原视频、悬浮目录、深浅配色、代码与公式排版）。
- **零数据库混合检索 Remote MCP**：构建期 Int8 标量量化向量缓存 + 中文/英文 BM25 + RRF 融合排序，无需购买任何外部向量数据库即可免费运行在 Vercel 上。

阅读无需登录。欢迎把你认为值得重读的内容[推荐给我们](https://github.com/CxHsin/nailong-share/issues/new)，也欢迎 Fork 搭建自己的知识站。

## Agent / MCP 接入与混合检索

在支持 Streamable HTTP Remote MCP 的客户端（Codex、Antigravity、Cursor、Claude 等）中添加：

```json
{
  "mcpServers": {
    "nailong-share": {
      "url": "https://nailong-share.vercel.app/api/mcp"
    }
  }
}
```

可用工具：`list_notes`、`list_tags`、`search_notes`、`get_note_outline`、`get_note_content`。访问 `GET /api/mcp` 可查看站点索引规模与混合检索健康状态（`search_capabilities`）。

### 零数据库混合检索架构

- **中文/英文字段加权 BM25**：支持中文 bigram + 英文技术词切分、简繁归一化、IDF 覆盖率防误触护栏；未配置 Embedding Key 或接口超时时自动无感降级为 BM25。
- **构建期增量向量 + Int8 标量量化**：`scripts/build-mcp-index.mjs` 按章节内容 SHA-256 增量调用 OpenAI 兼容 Embedding 接口（默认阿里云百炼 `text-embedding-v4`，512 维，单批 10 条），将向量压缩约 8 倍缓存到 `data/embedding-cache.json`（151 章节仅约 109 KB），二次构建零 API 消耗。
- **RRF 融合与运行时护栏**：`search_notes` 并行融合 BM25 与向量余弦相似度（`k = 60`），内置 Query 内存 LRU 缓存、3 秒超时降级与 `score_breakdown` 透明打分明细。

### 检索质量评测（30 题真实基准）

使用 `npm run eval:search` 在当前 17 篇笔记（151 章节）上对 10 题精确术语、15 题中文口语/跨繁简语义问句、5 题库外负样本进行自动评测（完整报告见 [`eval/search-eval-report.md`](eval/search-eval-report.md)）：

| 检索方案 | 总体 Recall@1 | 总体 Recall@3 | 总体 MRR@5 | 精确术语 Recall@3 | 语义问句 Recall@3 | 负样本低噪拦截 | 平均延迟 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **v1 旧版子串 AND** | 40.0% | 40.0% | 0.400 | 100.0% | 0.0% | 5/5 | 0.7 ms |
| **v2 改进中文 BM25** | 84.0% | 88.0% | 0.860 | 100.0% | 80.0% | 4/5 | 3.8 ms |
| **v3 BM25 + 向量 RRF (`text-embedding-v4`)** | **84.0%** | **100.0%** | **0.913** | **100.0%** | **100.0%** | **5/5** | 820.6 ms* |

> *注：v3 延迟为 30 题全冷查询的远程 Embedding RTT 均值；线上热门查询命中内存 LRU 缓存后回落至 5 ms 内。

## 一键搭建你自己的精读站 + 本地出版台（一人一站一条龙）

[![Deploy with Vercel](https://vercel.com/button)](https://vercel.com/new/clone?repository-url=https%3A%2F%2Fgithub.com%2FCxHsin%2Fnailong-share)

1. 点击上方按钮或 Fork 本仓库到你自己的 GitHub 账号，Vercel 会自动忽略 `studio/` 目录，仅构建并部署极速静态站点与 `/api/mcp`。
2. **（可选）开启语义混合检索**：参考 [`.env.example`](.env.example)，在本地 `.env.local` 与 Vercel 项目的 Environment Variables 中配置 `DASHSCOPE_API_KEY`（或任意 OpenAI 兼容的 `EMBEDDING_API_KEY` / `EMBEDDING_BASE_URL` / `EMBEDDING_MODEL`）。不配置也能免费运行完整的中文 BM25 检索。
3. **启动内置本地出版工作台（`studio/`）**：克隆你自己的仓库到本地，执行一次构建后即可打开 `http://127.0.0.1:8000` 粘贴 Bilibili / YouTube 链接全自动生成精读文章与 PDF，并一键发布回本仓库 `src/content/notes/`（自动定位仓库根目录，零路径配置）：

```powershell
# 安装 Python 依赖（需本机已装 yt-dlp、ffmpeg、xelatex）
python -m pip install -r studio/backend/requirements.txt

# 构建工作台前端（与 Nailong Share 1:1 统一深浅编辑风 UI）
cd studio/frontend && npm install && npm run build

# 启动单端口本地出版工作台
cd ../backend
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

4. 在 `studio/` 审校满意后点「发布到站点」，会自动写入笔记、配图、PDF 并重建 Hybrid MCP 向量缓存；`git push` 后 Vercel 自动上线你的新文章与最新 MCP 知识库。详细架构见 [`studio/README.md`](studio/README.md)。

## 推荐好文章或视频

发现一篇有启发的文章、一场值得整理的讲座，或一段讲得清楚的教程？可以直接[提交 Issue](https://github.com/CxHsin/nailong-share/issues/new)，无需先写好笔记或准备 PDF。

推荐时请提供：

- **标题与原始链接**：方便找到完整内容。
- **作者或频道**：保留来源信息。
- **推荐理由**：它讲了什么、哪些观点或方法值得学习、适合谁阅读。

维护者会评估推荐内容，决定是否整理发布。主题不限，欢迎分享你认为好的内容。

## 参与贡献

### 通过 Pull Request 投稿

如果你已经整理好内容，可以向 [Nailong Share 仓库](https://github.com/CxHsin/nailong-share) 提交 PR：

1. Fork 仓库，克隆自己的 Fork，并创建本次投稿的分支。
2. 按下方「内容格式与导入」准备 Markdown 正文、封面、配图和 PDF；视频笔记可以使用下方推荐的 skill 制作 PDF，已有 LaTeX 笔记可以使用导入脚本。
3. 在仓库根目录运行 `npm ci`、`npm run check` 和 `npm run build`，再用 `npm run preview` 检查正文、图片、公式和 PDF 下载。
4. 提交并推送到自己的 Fork，向本仓库的 `main` 分支发起 PR，说明内容来源、推荐理由和已完成的检查。
5. 根据维护者的反馈完善内容，审核通过并合并后发布。

投稿请注明原作者和原始链接，确认所提交的文字、图片和 PDF 可以公开分享；清楚区分原作者观点与整理者补充，引用与转述保持准确。

提交贡献即表示你同意将自己有权授权的代码按 MIT 协议、原创笔记、PDF 与原创配图按 CC BY 4.0 协议发布，详见下方「开源协议与内容授权」。第三方素材请标明来源与授权信息。

### 其他贡献

也欢迎通过 [Issue](https://github.com/CxHsin/nailong-share/issues/new) 或 PR 纠正错别字、补充资料、修正内容错误、改善阅读体验和修复网站问题。内容纠错请附上对应阅读页、章节位置和参考来源；网站问题请描述复现步骤与预期行为。

## 内容格式与导入

以下路径和命令均以网站仓库根目录为基准；在本工作区中，对应 `website/` 目录。

一篇完整投稿由三部分组成：`src/content/notes/<slug>.md` 中的正文和元数据、`public/media/<slug>/` 下的正文图片与封面、同一目录下的 `note.pdf`。每份内容对应一个阅读页。标签自由填写，不需要预先建立栏目。**仅添加 PDF 不会自动生成网页正文**，请同时提供 Markdown 或通过导入脚本生成正文。

### 直接添加 Markdown

创建 `src/content/notes/example.md`，将资源放进 `public/media/example/`。正文支持 Markdown、代码块、`$...$` 行内公式和 `$$...$$` 独立公式。章节使用 `##`、小节使用 `###`，目录自动生成。

元数据示例：

```markdown
---
title: "内容标题"
description: "一两句话介绍值得阅读的内容。"
date: "2026-10-15"
author: "原作者或频道"
source: "https://www.youtube.com/watch?v=VIDEO_ID"
duration: "30 分钟"
tags: ["任意标签"]
cover: "/media/example/cover.jpg"
pdf: "/media/example/note.pdf"
---

## 第一章

正文内容。

![图片说明](/media/example/figure.jpg)
```

`date` 是整理日期；`source` 填原始文章或视频链接；`duration` 为可选的视频时长，文章可省略。`cover` 和 `pdf` 指向随投稿提交的资源。

### 使用 skill 制作投稿 PDF

整理视频内容时，可以使用 [wdkns/wdkns-skills](https://github.com/wdkns/wdkns-skills) 中的 skill，生成结构化、配图丰富的中文 LaTeX 讲义和 PDF：

| 视频来源 | Skill |
| --- | --- |
| YouTube | [youtube-render-pdf](https://github.com/wdkns/wdkns-skills/tree/main/skills/youtube-render-pdf) |
| Bilibili | [bilibili-render-pdf](https://github.com/wdkns/wdkns-skills/tree/main/skills/bilibili-render-pdf) |

1. 下载或克隆该技能仓库，将需要的完整 skill 目录放到本机 `~/.codex/skills/` 下（Windows 通常为 `C:\Users\<用户名>\.codex\skills\`）。
2. 按该仓库的 [使用说明](https://github.com/wdkns/wdkns-skills#使用方式) 准备依赖，并查看对应 skill 的 `SKILL.md`。制作视频讲义需要 `yt-dlp`、`ffmpeg`、XeLaTeX 等本地工具，具体要求以技能说明为准。
3. 在 Codex 中提供视频链接，并指定对应 skill。例如：

```text
$youtube-render-pdf https://www.youtube.com/watch?v=VIDEO_ID
请生成结构化中文讲义，包含原始来源、章节、关键配图、完整 LaTeX 源文件和最终 PDF。
将全部资源存放在 outputs/<视频名称>/ 中。
```

Bilibili 视频使用 `$bilibili-render-pdf` 并替换为对应链接。生成后请核对内容、来源、配图和 PDF 排版，再按下一节导入网页正文并提交 PR。这些 skill 是可选工具，也欢迎使用其他方式完成符合投稿格式的材料。

### 导入已有 LaTeX 视频笔记

在本地准备好完整 `.tex`、对应 `.pdf` 与配图，再运行导入脚本；也可以使用视频转 PDF skill 生成这些材料。Python、Pandoc、LaTeX 仅用于本地导入，自动部署无需安装它们。在本工作区中，每条视频的全部原始资源和中间产物统一存放在根目录 `outputs/` 下的视频子目录中。

```powershell
python -m pip install -r scripts/requirements.txt
python scripts/import_note.py --source '../outputs/常驻主动型智能体/常驻主动型智能体如何工作_notes.tex' --slug always-on-agents --date 2026-10-13 --description '从工具循环到持续协作，理解常驻智能体背后的运行架构、持久工作流与记忆机制。' --tags '智能体,系统设计'
npm run check
npm run build
npm run preview
```

`--source` 指向完整主 `.tex`，默认使用同名 PDF；可以通过 `--pdf` 指定 PDF。独立克隆仓库时，将示例路径替换为自己的笔记路径。`--slug` 是稳定的网址路径，使用小写英文字母、数字和短横线。相同 slug 再次导入会更新原有正文和相关图片。`--date` 是整理日期。

脚本读取现有技能产物中的 `notetitle`、`videochannel`、`videourl`、`videoduration`、`videocoverpath` 元数据；保留章节、正文、图注、视频时间、列表、表格、代码、数学公式和提示框。TikZ 图会在本地通过 XeLaTeX 导出为图片，需要已有的 `xelatex`。脚本只复制引用到的图片与 PDF，不复制视频、原始字幕和中间文件。

导入后请检查正文和图表。使用新 LaTeX 宏或复杂布局时，不支持的原生 LaTeX 块会报错，需导出为网页可用图片或补充对应转换。

## 本地开发与检查

网站采用 Astro 静态生成与 Pagefind 中文正文搜索，无数据库和在线转换服务。使用 Node.js 22.12 或更新的受支持版本，在仓库根目录运行：

```powershell
npm ci
npm run check
npm run build
npm run eval:search
npm run preview
```

浏览器打开命令显示的本地地址。修改页面时使用 `npm run dev`；正文搜索索引在 `npm run build` 后生成，因此检查搜索请使用 `npm run preview`。

`npm run check` 检查类型，`npm run build` 生成页面和正文搜索索引。`scripts/verify-site.cjs` 可用 Playwright 验证导航、搜索与章节跳转、主题记忆、PDF 字节、图片链接、正文结构及手机/平板布局；默认从本地 Playwright 加载，或通过 `PLAYWRIGHT_MODULE` 指定安装路径，`CHROMIUM_PATH` 指定 Chromium 路径。运行前先启动生产预览服务器。

网站支持深浅主题切换与主题记忆，按 `/` 可聚焦搜索。桌面首页显示推荐主题，窄屏隐藏侧栏；主题关注状态保存在本地浏览器中。阅读页提供章节导航、代码高亮和数学公式排版。

## 开源协议与内容授权

- **网站代码**采用 [MIT 协议](LICENSE)，允许使用、修改和分发，包括商业用途；需保留版权声明和协议文本。
- **原创笔记、PDF 与原创配图**采用 [CC BY 4.0](LICENSE-CONTENT)，允许分享和改编，包括商业用途；使用时请注明作者与来源、附上[协议链接](https://creativecommons.org/licenses/by/4.0/)，并说明是否做过修改。
- **第三方内容**，包括原文章、原视频、引用、截图、字体和其他素材，仍遵循原权利人的授权条件，不因收录到本站而自动采用上述协议。字体授权文件保留在 [`public/fonts/`](public/fonts/) 中。

制作 PDF 的 [wdkns-skills](https://github.com/wdkns/wdkns-skills) 是独立项目，使用或修改该工具时请遵循其自身的 [LICENSE](https://github.com/wdkns/wdkns-skills/blob/main/LICENSE)。
