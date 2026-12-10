import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEBSITE_ROOT = path.resolve(__dirname, '..');
const NOTES_DIR = path.join(WEBSITE_ROOT, 'src', 'content', 'notes');
const GENERATED_DIR = path.join(WEBSITE_ROOT, 'api', '_generated');
const GENERATED_JS_FILE = path.join(GENERATED_DIR, 'notes-index.js');
const GENERATED_DTS_FILE = path.join(GENERATED_DIR, 'notes-index.d.ts');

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

function main() {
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

  fs.mkdirSync(GENERATED_DIR, { recursive: true });
  const generatedAt = new Date().toISOString();
  const jsSource = `// Auto-generated by scripts/build-mcp-index.mjs — do not edit manually.
export const GENERATED_AT = ${JSON.stringify(generatedAt)};
export const NOTES_INDEX = ${JSON.stringify(notes)};
`;
  const dtsSource = `// Auto-generated by scripts/build-mcp-index.mjs — do not edit manually.
export interface IndexedSection {
  section_index: number;
  heading: string;
  level: number;
  timestamp_range: string;
  content: string;
  char_count: number;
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

export declare const GENERATED_AT: string;
export declare const NOTES_INDEX: IndexedNote[];
`;

  // Remove legacy .ts file if present
  const legacyTs = path.join(GENERATED_DIR, 'notes-index.ts');
  if (fs.existsSync(legacyTs)) fs.unlinkSync(legacyTs);

  fs.writeFileSync(GENERATED_JS_FILE, jsSource, 'utf8');
  fs.writeFileSync(GENERATED_DTS_FILE, dtsSource, 'utf8');
  const totalSections = notes.reduce((sum, n) => sum + n.section_count, 0);
  const totalChars = notes.reduce((sum, n) => sum + n.char_count, 0);
  console.log(
    `[mcp-index] Generated ${notes.length} notes (${totalSections} sections, ${totalChars.toLocaleString()} chars) -> api/_generated/notes-index.js`,
  );
}

main();
