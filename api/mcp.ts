import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { WebStandardStreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/webStandardStreamableHttp.js';
import { z } from 'zod';
import {
  EMBEDDING_META,
  GENERATED_AT,
  NOTES_INDEX,
  type IndexedNote,
  type IndexedSection,
} from './_generated/notes-index.js';
import {
  resolveEmbeddingConfig,
  searchNotesHybrid,
} from './_lib/hybrid-search.js';

const DEFAULT_SITE_URL = 'https://nailong-share.vercel.app';

const CORS_HEADERS: Record<string, string> = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, DELETE, OPTIONS',
  'Access-Control-Allow-Headers':
    'Content-Type, Accept, Authorization, Mcp-Session-Id, Last-Event-ID, MCP-Protocol-Version',
  'Access-Control-Expose-Headers': 'Mcp-Session-Id',
};

function withCors(response: Response): Response {
  const headers = new Headers(response.headers);
  for (const [key, value] of Object.entries(CORS_HEADERS)) {
    if (!headers.has(key)) headers.set(key, value);
  }
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

function resolveUrl(baseUrl: string, pathOrUrl: string): string {
  if (/^https?:\/\//i.test(pathOrUrl)) return pathOrUrl;
  const trimmed = baseUrl.replace(/\/+$/, '');
  const normalized = pathOrUrl.startsWith('/') ? pathOrUrl : `/${pathOrUrl}`;
  return `${trimmed}${normalized}`;
}

function toNoteSummary(note: IndexedNote, baseUrl: string) {
  return {
    slug: note.slug,
    title: note.title,
    description: note.description,
    date: note.date,
    author: note.author,
    source_url: note.source,
    duration: note.duration,
    tags: note.tags,
    page_url: resolveUrl(baseUrl, note.page_path),
    pdf_url: resolveUrl(baseUrl, note.pdf),
    cover_url: resolveUrl(baseUrl, note.cover),
    char_count: note.char_count,
    section_count: note.section_count,
  };
}

function stripSectionVector(sec: IndexedSection) {
  const { vec: _vec, ...publicSection } = sec;
  return publicSection;
}

function jsonText(data: unknown) {
  return {
    content: [
      {
        type: 'text' as const,
        text: JSON.stringify(data, null, 2),
      },
    ],
  };
}

export function createNailongMcpServer(baseUrl: string): McpServer {
  const server = new McpServer({
    name: 'nailong-share-mcp',
    version: '1.1.0',
  });

  server.registerTool(
    'list_notes',
    {
      description:
        'List all study notes published on Nailong Share with metadata (title, description, tags, author, original source URL, reading page URL, PDF download URL, section count).',
      inputSchema: {
        tag: z.string().optional().describe('Optional exact tag filter (e.g. "智能体", "校招", "实习").'),
        limit: z.number().int().min(1).max(100).optional().describe('Maximum notes to return (default 50).'),
        offset: z.number().int().min(0).optional().describe('Pagination offset (default 0).'),
      },
    },
    async ({ tag, limit, offset }) => {
      const tagLower = tag?.trim().toLowerCase();
      const filtered = tagLower
        ? NOTES_INDEX.filter((n) => n.tags.some((t) => t.toLowerCase() === tagLower))
        : NOTES_INDEX;
      const start = Math.max(offset ?? 0, 0);
      const count = Math.min(Math.max(limit ?? 50, 1), 100);
      return jsonText({
        total: filtered.length,
        notes: filtered.slice(start, start + count).map((n) => toNoteSummary(n, baseUrl)),
      });
    },
  );

  server.registerTool(
    'list_tags',
    {
      description: 'List all tags across Nailong Share notes with note counts.',
      inputSchema: {},
    },
    async () => {
      const counts = new Map<string, number>();
      for (const note of NOTES_INDEX) {
        for (const tag of note.tags) {
          counts.set(tag, (counts.get(tag) ?? 0) + 1);
        }
      }
      const tags = Array.from(counts.entries())
        .map(([tag, count]) => ({ tag, count }))
        .sort((a, b) => b.count - a.count || a.tag.localeCompare(b.tag));
      return jsonText({ tags });
    },
  );

  server.registerTool(
    'search_notes',
    {
      description:
        'Hybrid search (Chinese/English BM25 + semantic vector RRF with automatic BM25 fallback) across note titles, descriptions, tags, section headings, and Markdown body text. Supports natural Chinese/English questions as well as exact keywords. Returns ranked matching sections with snippets, section_index, and score_breakdown.',
      inputSchema: {
        query: z.string().min(1).describe('Natural language question or keywords (Chinese & English supported).'),
        tag: z.string().optional().describe('Optional exact tag filter.'),
        limit: z.number().int().min(1).max(30).optional().describe('Maximum hits to return (default 10).'),
        mode: z
          .enum(['auto', 'hybrid', 'bm25'])
          .optional()
          .describe('Retrieval mode: auto (default, hybrid RRF when vectors+key are available else BM25), hybrid, or bm25.'),
      },
    },
    async ({ query, tag, limit, mode }) => {
      const result = await searchNotesHybrid(NOTES_INDEX, baseUrl, {
        query,
        tag,
        limit,
        mode,
        embeddingMeta: EMBEDDING_META,
      });
      return jsonText({ query, ...result });
    },
  );

  server.registerTool(
    'get_note_outline',
    {
      description:
        'Get a note metadata summary (including page URL, PDF URL, source URL) and its ordered table of contents (section_index, heading, timestamp_range, char_count).',
      inputSchema: {
        slug: z.string().min(1).describe('Note slug from list_notes or search_notes.'),
      },
    },
    async ({ slug }) => {
      const note = NOTES_INDEX.find((n) => n.slug === slug);
      if (!note) {
        return {
          isError: true,
          content: [{ type: 'text' as const, text: `Note '${slug}' not found.` }],
        };
      }
      return jsonText({
        note: toNoteSummary(note, baseUrl),
        sections: note.sections.map((s) => ({
          section_index: s.section_index,
          heading: s.heading,
          level: s.level,
          timestamp_range: s.timestamp_range,
          char_count: s.char_count,
        })),
      });
    },
  );

  server.registerTool(
    'get_note_content',
    {
      description:
        'Read Markdown content of a note. Pass section_index (from get_note_outline or search_notes) to fetch a single section cleanly, or omit section_index to read the full note (capped by max_chars).',
      inputSchema: {
        slug: z.string().min(1).describe('Note slug.'),
        section_index: z
          .number()
          .int()
          .min(0)
          .optional()
          .describe('Optional 0-based section index.'),
        max_chars: z
          .number()
          .int()
          .min(1000)
          .max(120000)
          .optional()
          .describe('Maximum total characters when reading full note (default 30000).'),
      },
    },
    async ({ slug, section_index, max_chars }) => {
      const note = NOTES_INDEX.find((n) => n.slug === slug);
      if (!note) {
        return {
          isError: true,
          content: [{ type: 'text' as const, text: `Note '${slug}' not found.` }],
        };
      }

      const maxChars = Math.min(Math.max(max_chars ?? 30000, 1000), 120000);
      const selected: IndexedSection[] =
        typeof section_index === 'number'
          ? note.sections.filter((s) => s.section_index === section_index)
          : note.sections;

      if (typeof section_index === 'number' && selected.length === 0) {
        return {
          isError: true,
          content: [
            {
              type: 'text' as const,
              text: `Section ${section_index} not found in note '${slug}' (total sections: ${note.section_count}).`,
            },
          ],
        };
      }

      let remaining = maxChars;
      let truncated = false;
      const bounded = [];

      for (const sec of selected) {
        if (remaining <= 0) {
          truncated = true;
          break;
        }
        const cleanSec = stripSectionVector(sec);
        if (cleanSec.content.length <= remaining) {
          bounded.push(cleanSec);
          remaining -= cleanSec.content.length;
        } else {
          bounded.push({
            ...cleanSec,
            content: `${cleanSec.content.slice(0, remaining)}\n\n[...truncated; call get_note_content with a specific section_index to read full sections...]`,
          });
          truncated = true;
          remaining = 0;
          break;
        }
      }

      return jsonText({
        note: toNoteSummary(note, baseUrl),
        section_index: typeof section_index === 'number' ? section_index : null,
        total_sections: note.section_count,
        truncated,
        sections: bounded,
      });
    },
  );

  return server;
}

function getBaseUrl(request: Request): string {
  try {
    const url = new URL(request.url);
    if (url.hostname === 'localhost' || url.hostname === '127.0.0.1') {
      return url.origin;
    }
    return url.origin || DEFAULT_SITE_URL;
  } catch {
    return DEFAULT_SITE_URL;
  }
}

async function handleMcp(request: Request): Promise<Response> {
  const baseUrl = getBaseUrl(request);
  const server = createNailongMcpServer(baseUrl);
  const transport = new WebStandardStreamableHTTPServerTransport({
    sessionIdGenerator: undefined,
    enableJsonResponse: true,
  });

  await server.connect(transport);
  const response = await transport.handleRequest(request);
  return withCors(response);
}

export async function OPTIONS(): Promise<Response> {
  return new Response(null, { status: 204, headers: CORS_HEADERS });
}

export async function GET(request: Request): Promise<Response> {
  const accept = request.headers.get('accept') ?? '';
  if (accept.includes('text/event-stream')) {
    return handleMcp(request);
  }

  const baseUrl = getBaseUrl(request);
  const embConfig = resolveEmbeddingConfig();
  const hybridReady =
    EMBEDDING_META.indexed_sections > 0 &&
    Boolean(embConfig.apiKey) &&
    (!EMBEDDING_META.model || EMBEDDING_META.model === embConfig.model);

  return withCors(
    Response.json({
      name: 'nailong-share-mcp',
      version: '1.1.0',
      status: 'ok',
      transport: 'streamable-http',
      mcp_endpoint: `${baseUrl}/api/mcp`,
      llms_txt: `${baseUrl}/llms.txt`,
      notes_count: NOTES_INDEX.length,
      generated_at: GENERATED_AT,
      search_capabilities: {
        bm25_ready: true,
        hybrid_ready: hybridReady,
        embedding_model: EMBEDDING_META.model,
        embedding_dimensions: EMBEDDING_META.dimensions,
        indexed_vectors: EMBEDDING_META.indexed_sections,
        total_sections: EMBEDDING_META.total_sections,
      },
      tools: [
        'list_notes',
        'list_tags',
        'search_notes',
        'get_note_outline',
        'get_note_content',
      ],
    }),
  );
}

export async function POST(request: Request): Promise<Response> {
  return handleMcp(request);
}

export async function DELETE(request: Request): Promise<Response> {
  return handleMcp(request);
}
