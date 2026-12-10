import type { APIRoute } from 'astro';
import { getCollection } from 'astro:content';

export const prerender = true;

export const GET: APIRoute = async () => {
  const entries = (await getCollection('notes')).sort((a, b) => {
    if (a.data.date !== b.data.date) return b.data.date.localeCompare(a.data.date);
    return a.id.localeCompare(b.id);
  });

  const baseUrl = 'https://nailong-share.vercel.app';
  const lines: string[] = [
    '# Nailong Share',
    '',
    '> 留下值得重读的内容。公开视频与文章精读笔记库，提供网页正文、PDF 下载以及 Remote MCP 检索接口。',
    '',
    '## Agent / MCP 接入',
    '',
    `- Remote MCP (Streamable HTTP): ${baseUrl}/api/mcp`,
    '- 可用 MCP Tools: `list_notes`, `list_tags`, `search_notes`, `get_note_outline`, `get_note_content`',
    '',
    `## 收录笔记（共 ${entries.length} 篇）`,
    '',
  ];

  for (const entry of entries) {
    const slug = entry.id.replace(/\.md$/, '');
    const d = entry.data;
    const tags = d.tags.length > 0 ? ` [${d.tags.join(', ')}]` : '';
    lines.push(`- [${d.title}](${baseUrl}/read/${slug})${tags}（${d.date}，${d.author}）：${d.description}`);
    lines.push(`  - PDF: ${baseUrl}${d.pdf}`);
    lines.push(`  - Source: ${d.source}`);
  }

  lines.push('');

  return new Response(lines.join('\n'), {
    headers: {
      'Content-Type': 'text/plain; charset=utf-8',
    },
  });
};
