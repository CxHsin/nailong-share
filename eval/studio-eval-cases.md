# Nailong Studio — 真实 Bad Case 与 Verify 自愈演进记录（Eval Cases）

> 本文档沉淀在真实视频流水线压测中发现的代表性 Bad Case、根因定位、确定性护栏（Deterministic Guard / Self-Healing）与可验证回归测试，作为多模态生成流水线持续评测（Eval）的基线素材。

---

## Case 01：100 分钟英文长视频分段编辑出现「语言漂移」（Language Drift）

- **来源样本**：`poteto 直播：Agent 总犯同样的错？别自动化一个烂循环丨Lauren Tan 用 100 分钟聊透软件工厂`（时长 `01:34:03`，分段数 7+）
- **复现现象（Before）**：
  - 尽管 System Prompt 中已写明“【语言铁律】所有章节标题、正文、编者注必须使用流畅简体中文”，但在长视频多段编辑面对纯英文长上下文时，`qwen-plus` 依然发生了典型的 **Prompt Attenuation / Language Drift**：
    - 实测审计 `03_draft.json`：全篇 **21 节中有 9 节**（`sec_04`、`sec_05`、`sec_10`–`sec_16`）的标题、正文、编者注与图注全部退化为 **100% 纯英文（CJK 占比 0.0%）**，拖累全文中文占比跌至 **`26.6%`**；
    - 同时伴随两类副产物：单星号斜体（`*good* code *and*`）以及分钟被误写为秒数（`00:29:32` 输出为 `29.53s` 而非 `1772s`）。
- **核心洞察（来自该视频本身的原则）**：
  - 单靠在 Prompt 里反复强调“严禁输出英文”属于**概率性软约束**，在长上下文多轮分段调用中必然存在长尾漂移；必须把检验前移为**确定性代码护栏 + 自动自愈闭环**。
- **工程修复（After）**：
  1. **确定性检测器**（`studio/backend/app/pipeline/s3_edit.py`）：`compute_cjk_ratio()` + `is_section_language_drifted()` 逐节检查标题（CJK < 20%）与正文/编者注（CJK < 30%），避免被同分段内的正常中文章节平均掩盖。
  2. **分段自愈重写**（`CHINESE_DRIFT_REPAIR_PROMPT`）：仅当检测到漂移分段时自动触发一次低温度（`0.15`）忠实译审重写，保持全部时间戳与配图槽位结构不变，仅在重写后 CJK 占比真实提升时采纳，并记录 `language_drift_repaired_chunks` 遥测计数。
  3. **Verify 质检红线**（`studio/backend/app/pipeline/s6_render_verify.py`）：在 `VerifyReport` 新增 `chinese_ratio_pct`、`drifted_sections` 与 `language_drift_repaired_chunks` 字段及「中文一致性与语言漂移自愈」检查项（`drifted_sections == 0 && chinese_ratio_pct >= 35%`）；同时对英文原声视频放宽英译中字符压缩基准（`>= 12%`），避免误伤正常译文。
  4. **单测回归**：`test_language_drift_detection_and_verify_gate`（双语中文科技文 0 误报，纯英漂移段 100% 检出拦截）。

---

## Case 02：YouTube 视频字幕 `HTTP 429` + 音频/视频下载 `HTTP 403`

- **来源样本**：`https://www.youtube.com/watch?v=tUPPVhBBcoM`（*Software Engineering Is Becoming Factory Engineering – Zach Lloyd, Warp*，20:36）
- **复现现象（Before）**：
  1. `yt-dlp` 一次性请求 `--sub-langs zh-Hans,zh-CN,zh,en` 时，优先命中了 YouTube 机翻自动字幕 `zh-Hans`，立即触发 `HTTP 429 Too Many Requests` 并中断，导致未能下载到原本可直接获取的原声自动字幕 `en-orig`；
  2. 字幕失败后切入零登录音频下载，由于旧版 `yt-dlp` 未启用 JS runtime 解算 YouTube EJS 签名挑战，音频与视频均报 `HTTP 403 Forbidden`；
  3. YouTube `VTT -> SRT` 转换出的自动字幕包含时间戳后的空行与 10ms 闪现/双行滚动重复，原始 `5785` 行字幕中约 **66% 为重复文本**，且标准空行分段解析会丢失部分台词。
- **工程修复（After）**：
  1. **安全字幕轨道优先级**（`studio/backend/app/adapters/youtube.py`）：基于 `probe()` 返回的 `meta.subtitle_langs` 按「人工中文 → 人工英文 → 其它人工字幕 → 原声自动字幕 `*-orig`」逐轨请求，彻底避开高限流机翻轨道；
  2. **EJS 解算与轻量化抽帧流**：升级 `yt-dlp>=2026.12.0`，在 `YouTubeAdapter._base_cmd()` 自动注入 `--js-runtimes node`，并将抽帧用视频流精简为 720p MP4；
  3. **状态机式 SRT 解析与滚动去重**（`studio/backend/app/adapters/base.py`）：重写 `parse_srt_file(dedupe_rolling=True)`，兼容时间戳后空行并自动去重双行滚动字幕，实测将 20 分钟 YouTube 视频 `tUPPVhBBcoM` 原声字幕从 **`1152` 条精准去重为 `579` 条**，零台词遗漏、零 429 报错。
  4. **单测回归**：`test_youtube_srt_dedupe_and_subtitle_priority`。

---

## Case 03：图文精读模式「大块输入导致后半段偷懒压缩 + 退化为第三人称摘要腔」

- **来源样本**：
  - `2b871b9f46`（*Software Engineering Is Becoming Factory Engineering — Zach Lloyd, Warp*，20:36，英文原声 `17,619` 字符）
  - `98709d8aca`（*人机协作的视角，AI 时代的学习指南与焦虑缓解*，18:23，中文原声 `7,631` 字符）
- **复现现象（Before）**：
  - 由于图文精读模式此前与总结模式共用 `max_window_sec=900s`（15 分钟超大块）且未传 `max_tokens`，单次 LLM 输出天然收敛在 ~1,000–1,500 字舒适区，导致严重的**前详后略 / 全文压缩**：
    - `2b871b9f46` 全文 `17,619` 英文字符仅产出 `2,728` 汉字（总保留率 **`15.5%`**，`sec_01` 仅 **`11.7%`**），且后半段（`sec_03`、`sec_04`）突然从第一人称退化为“讲者强调…他将这一新范式称为…”的第三人称摘要；
    - `98709d8aca` 全文 `7,631` 汉字仅保留 `3,278` 汉字（**`43.0%`**），其中 `sec_02`（5 分钟 `2,136` 字）被压缩成 3 段共 **`411` 字（`19.2%`）**。
- **工程修复（After）**：
  1. **模式差异化细分分块 + 显式输出预算**（`s3_edit.py` + `llm/client.py`）：`illustrated_transcript` 模式收紧为 **`max_window_sec=240s`（4 分钟）+ 字符上限（中文 `2,400` 字 / 英文 `4,200` 字符）+ `max_tokens=8192`**，让每块无损输出正好落在模型最高质量区间内，彻底杜绝大块压缩。
  2. **1:1 对齐 `bilibili-illustrated-transcript-pdf` 无损轻整理 Prompt**（`prompts.py`）：内置正反例对照，严禁第三人称总结腔，要求完整保留讲者第一人称口吻与所有例子、步骤、纠错与收尾讨论，并在每段 `user_prompt` 动态给出下限字数锚点。
  3. **确定性防压缩与防摘要腔自愈护栏**（`is_chunk_over_compressed` + `TRANSCRIPT_FIDELITY_EXPAND_PROMPT`）：逐块检查保留率（中文 `< 58%` / 英文 `< 24%`）及第三人称摘要句式占比（`>= 50%`），触发即对照原字幕自动展开重写，并记录 `over_compressed_repaired_chunks`。
  4. **Verify 单节最低保留率红线**（`s6_render_verify.py`）：新增 `min_section_retention_pct`，专门拦截“前半段写得细、后半段偷懒压缩”的偏科生成。
  5. **单测回归**：`test_lossless_chunking_and_anti_compression_guard`。

---

## Case 04：长视频目录碎片化（编辑分块与章节目录硬耦合）

- **来源样本**：`99514fd789`（94 分钟直播，产出 **21 个同级一级目录**；改用 4 分钟无损细分块后若不解耦将膨胀至 24–35 个目录项）
- **核心架构矛盾**：
  - 无损正文整理需要 **细粒度分块（~4 分钟）**，防止模型偷懒压缩；
  - 人类阅读目录需要 **粗粒度骨架（20 分钟 5–6 章；100 分钟 8–12 章）**。
- **工程修复（After）**：
  1. **段内续写标记**（`continues_previous: true`）：向每块注入上一章标题与末尾摘录，同一话题跨块自动无缝续接正文与配图，不强行起新章；
  2. **全局无损目录归并**（`OUTLINE_CONSOLIDATE_PROMPT` + `apply_outline_consolidation`）：当总章节数超过按时长计算的目录上限（`_target_max_sections`，上限 12 章）时，仅基于标题与首句预览做一次极轻量归并调用（约 ¥0.001），随后由确定性 Python 严格校验相邻 1:1 映射并无损拼接原段落/编者注/配图槽位，正文零改写、零丢字。
  3. **单测回归**：`test_outline_consolidation_lossless_and_guards`（验证 100% 段落/图槽保留与漏节/乱序计划拒绝）。


