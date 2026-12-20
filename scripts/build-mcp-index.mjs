import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  fetchEmbeddingsBatch,
  quantizeVector,
  resolveEmbeddingConfig,
} from '../api/_lib/hybrid-search.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEBSITE_ROOT = path.resolve(__dirname, '..');
const NOTES_DIR = path.join(WEBSITE_ROOT, 'src', 'content', 'notes');
const DATA_DIR = path.join(WEBSITE_ROOT, 'data');
const EMBEDDING_CACHE_FILE = path.join(DATA_DIR, 'embedding-cache.json');
const GENERATED_DIR = path.join(WEBSITE_ROOT, 'api', '_generated');
const GENERATED_JS_FILE = path.join(GENERATED_DIR, 'notes-index.js');
const GENERATED_DTS_FILE = path.join(GENERATED_DIR, 'notes-index.d.ts');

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

function parseFrontmatter(raw) {
  const match = raw.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n([\s\S]*)$/);
  if (!match) return { meta: {}, body: raw };

  const meta = {};
  for (const rawLine of match[1].split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    const colon = line.indexOf(':');
    if (colon === -1) continue;
    const key = line.slice(0, colon).trim();
    const val = line.slice(colon + 1).trim();

    if (val.startsWith('[') && val.endsWith(']')) {
      try {
        meta[key] = JSON.parse(val);
      } catch {
        meta[key] = val
          .slice(1, -1)
          .split(',')
          .map((s) => s.trim().replace(/^["']|["']$/g, ''))
          .filter(Boolean);
      }
    } else if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      meta[key] = val.slice(1, -1);
    } else {
      meta[key] = val;
    }
  }
  return { meta, body: match[2] };
}

function cleanMarkdownForAgent(body) {
  return body
    .replace(/\r\n/g, '\n')
    .replace(/<figure[^>]*>\s*/g, '')
    .replace(/\s*<\/figure>/g, '')
    .replace(
      /<img[^>]*src="([^"]+)"[^>]*alt="([^"]*)"[^>]*\/?>/g,
      (_m, src, alt) => `![${alt}](${src})`,
    )
    .replace(/<figcaption>([\s\S]*?)<\/figcaption>/g, '*图注：$1*')
    .replace(/<p class="source-note">([\s\S]*?)<\/p>/g, '_$1_')
    .replace(/<\/?div[^>]*>/g, '')
    .replace(/<\/?strong>/g, '**')
    .replace(/<\/?em>/g, '*')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function extractTimestampRange(sectionBody) {
  const topLines = sectionBody.split('\n').slice(0, 6);
  for (const line of topLines) {
    const m1 = line.match(/视频时间[：:]\s*([^\n]+)/);
    if (m1) return m1[1].trim();
    const m2 = line.match(/原视频字幕定位区间[：:]\s*([^；。\n]+)/);
    if (m2) return m2[1].trim();
  }
  return '';
}

function splitSections(body) {
  const cleaned = cleanMarkdownForAgent(body);
  const lines = cleaned.split('\n');
  const rawSections = [];

  let currentHeading = '导言与概览';
  let currentLevel = 1;
  let currentLines = [];
  let inCodeFence = false;

  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      inCodeFence = !inCodeFence;
      currentLines.push(line);
      continue;
    }

    if (!inCodeFence) {
      const h2 = line.match(/^##\s+(.+?)\s*$/);
      if (h2) {
        const text = currentLines.join('\n').trim();
        if (text) {
          rawSections.push({ heading: currentHeading, level: currentLevel, content: text });
        }
        currentHeading = h2[1].trim();
        currentLevel = 2;
        currentLines = [];
        continue;
      }
    }

    currentLines.push(line);
  }

  const tail = currentLines.join('\n').trim();
  if (tail) {
    rawSections.push({ heading: currentHeading, level: currentLevel, content: tail });
  }

  return rawSections.map((sec, idx) => ({
    section_index: idx,
    heading: sec.heading,
    level: sec.level,
    timestamp_range: extractTimestampRange(sec.content),
    content: sec.content,
    char_count: sec.content.length,
  }));
}

function buildEmbeddingInput(note, sec) {
  const parts = [
    `标题：${note.title}`,
    note.tags.length > 0 ? `标签：${note.tags.join('、')}` : '',
    `章节：${sec.heading}`,
    `正文：${sec.content}`,
  ].filter(Boolean);
  // Keep well within text-embedding-v4's 8192-token limit
  return parts.join('\n').slice(0, 5500);
}

function sha256(text) {
  return crypto.createHash('sha256').update(text, 'utf8').digest('hex').slice(0, 24);
}

function loadEmbeddingCache() {
  if (!fs.existsSync(EMBEDDING_CACHE_FILE)) {
    return { version: 1, model: null, dimensions: 0, entries: {} };
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(EMBEDDING_CACHE_FILE, 'utf8'));
    if (parsed && typeof parsed === 'object' && parsed.entries) {
      return parsed;
    }
  } catch (err) {
    console.warn(`[mcp-index] Failed to parse embedding cache, starting fresh: ${err.message}`);
  }
  return { version: 1, model: null, dimensions: 0, entries: {} };
}

function saveEmbeddingCache(cache) {
  fs.mkdirSync(DATA_DIR, { recursive: true });
  fs.writeFileSync(EMBEDDING_CACHE_FILE, JSON.stringify(cache), 'utf8');
}

async function attachSectionEmbeddings(notes) {
  const config = resolveEmbeddingConfig(process.env);
  const skipEmbeddings = process.env.SKIP_EMBEDDINGS === '1';
  const cache = loadEmbeddingCache();

  // If cache was built with a different model/dimensions and we have an API key, reset cache
  const cacheMatchesConfig =
    cache.model === config.model && cache.dimensions === config.dimensions;

  const activeEntries =
    cacheMatchesConfig || !config.apiKey ? { ...cache.entries } : {};
  const activeModel = cacheMatchesConfig ? cache.model : config.apiKey ? config.model : cache.model;
  const activeDims = cacheMatchesConfig
    ? cache.dimensions
    : config.apiKey
      ? config.dimensions
      : cache.dimensions;

  const missingItems = [];
  const sectionJobs = [];

  for (const note of notes) {
    for (const sec of note.sections) {
      const inputText = buildEmbeddingInput(note, sec);
      const targetModel = activeModel || config.model;
      const targetDims = activeDims || config.dimensions;
      const hash = sha256(`${targetModel}:${targetDims}:${inputText}`);
      sectionJobs.push({ note, sec, hash, inputText });
      if (!activeEntries[hash]) {
        missingItems.push({ hash, inputText });
      }
    }
  }

  let newlyComputed = 0;
  if (missingItems.length > 0 && config.apiKey && !skipEmbeddings) {
    console.log(
      `[mcp-index] Computing embeddings for ${missingItems.length} new/changed sections via ${config.model} (${config.dimensions}d, batch=10)...`,
    );
    try {
      const rawVectors = await fetchEmbeddingsBatch(
        missingItems.map((m) => m.inputText),
        config,
        { batchSize: 10, timeoutMs: 20000 },
      );
      for (let i = 0; i < missingItems.length; i += 1) {
        activeEntries[missingItems[i].hash] = quantizeVector(rawVectors[i]);
        newlyComputed += 1;
      }
      // Prune orphaned hashes no longer referenced by current notes
      const validHashes = new Set(sectionJobs.map((j) => j.hash));
      const prunedEntries = {};
      for (const hash of validHashes) {
        if (activeEntries[hash]) prunedEntries[hash] = activeEntries[hash];
      }
      saveEmbeddingCache({
        version: 1,
        model: config.model,
        dimensions: config.dimensions,
        updated_at: new Date().toISOString(),
        entries: prunedEntries,
      });
      console.log(
        `[mcp-index] Saved ${Object.keys(prunedEntries).length} quantized section embeddings -> data/embedding-cache.json`,
      );
    } catch (err) {
      if (process.env.REQUIRE_EMBEDDINGS === '1') {
        throw err;
      }
      console.warn(
        `[mcp-index] Embedding API call failed (${err.message}); falling back to cached vectors / BM25.`,
      );
    }
  } else if (missingItems.length > 0 && !config.apiKey) {
    console.log(
      `[mcp-index] No DASHSCOPE_API_KEY / EMBEDDING_API_KEY set; ${missingItems.length} sections without cached vectors (BM25 remains fully active).`,
    );
  }

  let indexedCount = 0;
  for (const job of sectionJobs) {
    const vec = activeEntries[job.hash];
    if (vec) {
      job.sec.vec = vec;
      indexedCount += 1;
    }
  }

  return {
    model: indexedCount > 0 ? activeModel || config.model : null,
    dimensions: indexedCount > 0 ? activeDims || config.dimensions : 0,
    indexed_sections: indexedCount,
    total_sections: sectionJobs.length,
    newly_computed: newlyComputed,
  };
}

async function main() {
  loadEnvFiles();

  const files = fs
    .readdirSync(NOTES_DIR)
    .filter((f) => f.endsWith('.md'))
    .sort();

  const notes = [];
  for (const file of files) {
    const slug = file.replace(/\.md$/, '');
    const raw = fs.readFileSync(path.join(NOTES_DIR, file), 'utf8');
    const { meta, body } = parseFrontmatter(raw);
    const sections = splitSections(body);
    const charCount = sections.reduce((sum, s) => sum + s.char_count, 0);
    const tags = Array.isArray(meta.tags)
      ? meta.tags.map((t) => String(t).trim()).filter(Boolean)
      : [];

    notes.push({
      slug,
      title: String(meta.title || slug).trim(),
      description: String(meta.description || '').trim(),
      date: String(meta.date || '').trim(),
      author: String(meta.author || '').trim(),
      source: String(meta.source || '').trim(),
      duration: String(meta.duration || '').trim(),
      tags,
      cover: String(meta.cover || `/media/${slug}/cover.jpg`).trim(),
      pdf: String(meta.pdf || `/media/${slug}/note.pdf`).trim(),
      page_path: `/read/${slug}`,
      char_count: charCount,
      section_count: sections.length,
      sections,
    });
  }

  notes.sort((a, b) => {
    if (a.date !== b.date) return b.date.localeCompare(a.date);
    return a.slug.localeCompare(b.slug);
  });

  const embeddingMeta = await attachSectionEmbeddings(notes);

  fs.mkdirSync(GENERATED_DIR, { recursive: true });
  const generatedAt = new Date().toISOString();
  const publicEmbeddingMeta = {
    model: embeddingMeta.model,
    dimensions: embeddingMeta.dimensions,
    indexed_sections: embeddingMeta.indexed_sections,
    total_sections: embeddingMeta.total_sections,
  };

  const jsSource = `// Auto-generated by scripts/build-mcp-index.mjs — do not edit manually.
export const GENERATED_AT = ${JSON.stringify(generatedAt)};
export const EMBEDDING_META = ${JSON.stringify(publicEmbeddingMeta)};
export const NOTES_INDEX = ${JSON.stringify(notes)};
`;

  const dtsSource = `// Auto-generated by scripts/build-mcp-index.mjs — do not edit manually.
export interface QuantizedVector {
  s: number;
  b64: string;
}

export interface IndexedSection {
  section_index: number;
  heading: string;
  level: number;
  timestamp_range: string;
  content: string;
  char_count: number;
  vec?: QuantizedVector;
}

export interface IndexedNote {
  slug: string;
  title: string;
  description: string;
  date: string;
  author: string;
  source: string;
  duration: string;
  tags: string[];
  cover: string;
  pdf: string;
  page_path: string;
  char_count: number;
  section_count: number;
  sections: IndexedSection[];
}

export interface EmbeddingMeta {
  model: string | null;
  dimensions: number;
  indexed_sections: number;
  total_sections: number;
}

export declare const GENERATED_AT: string;
export declare const EMBEDDING_META: EmbeddingMeta;
export declare const NOTES_INDEX: IndexedNote[];
`;

  const legacyTs = path.join(GENERATED_DIR, 'notes-index.ts');
  if (fs.existsSync(legacyTs)) fs.unlinkSync(legacyTs);

  fs.writeFileSync(GENERATED_JS_FILE, jsSource, 'utf8');
  fs.writeFileSync(GENERATED_DTS_FILE, dtsSource, 'utf8');

  const totalSections = notes.reduce((sum, n) => sum + n.section_count, 0);
  const totalChars = notes.reduce((sum, n) => sum + n.char_count, 0);
  console.log(
    `[mcp-index] Generated ${notes.length} notes (${totalSections} sections, ${totalChars.toLocaleString()} chars, vectors: ${embeddingMeta.indexed_sections}/${totalSections}${embeddingMeta.model ? ` via ${embeddingMeta.model}@${embeddingMeta.dimensions}d` : ''}) -> api/_generated/notes-index.js`,
  );
}

main().catch((err) => {
  console.error('[mcp-index] Build failed:', err);
  process.exit(1);
});
