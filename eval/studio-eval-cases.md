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
