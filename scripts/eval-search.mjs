import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import { fileURLToPath, pathToFileURL } from 'node:url';
import {
  countIndexedVectors,
  resolveEmbeddingConfig,
  searchNotesHybrid,
  searchNotesLegacy,
} from '../api/_lib/hybrid-search.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEBSITE_ROOT = path.resolve(__dirname, '..');
const QUERIES_FILE = path.join(__dirname, 'eval-queries.json');
const INDEX_FILE = path.join(WEBSITE_ROOT, 'api', '_generated', 'notes-index.js');
const REPORT_FILE = path.join(WEBSITE_ROOT, 'eval', 'search-eval-report.md');

function loadEnvFiles() {
  for (const filename of ['.env', '.env.local']) {
    const filePath = path.join(WEBSITE_ROOT, filename);
    if (!fs.existsSync(filePath)) continue;
    const raw = fs.readFileSync(filePath, 'utf8');
    for (const rawLine of raw.split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line || line.startsWith('#')) continue;
      const eq = line.indexOf('=');
      if (eq === -1) continue;
      const key = line.slice(0, eq).trim();
      let val = line.slice(eq + 1).trim();
      if (
        (val.startsWith('"') && val.endsWith('"')) ||
        (val.startsWith("'") && val.endsWith("'"))
      ) {
        val = val.slice(1, -1);
      }
      if (key && !process.env[key]) {
        process.env[key] = val;
      }
    }
  }
}

function pct(num, den) {
  if (!den) return '0.0%';
  return `${((num / den) * 100).toFixed(1)}%`;
}

async function runMode(modeName, runner, queries) {
  const perQuery = [];
  let totalLatency = 0;

  for (const q of queries) {
    const t0 = performance.now();
    const res = await runner(q.query);
    const ms = performance.now() - t0;
    totalLatency += ms;

    const topSlugs = [];
    for (const hit of res.hits) {
      if (!topSlugs.includes(hit.note_slug)) {
        topSlugs.push(hit.note_slug);
      }
    }

    if (q.category === 'negative') {
      const topScore =
        res.hits[0]?.score_breakdown?.vector_score ??
        res.hits[0]?.score_breakdown?.bm25_score ??
        0;
      const cleanReject =
        res.hits.length === 0 ||
        (res.search_mode === 'hybrid_rrf'
          ? (res.hits[0]?.score_breakdown?.vector_score ?? 0) < 0.45 &&
            (res.hits[0]?.score_breakdown?.bm25_score ?? 0) < 3.5
          : (res.hits[0]?.score_breakdown?.bm25_score ?? 0) < 3.5);
      perQuery.push({
        ...q,
        hitAt1: false,
        hitAt3: false,
        rr: 0,
        cleanReject,
        topScore,
        topHits: res.hits.slice(0, 3).map((h) => `${h.note_slug}#${h.section_index}`),
        ms,
      });
    } else {
      const expected = new Set(q.expected_slugs);
      const rankIdx = topSlugs.findIndex((slug) => expected.has(slug));
      const rank = rankIdx === -1 ? null : rankIdx + 1;
      perQuery.push({
        ...q,
        rank,
        hitAt1: rank === 1,
        hitAt3: rank !== null && rank <= 3,
        rr: rank !== null && rank <= 5 ? 1 / rank : 0,
        topHits: res.hits.slice(0, 3).map((h) => `${h.note_slug}#${h.section_index}`),
        ms,
      });
    }
  }

  const pos = perQuery.filter((r) => r.category !== 'negative');
  const exact = perQuery.filter((r) => r.category === 'exact');
  const semantic = perQuery.filter((r) => r.category === 'semantic');
  const negative = perQuery.filter((r) => r.category === 'negative');

  const summarize = (arr) => ({
    count: arr.length,
    r1: arr.filter((x) => x.hitAt1).length,
    r3: arr.filter((x) => x.hitAt3).length,
    mrr5: arr.length ? arr.reduce((s, x) => s + x.rr, 0) / arr.length : 0,
  });

  return {
    modeName,
    overall: summarize(pos),
    exact: summarize(exact),
    semantic: summarize(semantic),
    negativeClean: negative.filter((x) => x.cleanReject).length,
    negativeTotal: negative.length,
    avgLatencyMs: totalLatency / queries.length,
    perQuery,
  };
}

function formatMarkdownReport(results, meta) {
  const lines = [
    '# Nailong Share Remote MCP 检索评测报告',
    '',
    `- **评测时间**：${new Date().toISOString()}`,
    `- **知识库规模**：${meta.notesCount} 篇笔记，${meta.sectionsCount} 个章节`,
    `- **向量索引状态**：${meta.indexedVectors}/${meta.sectionsCount} 章节${meta.embeddingModel ? `（\`${meta.embeddingModel}\`, ${meta.embeddingDimensions}d, Int8 量化）` : '（未生成，仅评测 BM25）'}`,
    `- **评测题集**：${meta.totalQueries} 题（精确术语 ${meta.exactCount} 题 + 中文口语/跨繁简语义 ${meta.semanticCount} 题 + 库外负样本 ${meta.negativeCount} 题）`,
    '',
    '## 综合指标对比',
    '',
    '| 检索方案 | 总体 Recall@1 | 总体 Recall@3 | 总体 MRR@5 | 精确术语 Recall@3 | 语义问句 Recall@3 | 负样本低噪拦截 | 平均延迟 |',
    '| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |',
  ];

  for (const r of results) {
    lines.push(
      `| **${r.modeName}** | ${pct(r.overall.r1, r.overall.count)} | ${pct(r.overall.r3, r.overall.count)} | ${r.overall.mrr5.toFixed(3)} | ${pct(r.exact.r3, r.exact.count)} | ${pct(r.semantic.r3, r.semantic.count)} | ${r.negativeClean}/${r.negativeTotal} | ${r.avgLatencyMs.toFixed(1)} ms |`,
    );
  }

  lines.push('', '## Bad Case 对比（最新方案未进 Top-3 或旧版失败典型题）', '');
  const best = results[results.length - 1];
  const legacy = results[0];

  const improved = best.perQuery.filter((q, i) => q.category !== 'negative' && q.hitAt3 && !legacy.perQuery[i].hitAt3);
  lines.push(`- **相对旧版子串匹配新增命中的题目数**：**${improved.length}** / ${best.overall.count}`);

  const missed = best.perQuery.filter((q) => q.category !== 'negative' && !q.hitAt3);
  if (missed.length === 0) {
    lines.push('- **最新方案 Top-3 未命中题**：0 题（全部正样本进入 Top-3）');
  } else {
    lines.push('- **最新方案 Top-3 未命中题**：');
    for (const m of missed) {
      lines.push(
        `  - \`${m.id}\` (${m.category}) "${m.query}" → 期望 \`${m.expected_slugs.join('/')}\`，实际 Top-3：\`${m.topHits.join(', ') || '无命中'}\``,
      );
    }
  }

  lines.push('');
  return lines.join('\n');
}

async function main() {
  loadEnvFiles();

  if (!fs.existsSync(INDEX_FILE)) {
    console.error('[eval-search] api/_generated/notes-index.js not found. Run `npm run check` or `node scripts/build-mcp-index.mjs` first.');
    process.exit(1);
  }

  const indexModule = await import(pathToFileURL(INDEX_FILE).href);
  const notes = indexModule.NOTES_INDEX;
  const embeddingMeta = indexModule.EMBEDDING_META;
  const queries = JSON.parse(fs.readFileSync(QUERIES_FILE, 'utf8'));
  const baseUrl = 'https://nailong-share.vercel.app';
  const embConfig = resolveEmbeddingConfig(process.env);
  const indexedVectors = countIndexedVectors(notes);

  const results = [];

  results.push(
    await runMode(
      'v1 旧版子串 AND',
      async (query) => searchNotesLegacy(notes, baseUrl, { query, limit: 10 }),
      queries,
    ),
  );

  results.push(
    await runMode(
      'v2 改进中文 BM25',
      async (query) =>
        searchNotesHybrid(notes, baseUrl, {
          query,
          limit: 10,
          mode: 'bm25',
          embeddingMeta,
        }),
      queries,
    ),
  );

  if (indexedVectors > 0 && embConfig.apiKey) {
    results.push(
      await runMode(
        `v3 BM25 + 向量 RRF (${embConfig.model})`,
        async (query) =>
          searchNotesHybrid(notes, baseUrl, {
            query,
            limit: 10,
            mode: 'hybrid',
            embeddingMeta,
            embeddingConfig: embConfig,
            timeoutMs: 8000,
          }),
        queries,
      ),
    );
  } else {
    console.log(
      '[eval-search] Skipping v3 hybrid_rrf: configure DASHSCOPE_API_KEY in .env.local and re-run `node scripts/build-mcp-index.mjs && npm run eval:search` to benchmark full vector RRF.',
    );
  }

  const totalSections = notes.reduce((s, n) => s + n.section_count, 0);
  const report = formatMarkdownReport(results, {
    notesCount: notes.length,
    sectionsCount: totalSections,
    indexedVectors,
    embeddingModel: embeddingMeta?.model ?? null,
    embeddingDimensions: embeddingMeta?.dimensions ?? 0,
    totalQueries: queries.length,
    exactCount: queries.filter((q) => q.category === 'exact').length,
    semanticCount: queries.filter((q) => q.category === 'semantic').length,
    negativeCount: queries.filter((q) => q.category === 'negative').length,
  });

  fs.mkdirSync(path.dirname(REPORT_FILE), { recursive: true });
  fs.writeFileSync(REPORT_FILE, report, 'utf8');

  console.log('\n' + report);
  console.log(`[eval-search] Report saved -> ${path.relative(WEBSITE_ROOT, REPORT_FILE)}`);
}

main().catch((err) => {
  console.error('[eval-search] Failed:', err);
  process.exit(1);
});
