import React, { useEffect, useRef, useState } from 'react';
import type { ArticlePayload, FrameSlot, HealthPayload, JobDetail, PublicSettings } from './types';

const STEP_LABELS: Record<string, string> = {
  probe: '探测元数据',
  transcribe: '字幕 / 云端ASR',
  edit: '高保真成稿',
  frames: 'VLM 核验选帧',
  review: '选帧定稿',
  render: 'PDF 编译质检',
};

const STEP_ORDER = ['probe', 'transcribe', 'edit', 'frames', 'review', 'render'];

const STATUS_BADGE: Record<string, { label: string; cls: string }> = {
  pending: { label: '排队中', cls: '' },
  running: { label: '生成中', cls: 'warn' },
  waiting_review: { label: '待审校插图', cls: 'warn' },
  ready: { label: 'PDF 已就绪', cls: 'ok' },
  published: { label: '已发布', cls: 'ok' },
  failed: { label: '已中断', cls: 'err' },
};

function formatApiError(detail: unknown, fallback: string): string {
  if (!detail) return fallback;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((item) => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object') {
          const obj = item as { loc?: unknown[]; msg?: string };
          const field = Array.isArray(obj.loc) ? String(obj.loc[obj.loc.length - 1] ?? '') : '';
          return field ? `${field}: ${obj.msg ?? '格式不正确'}` : (obj.msg ?? '');
        }
        return '';
      })
      .filter(Boolean);
    return msgs.length > 0 ? msgs.join('；') : fallback;
  }
  return fallback;
}

function normalizeSlugInput(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/[\s_]+/g, '-')
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^-+|-+$/g, '');
}

const MODE_LABELS: Record<string, string> = {
  illustrated_transcript: '图文精读',
  structured_notes: '结构化总结',
};

function parseJobIdFromHash(): string | null {
  const m = window.location.hash.match(/^#\/job\/([a-zA-Z0-9_-]+)/);
  return m ? m[1] : null;
}

/** Build exact timestamp deep-link for Bilibili (?t=sec) or YouTube (&t=secs). */
function buildTimestampUrl(baseUrl: string, platform: string, seconds: number): string {
  const sec = Math.max(0, Math.floor(seconds));
  try {
    const u = new URL(baseUrl);
    if (platform === 'youtube' || u.hostname.includes('youtu')) {
      u.searchParams.set('t', `${sec}s`);
    } else {
      u.searchParams.set('t', String(sec));
    }
    return u.toString();
  } catch {
    return baseUrl;
  }
}

/** Render inline **bold** and `code` cleanly in editorial prose without dangerouslySetInnerHTML. */
function renderInlineProse(text: string): React.ReactNode {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={idx}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return <code key={idx}>{part.slice(1, -1)}</code>;
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

function buildCopyableMarkdown(article: ArticlePayload, slotMap: Map<string, FrameSlot>): string {
  const lines: string[] = [
    `# ${article.title}`,
    '',
    `> ${article.description}`,
    '',
    `- **作者 / 频道**：${article.meta.channel}`,
    `- **发布日期**：${article.meta.publish_date} · **时长**：${article.meta.duration_label}`,
    `- **原始链接**：${article.meta.url}`,
    '',
  ];

  for (const sec of article.sections) {
    lines.push(`## ${sec.heading}`, '', `*视频时间：${sec.time_range}*`, '');
    const secSlots = sec.slots.map((s) => slotMap.get(s.slot_id) ?? s).filter((s) => s.included);
    sec.paragraphs.forEach((p, idx) => {
      lines.push(p, '');
      if (idx === 0) {
        for (const slot of secSlots) {
          const cand = slot.candidates.find((c) => c.filename === slot.selected_filename);
          lines.push(`> [配图 · 源帧 ${cand?.frame_label ?? '-'}] ${slot.caption}`, '');
        }
      }
    });
    for (const note of sec.editor_notes) {
      lines.push(`> **编者注**：${note}`, '');
    }
  }
  return lines.join('\n').trim();
}

export function App() {
  const [theme, setTheme] = useState<'dark' | 'light'>(() =>
    document.documentElement.dataset.theme === 'light' ? 'light' : 'dark',
  );
  const [health, setHealth] = useState<HealthPayload | null>(null);
  const [jobs, setJobs] = useState<JobDetail[]>([]);
  const [feedFilter, setFeedFilter] = useState<'all' | 'ready' | 'published'>('all');

  // 2-view router: null = Home Feed, string = Dedicated Reading & Review View
  const [activeJobId, setActiveJobId] = useState<string | null>(() => parseJobIdFromHash());
  const [activeJob, setActiveJob] = useState<JobDetail | null>(null);
  const [article, setArticle] = useState<ArticlePayload | null>(null);
  const [slots, setSlots] = useState<FrameSlot[]>([]);
  const [logs, setLogs] = useState<string[]>([]);

  // Home Composer state
  const [urlInput, setUrlInput] = useState('');
  const [outputMode, setOutputMode] = useState<'illustrated_transcript' | 'structured_notes'>(
    'illustrated_transcript',
  );
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [pauseForReview, setPauseForReview] = useState(false);
  const [maxFigures, setMaxFigures] = useState(6);
  const [submitting, setSubmitting] = useState(false);

  // Reading View progressive-disclosure toggles
  const [reviewMode, setReviewMode] = useState(false);
  const [openPickerSlot, setOpenPickerSlot] = useState<string | null>(null);
  const [hasUnsavedFrameEdits, setHasUnsavedFrameEdits] = useState(false);
  const [showPipelinePanel, setShowPipelinePanel] = useState(false);
  const [showVerifyPanel, setShowVerifyPanel] = useState(false);
  const [showPublishPanel, setShowPublishPanel] = useState(false);
  const [copiedMd, setCopiedMd] = useState(false);
  const [activeTocId, setActiveTocId] = useState<string>('');

  // Publish state
  const [pubSlug, setPubSlug] = useState('');
  const [pubDesc, setPubDesc] = useState('');
  const [pubTags, setPubTags] = useState('');
  const [pubAutoPush, setPubAutoPush] = useState(true);
  const [pubMsg, setPubMsg] = useState<string | null>(null);
  const [pubLiveUrl, setPubLiveUrl] = useState<string | null>(null);
  const [pubErr, setPubErr] = useState<string | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [suggestingSlug, setSuggestingSlug] = useState(false);
  const [confirming, setConfirming] = useState(false);

  // Settings Modal state (Magpie-style 2-pane settings)
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<'models' | 'sources' | 'publish' | 'env'>('models');
  const [providerPreset, setProviderPreset] = useState<'dashscope' | 'openai' | 'custom'>('dashscope');
  const [testingConn, setTestingConn] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [installingTool, setInstallingTool] = useState<string | null>(null);
  const [installFeedback, setInstallFeedback] = useState<{
    ok: boolean;
    tool: string;
    message: string;
    log_tail?: string;
  } | null>(null);
  const [copiedHintTool, setCopiedHintTool] = useState<string | null>(null);
  const [settingsForm, setSettingsForm] = useState({
    api_key: '',
    base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    text_model: 'qwen-plus',
    vision_model: 'qwen3-vl-plus',
    asr_model: 'qwen3-asr-flash',
    cookies_from_browser: '',
    bilibili_cookie: '',
    nailong_share_dir: '',
    site_name: 'Nailong Share',
    site_url: 'https://nailong-share.vercel.app/',
    publish_mode: 'nailong_share' as 'nailong_share' | 'custom_markdown',
    custom_notes_subdir: 'notes',
    custom_media_subdir: 'media',
  });
  const [publicSettings, setPublicSettings] = useState<PublicSettings | null>(null);
  const [savingSettings, setSavingSettings] = useState(false);
  const baseUrlInputRef = useRef<HTMLInputElement | null>(null);

  const inferPresetFromUrl = (url: string): 'dashscope' | 'openai' | 'custom' => {
    const low = (url || '').toLowerCase();
    if (low.includes('dashscope')) return 'dashscope';
    if (low.includes('api.openai.com')) return 'openai';
    return 'custom';
  };

  const applyProviderPreset = (preset: 'dashscope' | 'openai' | 'custom') => {
    setTestResult(null);
    setProviderPreset(preset);
    if (preset === 'dashscope') {
      setSettingsForm((prev) => ({
        ...prev,
        base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        text_model: 'qwen-plus',
        vision_model: 'qwen3-vl-plus',
        asr_model: 'qwen3-asr-flash',
      }));
    } else if (preset === 'openai') {
      setSettingsForm((prev) => ({
        ...prev,
        base_url: 'https://api.openai.com/v1',
        text_model: 'gpt-4o-mini',
        vision_model: 'gpt-4o-mini',
        asr_model: 'whisper-1',
      }));
    } else {
      setSettingsForm((prev) => {
        const isBuiltInUrl =
          prev.base_url.includes('dashscope') || prev.base_url.includes('api.openai.com');
        return {
          ...prev,
          base_url: isBuiltInUrl ? '' : prev.base_url,
        };
      });
      requestAnimationFrame(() => baseUrlInputRef.current?.focus());
    }
  };

  const applyCustomEndpointTemplate = (
    baseUrl: string,
    textModel: string,
    visionModel: string,
    asrModel: string,
  ) => {
    setTestResult(null);
    setProviderPreset('custom');
    setSettingsForm((prev) => ({
      ...prev,
      base_url: baseUrl,
      text_model: textModel,
      vision_model: visionModel,
      asr_model: asrModel,
    }));
  };

  const activePreset = providerPreset;

  const handleInstallTool = async (toolName: string) => {
    setInstallingTool(toolName);
    setInstallFeedback(null);
    try {
      const r = await fetch('/api/toolchain/install', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tool: toolName }),
      });
      const data = await r.json();
      setInstallFeedback({
        ok: Boolean(data.ok),
        tool: toolName,
        message: String(data.message || '执行完成'),
        log_tail: data.log_tail ? String(data.log_tail) : undefined,
      });
      await refreshHealth();
    } catch (err) {
      setInstallFeedback({
        ok: false,
        tool: toolName,
        message: `安装请求失败：${err}`,
      });
    } finally {
      setInstallingTool(null);
    }
  };

  const handleCopyInstallHint = async (toolName: string, hint: string) => {
    try {
      await navigator.clipboard.writeText(hint);
      setCopiedHintTool(toolName);
      setTimeout(() => setCopiedHintTool(null), 1600);
    } catch {
      /* ignore */
    }
  };

  const handleTestConnection = async () => {
    setTestingConn(true);
    setTestResult(null);
    try {
      const r = await fetch('/api/settings/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(settingsForm),
      });
      const data = await r.json();
      setTestResult({ ok: Boolean(data.ok), message: String(data.message || '检测完成') });
    } catch (err) {
      setTestResult({ ok: false, message: `请求失败：${err}` });
    } finally {
      setTestingConn(false);
    }
  };

  const esRef = useRef<EventSource | null>(null);
  const urlInputRef = useRef<HTMLInputElement | null>(null);

  const navigateHome = () => {
    window.location.hash = '#/';
    setActiveJobId(null);
    refreshJobs();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const navigateJob = (jobId: string) => {
    window.location.hash = `#/job/${jobId}`;
    setActiveJobId(jobId);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  useEffect(() => {
    const onHash = () => setActiveJobId(parseJobIdFromHash());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // Keyboard-first shortcuts: '/' focuses Home URL bar, 'Escape' closes modal or returns Home
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const inInput = target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName);
      if (e.key === '/' && !inInput && !activeJobId && !settingsOpen) {
        e.preventDefault();
        urlInputRef.current?.focus();
      } else if (e.key === 'Escape') {
        if (settingsOpen) {
          setSettingsOpen(false);
        } else if (showPublishPanel) {
          setShowPublishPanel(false);
        } else if (showPipelinePanel) {
          setShowPipelinePanel(false);
        } else if (showVerifyPanel) {
          setShowVerifyPanel(false);
        } else if (openPickerSlot) {
          setOpenPickerSlot(null);
        } else if (!inInput && activeJobId) {
          navigateHome();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [activeJobId, settingsOpen, showPublishPanel, showPipelinePanel, showVerifyPanel, openPickerSlot]);

  // Active section tracking — 1:1 with Nailong Share SideToc.astro scroll logic
  useEffect(() => {
    if (!article || article.sections.length === 0) return;
    let pending = false;
    const updateSection = () => {
      const header = document.querySelector('.site-header');
      const threshold = (header ? header.getBoundingClientRect().bottom : 56) + 40;
      let current = article.sections[0].section_id;
      for (const sec of article.sections) {
        const el = document.getElementById(sec.section_id);
        if (el && el.getBoundingClientRect().top <= threshold) {
          current = sec.section_id;
        }
      }
      setActiveTocId(current);
      pending = false;
    };
    const onScroll = () => {
      if (!pending) {
        pending = true;
        requestAnimationFrame(updateSection);
      }
    };
    updateSection();
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', updateSection);
    return () => {
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', updateSection);
    };
  }, [article]);

  const toggleTheme = () => {
    const next = theme === 'dark' ? 'light' : 'dark';
    setTheme(next);
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem('theme', next);
    } catch {
      /* ignore */
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', next === 'light' ? '#ffffff' : '#171717');
  };

  const refreshHealth = async () => {
    const r = await fetch('/api/health');
    if (r.ok) setHealth(await r.json());
  };

  const refreshSettings = async () => {
    const r = await fetch('/api/settings');
    if (r.ok) {
      const s: PublicSettings = await r.json();
      setPublicSettings(s);
      setProviderPreset(inferPresetFromUrl(s.base_url));
      setSettingsForm({
        api_key: s.api_key_masked || '',
        base_url: s.base_url,
        text_model: s.text_model,
        vision_model: s.vision_model,
        asr_model: s.asr_model,
        cookies_from_browser: s.cookies_from_browser,
        bilibili_cookie: s.bilibili_cookie_configured ? '••••••••' : '',
        nailong_share_dir: s.nailong_share_dir,
        site_name: s.site_name || 'Nailong Share',
        site_url: s.site_url ?? '',
        publish_mode: s.publish_mode === 'custom_markdown' ? 'custom_markdown' : 'nailong_share',
        custom_notes_subdir: s.custom_notes_subdir || 'notes',
        custom_media_subdir: s.custom_media_subdir || 'media',
      });
    }
  };

  const refreshJobs = async () => {
    const r = await fetch('/api/jobs');
    if (r.ok) setJobs(await r.json());
  };

  const refreshActiveJob = async (jobId: string) => {
    const r = await fetch(`/api/jobs/${jobId}`);
    if (!r.ok) return;
    const detail: JobDetail = await r.json();
    setActiveJob(detail);
    setJobs((prev) => prev.map((j) => (j.id === detail.id ? detail : j)));

    if (detail.status === 'failed') {
      setShowPipelinePanel(true);
    }
    if (detail.status === 'waiting_review') {
      setReviewMode(true);
    }

    const ar = await fetch(`/api/jobs/${jobId}/article`);
    if (ar.ok) {
      const art: ArticlePayload = await ar.json();
      setArticle(art);
      setSlots(art.sections.flatMap((s) => s.slots));
      setPubSlug((prev) => prev || detail.published_slug || art.suggested_slug || '');
      setPubDesc((prev) => prev || art.description || '');
      setPubTags((prev) => prev || (art.suggested_tags ?? []).join(', '));
    } else {
      setArticle(null);
      setSlots([]);
    }
  };

  useEffect(() => {
    refreshHealth();
    refreshSettings();
    refreshJobs();
  }, []);

  useEffect(() => {
    if (!activeJobId) {
      if (esRef.current) {
        esRef.current.close();
        esRef.current = null;
      }
      return;
    }

    setLogs([]);
    setArticle(null);
    setSlots([]);
    setReviewMode(false);
    setHasUnsavedFrameEdits(false);
    setOpenPickerSlot(null);
    setPubMsg(null);
    setPubSlug('');
    setPubDesc('');
    setPubTags('');
    setShowPipelinePanel(false);
    setShowVerifyPanel(false);
    setShowPublishPanel(false);
    refreshActiveJob(activeJobId);

    if (esRef.current) esRef.current.close();
    const es = new EventSource(`/api/jobs/${activeJobId}/events`);
    esRef.current = es;
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === 'log' && msg.message) {
          setLogs((prev) => [...prev.slice(-160), msg.message]);
        } else if (msg.type === 'step' || msg.type === 'status' || msg.type === 'error') {
          if (msg.message) {
            setLogs((prev) => [...prev.slice(-160), `[${msg.type}] ${msg.message}`]);
          }
          refreshActiveJob(activeJobId);
        }
      } catch {
        /* keepalive */
      }
    };
    return () => es.close();
  }, [activeJobId]);

  const handleCreateJob = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!urlInput.trim()) return;
    setSubmitting(true);
    try {
      const r = await fetch('/api/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url: urlInput.trim(),
          mode: outputMode,
          pause_for_review: pauseForReview,
          max_figures: maxFigures,
        }),
      });
      if (!r.ok) {
        const err = await r.json().catch(() => ({ detail: r.statusText }));
        alert(err.detail || '创建任务失败');
        return;
      }
      const created: JobDetail = await r.json();
      setUrlInput('');
      await refreshJobs();
      navigateJob(created.id);
    } finally {
      setSubmitting(false);
    }
  };

  const handleRetryStep = async (stepName: string) => {
    if (!activeJob) return;
    const r = await fetch(`/api/jobs/${activeJob.id}/steps/${stepName}/retry`, { method: 'POST' });
    if (!r.ok) {
      const err = await r.json().catch(() => ({ detail: '重试失败' }));
      alert(err.detail);
      return;
    }
    refreshActiveJob(activeJob.id);
  };

  const handleResumeJob = async (jobId: string) => {
    const r = await fetch(`/api/jobs/${jobId}/resume`, { method: 'POST' });
    if (!r.ok) {
      const err = await r.json().catch(() => ({ detail: '续跑失败' }));
      alert(err.detail);
      return;
    }
    if (activeJobId === jobId) {
      refreshActiveJob(jobId);
    } else {
      navigateJob(jobId);
    }
  };

  const handleCancelJob = async (jobId: string) => {
    const r = await fetch(`/api/jobs/${jobId}/cancel`, { method: 'POST' });
    if (!r.ok) {
      const err = await r.json().catch(() => ({ detail: '取消失败' }));
      alert(err.detail);
      return;
    }
    await refreshJobs();
    if (activeJobId === jobId) refreshActiveJob(jobId);
  };

  const handleDeleteJob = async (jobId: string, title: string) => {
    if (!window.confirm(`确定删除任务「${title}」及其本地缓存文件吗？`)) return;
    const r = await fetch(`/api/jobs/${jobId}`, { method: 'DELETE' });
    if (!r.ok) {
      const err = await r.json().catch(() => ({ detail: '删除失败' }));
      alert(err.detail);
      return;
    }
    if (activeJobId === jobId) {
      navigateHome();
    } else {
      refreshJobs();
    }
  };

  const updateSlotLocal = (slotId: string, patch: Partial<FrameSlot>) => {
    setHasUnsavedFrameEdits(true);
    setSlots((prev) => prev.map((s) => (s.slot_id === slotId ? { ...s, ...patch } : s)));
  };

  const handleConfirmReview = async () => {
    if (!activeJob) return;
    setConfirming(true);
    try {
      const r = await fetch(`/api/jobs/${activeJob.id}/frames/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          selections: slots.map((s) => ({
            slot_id: s.slot_id,
            selected_filename: s.selected_filename,
            caption: s.caption,
            included: s.included,
          })),
        }),
      });
      if (!r.ok) {
        const err = await r.json().catch(() => ({ detail: '重新编译失败' }));
        alert(err.detail);
        return;
      }
      setHasUnsavedFrameEdits(false);
      setOpenPickerSlot(null);
      refreshActiveJob(activeJob.id);
    } finally {
      setConfirming(false);
    }
  };

  const handleSuggestSlug = async (jobId: string, force = false) => {
    setSuggestingSlug(true);
    try {
      const r = await fetch(`/api/jobs/${jobId}/suggest-slug?force=${force ? 'true' : 'false'}`, {
        method: 'POST',
      });
      if (r.ok) {
        const data = await r.json();
        if (data.slug) setPubSlug(String(data.slug));
      }
    } catch {
      /* ignore */
    } finally {
      setSuggestingSlug(false);
    }
  };

  const handlePublish = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeJob) return;
    const cleanSlug = normalizeSlugInput(pubSlug);
    if (!cleanSlug) {
      setPubErr('请填写由英文字母或数字组成的文章 slug（例如 factory-engineering）。');
      return;
    }
    if (!pubDesc.trim() || pubDesc.trim().length < 4) {
      setPubErr('一句话简介至少需要 4 个字符。');
      return;
    }
    if (cleanSlug !== pubSlug) {
      setPubSlug(cleanSlug);
    }
    setPublishing(true);
    setPubMsg(null);
    setPubLiveUrl(null);
    setPubErr(null);
    try {
      const r = await fetch(`/api/jobs/${activeJob.id}/publish`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          slug: cleanSlug,
          description: pubDesc.trim(),
          tags: pubTags
            .split(/[,，]/)
            .map((t) => t.trim())
            .filter(Boolean),
          rebuild_mcp_index: true,
          auto_git_push:
            publicSettings?.publish_mode !== 'custom_markdown' && pubAutoPush,
        }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        setPubErr(formatApiError(data.detail, `发布失败（HTTP ${r.status}）`));
        return;
      }
      const gitNote = data.git_message ? ` · ${data.git_message}` : '';
      setPubMsg(
        `已写入 ${data.note_path}（资源 ${data.copied_assets?.length ?? 0} 个 · MCP 索引：${data.mcp_rebuilt ? '已重建' : '跳过'}${gitNote}）`,
      );
      if (data.git_pushed && data.live_note_url) {
        setPubLiveUrl(String(data.live_note_url));
      }
      refreshActiveJob(activeJob.id);
    } catch (err) {
      setPubErr(`网络请求失败：${err}`);
    } finally {
      setPublishing(false);
    }
  };

  const handleCopyMarkdown = async () => {
    if (!article) return;
    const md = buildCopyableMarkdown(article, slotMap);
    try {
      await navigator.clipboard.writeText(md);
      setCopiedMd(true);
      setTimeout(() => setCopiedMd(false), 1800);
    } catch {
      alert('复制失败，请手动复制');
    }
  };

  const handleSaveSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingSettings(true);
    try {
      const r = await fetch('/api/settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(settingsForm),
      });
      if (!r.ok) {
        alert('保存配置失败');
        return;
      }
      await refreshSettings();
      await refreshHealth();
      setSettingsOpen(false);
    } finally {
      setSavingSettings(false);
    }
  };

  const filteredJobs = jobs.filter((j) => {
    if (feedFilter === 'ready') return j.status === 'ready' || j.status === 'published';
    if (feedFilter === 'published') return j.status === 'published';
    return true;
  });

  const slotMap = new Map(slots.map((s) => [s.slot_id, s]));
  const doneStepCount = activeJob ? activeJob.steps.filter((s) => s.status === 'done').length : 0;
  const progressPct = activeJob
    ? Math.max(8, Math.round((doneStepCount / STEP_ORDER.length) * 100))
    : 0;

  return (
    <div>
      <header className="site-header">
        <div className="brand-group">
          <button type="button" className="brand" onClick={navigateHome}>
            Nailong Publisher
          </button>
          <span className="brand-sub">留下值得重读的内容</span>
        </div>

        <nav className="header-actions" aria-label="主导航">
          <button
            type="button"
            className="header-pill-btn"
            onClick={() => {
              refreshSettings();
              refreshHealth();
              setSettingsOpen(true);
            }}
          >
            <span
              className="dot"
              style={{
                width: 7,
                height: 7,
                borderRadius: '50%',
                background:
                  health && Object.values(health.toolchain).every((t) => t.available)
                    ? 'var(--ok)'
                    : 'var(--accent)',
              }}
            />
            <span>设置与环境</span>
          </button>

          {(publicSettings?.site_url ?? 'https://nailong-share.vercel.app/') && (
            <a
              className="header-pill-btn"
              href={publicSettings?.site_url || 'https://nailong-share.vercel.app/'}
              target="_blank"
              rel="noreferrer"
            >
              <span>{publicSettings?.site_name || 'Nailong Share'} ↗</span>
            </a>
          )}

          <button
            type="button"
            className="icon-button"
            onClick={toggleTheme}
            title={theme === 'dark' ? '切换浅色模式' : '切换深色模式'}
            aria-label="切换配色"
          >
            {theme === 'dark' ? (
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                <circle cx="12" cy="12" r="4" />
                <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" />
              </svg>
            ) : (
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
              </svg>
            )}
          </button>
        </nav>
      </header>

      {/* VIEW 1: HOME — Centered Single-Column Studio */}
      {!activeJobId ? (
        <main className="home-main">
          <div className="editorial-column">
            <section className="composer-hero">
              <h1>把值得重读的视频，沉淀为精读 PDF</h1>
              <p>粘贴 Bilibili 或 YouTube 链接，选择成稿风格，全自动产出带核验配图的文章与 PDF。</p>

              <form onSubmit={handleCreateJob}>
                <div className="url-bar">
                  <input
                    ref={urlInputRef}
                    type="text"
                    placeholder="粘贴 B 站 BV 号 / 链接，或 YouTube 链接…"
                    value={urlInput}
                    onChange={(e) => setUrlInput(e.target.value)}
                  />
                  <span className="kbd-hint" title="按 / 快速聚焦">
                    /
                  </span>
                  <button className="pill-primary" type="submit" disabled={submitting}>
                    {submitting ? '启动中…' : '生成 PDF'}
                  </button>
                </div>

                <div className="mode-selector" role="radiogroup" aria-label="成稿风格">
                  <button
                    type="button"
                    className={`mode-option ${outputMode === 'illustrated_transcript' ? 'active' : ''}`}
                    onClick={() => setOutputMode('illustrated_transcript')}
                  >
                    <div className="mode-option-title">
                      <span>图文精读</span>
                      <span className="mode-pill">保留原序</span>
                    </div>
                    <div className="mode-option-desc">
                      沿原视频时间线轻整理字幕，保留例子、推导与纠错，配 VLM 核验同步画面。
                    </div>
                  </button>

                  <button
                    type="button"
                    className={`mode-option ${outputMode === 'structured_notes' ? 'active' : ''}`}
                    onClick={() => setOutputMode('structured_notes')}
                  >
                    <div className="mode-option-title">
                      <span>结构化总结</span>
                      <span className="mode-pill">课程讲义</span>
                    </div>
                    <div className="mode-option-desc">
                      按知识逻辑重组提炼核心框架、要点提示框与关键配图，适合快速复习与系统掌握。
                    </div>
                  </button>
                </div>
              </form>

              <div className="composer-meta-row">
                <span>支持零登录自动转写 · 视觉选帧去重 · 一键同步至 Nailong Share</span>
                <button
                  type="button"
                  className="text-toggle-btn"
                  onClick={() => setShowAdvanced((v) => !v)}
                >
                  {showAdvanced ? '收起选项' : '更多选项'}
                </button>
              </div>

              {showAdvanced && (
                <div className="advanced-options">
                  <label>
                    <input
                      type="checkbox"
                      checked={pauseForReview}
                      onChange={(e) => setPauseForReview(e.target.checked)}
                    />
                    编译 PDF 前暂停审校插图
                  </label>
                  <label>
                    最大配图数
                    <input
                      type="number"
                      min={1}
                      max={16}
                      value={maxFigures}
                      onChange={(e) => setMaxFigures(Number(e.target.value) || 6)}
                    />
                  </label>
                </div>
              )}
            </section>

            <section className="feed-section">
              <div className="feed-tabs">
                <button
                  type="button"
                  className={`feed-tab ${feedFilter === 'all' ? 'active' : ''}`}
                  onClick={() => setFeedFilter('all')}
                >
                  全部生成 ({jobs.length})
                </button>
                <button
                  type="button"
                  className={`feed-tab ${feedFilter === 'ready' ? 'active' : ''}`}
                  onClick={() => setFeedFilter('ready')}
                >
                  PDF 已就绪
                </button>
                <button
                  type="button"
                  className={`feed-tab ${feedFilter === 'published' ? 'active' : ''}`}
                  onClick={() => setFeedFilter('published')}
                >
                  已发布到站点
                </button>
              </div>

              {filteredJobs.length === 0 ? (
                <p style={{ color: 'var(--faint)', fontSize: 14, padding: '36px 0' }}>
                  还没有符合条件的记录。在上方粘贴一条视频链接即可开始。
                </p>
              ) : (
                filteredJobs.map((job) => {
                  const badge = STATUS_BADGE[job.status] ?? { label: job.status, cls: '' };
                  return (
                    <article key={job.id} className="note-card">
                      <div className="card-author">
                        <strong>{job.channel || job.platform}</strong>
                        <span>·</span>
                        <span>{job.publish_date || job.created_at.slice(0, 10)}</span>
                        {job.duration_label && (
                          <>
                            <span>·</span>
                            <span>{job.duration_label}</span>
                          </>
                        )}
                        <span className="mode-pill">
                          {MODE_LABELS[job.mode] ?? '图文精读'}
                        </span>
                      </div>

                      <div
                        className={`card-main ${job.cover_url ? '' : 'no-cover'}`}
                        onClick={() => navigateJob(job.id)}
                        role="button"
                        tabIndex={0}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') navigateJob(job.id);
                        }}
                      >
                        <div className="card-copy">
                          <h2>{job.title}</h2>
                          <p className="card-description">
                            {job.description ||
                              (job.status === 'running'
                                ? '正在执行多模态流水线，点击查看实时进度…'
                                : '点击进入文章阅读页，浏览全文、核验配图或下载 PDF。')}
                          </p>
                        </div>
                        {job.cover_url && (
                          <div className="card-image">
                            <img src={job.cover_url} alt={job.title} loading="lazy" />
                          </div>
                        )}
                      </div>

                      <div className="card-footer">
                        <div className="card-tags">
                          <span className={`status-chip ${badge.cls}`}>
                            <span className="dot" />
                            {badge.label}
                          </span>
                          {job.tags.slice(0, 3).map((t) => (
                            <span key={t} className="card-tag-chip">
                              {t}
                            </span>
                          ))}
                        </div>

                        <div className="card-actions">
                          {(job.status === 'running' || job.status === 'pending') && (
                            <button
                              type="button"
                              className="card-btn warn"
                              onClick={() => handleCancelJob(job.id)}
                            >
                              取消任务
                            </button>
                          )}
                          {job.status === 'failed' && (
                            <button
                              type="button"
                              className="card-btn primary"
                              onClick={() => handleResumeJob(job.id)}
                            >
                              断点续跑
                            </button>
                          )}
                          <button
                            type="button"
                            className={`card-btn ${job.status === 'ready' || job.status === 'published' ? 'primary' : ''}`}
                            onClick={() => navigateJob(job.id)}
                          >
                            {job.status === 'running' ? '查看进度' : '阅读与审校'}
                          </button>
                          {job.pdf_url && (
                            <a
                              className="card-btn"
                              href={job.pdf_url}
                              target="_blank"
                              rel="noreferrer"
                            >
                              PDF ↗
                            </a>
                          )}
                          <button
                            type="button"
                            className="card-btn danger-icon"
                            title="删除此任务及本地缓存"
                            aria-label="删除任务"
                            onClick={() => handleDeleteJob(job.id, job.title)}
                          >
                            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                              <path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v6M14 11v6" />
                            </svg>
                          </button>
                        </div>
                      </div>
                    </article>
                  );
                })
              )}
            </section>
          </div>
        </main>
      ) : (
        /* VIEW 2: DEDICATED READING & PROGRESSIVE-DISCLOSURE REVIEW PAGE */
        <main className="reading-shell">
          <button type="button" className="back-nav" onClick={navigateHome}>
            ← 返回首页
          </button>

          {/* Linear-style Sleek Progress Banner while running (never blocks reading once draft is ready!) */}
          {activeJob && (activeJob.status === 'running' || activeJob.status === 'pending') && (
            <div className="live-progress-banner">
              <div className="live-progress-top">
                <span>
                  正在执行：
                  <strong>
                    {STEP_LABELS[activeJob.current_step ?? 'probe'] ?? activeJob.current_step}
                  </strong>{' '}
                  （{doneStepCount}/{STEP_ORDER.length}）
                  {logs.length > 0 && (
                    <span style={{ color: 'var(--faint)', marginLeft: 8, fontSize: 12 }}>
                      {logs[logs.length - 1].slice(0, 68)}
                    </span>
                  )}
                </span>
                <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexShrink: 0 }}>
                  <button
                    type="button"
                    className="text-toggle-btn"
                    onClick={() => setShowPipelinePanel(true)}
                  >
                    查看详情
                  </button>
                  <button
                    type="button"
                    className="figure-chip-btn"
                    onClick={() => handleCancelJob(activeJob.id)}
                  >
                    取消任务
                  </button>
                </div>
              </div>
              <div className="live-progress-track">
                <div className="live-progress-fill" style={{ width: `${progressPct}%` }} />
              </div>
            </div>
          )}

          {/* Inline Pipeline fallback ONLY before article draft exists (brand-new or failed early job) */}
          {activeJob && !article && (
            <section className="collapsible-panel">
              <div className="stage-header" style={{ marginBottom: 10 }}>
                <div>
                  <strong style={{ fontSize: 15 }}>流水线状态与断点重跑</strong>
                  <div className="stage-meta" style={{ marginTop: 4 }}>
                    <span>
                      {(activeJob.total_prompt_tokens + activeJob.total_completion_tokens).toLocaleString()} tokens
                    </span>
                    <span>·</span>
                    <span>预估 ¥{activeJob.total_cost_cny.toFixed(4)}</span>
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  {activeJob.status === 'failed' && (
                    <button
                      type="button"
                      className="pill-primary"
                      style={{ height: 32, padding: '0 14px', fontSize: 12.5 }}
                      onClick={() => handleResumeJob(activeJob.id)}
                    >
                      断点续跑
                    </button>
                  )}
                  <span className={`status-chip ${(STATUS_BADGE[activeJob.status] ?? {}).cls ?? ''}`}>
                    <span className="dot" />
                    {(STATUS_BADGE[activeJob.status] ?? { label: activeJob.status }).label}
                  </span>
                </div>
              </div>

              <div className="stepper-grid">
                {activeJob.steps.map((s) => (
                  <div key={s.step_name} className={`step-card ${s.status}`}>
                    <div className="step-title">{STEP_LABELS[s.step_name] ?? s.step_name}</div>
                    <div className="step-sub">
                      {s.status}
                      {s.duration_ms > 0 ? ` · ${(s.duration_ms / 1000).toFixed(1)}s` : ''}
                    </div>
                    {s.cost_cny > 0 && <div className="step-sub">¥{s.cost_cny.toFixed(4)}</div>}
                    {s.error_message && <div className="step-err">{s.error_message}</div>}
                    {(s.status === 'failed' || s.status === 'done') && activeJob.status !== 'running' && (
                      <button
                        type="button"
                        className="step-retry-btn"
                        onClick={() => handleRetryStep(s.step_name)}
                      >
                        从此步重跑
                      </button>
                    )}
                  </div>
                ))}
              </div>

              {logs.length > 0 && <div className="log-console">{logs.join('\n')}</div>}
            </section>
          )}

          {/* Minimal Collapsible Tick-Rail Side TOC — 1:1 Match with Nailong Share SideToc.astro */}
          {article && article.sections.length > 0 && (
            <nav className="side-toc" aria-label="章节目录" tabIndex={0}>
              <ol className="side-toc-list">
                {article.sections.map((sec) => (
                  <li key={sec.section_id}>
                    <a
                      href={`#${sec.section_id}`}
                      className="side-toc-link"
                      aria-current={activeTocId === sec.section_id ? 'location' : undefined}
                      title={sec.heading}
                      onClick={(e) => {
                        e.preventDefault();
                        document
                          .getElementById(sec.section_id)
                          ?.scrollIntoView({ behavior: 'smooth', block: 'start' });
                      }}
                    >
                      <span>{sec.heading}</span>
                    </a>
                  </li>
                ))}
              </ol>
            </nav>
          )}

          {/* WYSIWYG Editorial Article (Pure Reading Mode by default, toggle Review Mode on demand) */}
          {activeJob && article && (
            <article className="article-review" style={{ paddingTop: 4 }}>
              <div className="article-tags">
                <span className="article-tag-pill">
                  {MODE_LABELS[activeJob.mode] ?? '图文精读'}
                </span>
                {article.suggested_tags.map((tag) => (
                  <span key={tag} className="article-tag-pill">
                    {tag}
                  </span>
                ))}
              </div>

              <header className="article-header">
                <h1>{article.title}</h1>
                <p className="article-description">{article.description}</p>
                <div className="article-byline">
                  <strong>{article.meta.channel}</strong>
                  <span>·</span>
                  <span>{article.meta.publish_date}</span>
                  <span>·</span>
                  <span>{article.meta.duration_label}</span>
                  <a
                    className="source-pill"
                    href={article.meta.url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    原视频 ↗
                  </a>
                </div>
              </header>

              <div className="article-toolbar">
                <div className="article-toolbar-group">
                  {activeJob.pdf_url && (
                    <a
                      className="pill-primary"
                      href={activeJob.pdf_url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      下载 PDF ↗
                    </a>
                  )}
                  <button
                    type="button"
                    className="pill-secondary"
                    onClick={() => {
                      setPubErr(null);
                      setShowPublishPanel(true);
                      if (!pubSlug.trim() && activeJob) {
                        handleSuggestSlug(activeJob.id, false);
                      }
                    }}
                  >
                    发布到站点
                  </button>
                  <button type="button" className="pill-secondary" onClick={handleCopyMarkdown}>
                    {copiedMd ? '✓ 已复制 Markdown' : '复制 Markdown'}
                  </button>
                </div>

                <div className="article-toolbar-group">
                  {slots.length > 0 && (
                    <button
                      type="button"
                      className="pill-secondary"
                      style={
                        reviewMode
                          ? { borderColor: 'var(--ink)', background: 'var(--surface)' }
                          : undefined
                      }
                      onClick={() => setReviewMode((v) => !v)}
                    >
                      {reviewMode ? '退出审校' : '审校插图'}
                    </button>
                  )}
                  {activeJob.verify_report && (
                    <button
                      type="button"
                      className="pill-secondary"
                      onClick={() => setShowVerifyPanel(true)}
                    >
                      {activeJob.verify_report.passed ? '✓ 质检' : '⚠ 质检'}
                    </button>
                  )}
                  <button
                    type="button"
                    className="pill-secondary"
                    onClick={() => setShowPipelinePanel(true)}
                  >
                    重跑与详情
                  </button>
                </div>
              </div>

              {article.cover_url && (
                <div className="article-cover">
                  <img src={article.cover_url} alt={article.title} />
                </div>
              )}

              <div className="prose">
                {article.sections.map((sec) => {
                  const secSlots = sec.slots
                    .map((s) => slotMap.get(s.slot_id) ?? s)
                    .filter(Boolean);
                  const secDeepLink = buildTimestampUrl(
                    article.meta.url,
                    article.meta.platform,
                    sec.start_sec,
                  );

                  return (
                    <section key={sec.section_id} id={sec.section_id}>
                      <h2>{sec.heading}</h2>
                      <p className="source-note">
                        <a
                          className="timestamp-link"
                          href={secDeepLink}
                          target="_blank"
                          rel="noreferrer"
                          title="跳转到原视频对应时间点"
                        >
                          视频时间：{sec.time_range} ↗
                        </a>
                      </p>

                      {sec.paragraphs.map((para, pIdx) => (
                        <React.Fragment key={pIdx}>
                          <p>{renderInlineProse(para)}</p>

                          {pIdx === 0 &&
                            secSlots.map((slot) => {
                              const selectedCand = slot.candidates.find(
                                (c) => c.filename === slot.selected_filename,
                              );
                              const isPickerOpen = openPickerSlot === slot.slot_id;
                              const frameDeepLink = buildTimestampUrl(
                                article.meta.url,
                                article.meta.platform,
                                selectedCand?.frame_ts ?? slot.start_sec,
                              );

                              // Pure Reading Mode: completely hide VLM-skipped slots unless user enters Review Mode
                              if (!slot.included && !reviewMode && !isPickerOpen) {
                                return null;
                              }

                              if (!slot.included && !isPickerOpen) {
                                return (
                                  <div key={slot.slot_id} className="excluded-slot-banner">
                                    <span>
                                      已跳过配图 [{slot.slot_id}]（未编入 PDF
                                      {selectedCand && selectedCand.vlm_score > 0
                                        ? ` · VLM ${selectedCand.vlm_score.toFixed(1)}/10`
                                        : ''}
                                      {selectedCand?.vlm_reason
                                        ? `：${selectedCand.vlm_reason}`
                                        : ''}
                                      ）
                                    </span>
                                    <div className="figure-review-actions">
                                      <button
                                        type="button"
                                        className="figure-chip-btn"
                                        onClick={() => setOpenPickerSlot(slot.slot_id)}
                                      >
                                        预览候选帧
                                      </button>
                                      <button
                                        type="button"
                                        className="figure-chip-btn"
                                        onClick={() =>
                                          updateSlotLocal(slot.slot_id, { included: true })
                                        }
                                      >
                                        恢复此图
                                      </button>
                                    </div>
                                  </div>
                                );
                              }

                              return (
                                <figure key={slot.slot_id} className="prose-figure">
                                  <div className="prose-figure-wrap">
                                    {selectedCand && (
                                      <img
                                        className="prose-figure-img"
                                        src={selectedCand.image_url}
                                        alt={slot.caption}
                                      />
                                    )}
                                    {!reviewMode && !isPickerOpen && (
                                      <button
                                        type="button"
                                        className="figure-hover-pill"
                                        onClick={() => {
                                          setReviewMode(true);
                                          setOpenPickerSlot(slot.slot_id);
                                        }}
                                      >
                                        换帧 / 编辑
                                      </button>
                                    )}
                                  </div>

                                  {reviewMode || isPickerOpen ? (
                                    <>
                                      <textarea
                                        className="prose-caption-input"
                                        rows={2}
                                        value={slot.caption}
                                        onChange={(e) =>
                                          updateSlotLocal(slot.slot_id, { caption: e.target.value })
                                        }
                                        title="点击可直接修改图注"
                                      />
                                      <div className="figure-review-bar">
                                        <span>
                                          {!slot.included ? '【当前未编入 PDF】' : ''}
                                          <a
                                            className="timestamp-link"
                                            href={frameDeepLink}
                                            target="_blank"
                                            rel="noreferrer"
                                          >
                                            源帧 {selectedCand?.frame_label ?? '-'} ↗
                                          </a>
                                          {selectedCand && selectedCand.vlm_score > 0
                                            ? ` · VLM ${selectedCand.vlm_score.toFixed(1)}/10`
                                            : ''}
                                          {selectedCand?.vlm_reason
                                            ? `（${selectedCand.vlm_reason}）`
                                            : ''}
                                        </span>
                                        <div className="figure-review-actions">
                                          <button
                                            type="button"
                                            className="figure-chip-btn"
                                            onClick={() =>
                                              setOpenPickerSlot(isPickerOpen ? null : slot.slot_id)
                                            }
                                          >
                                            {isPickerOpen
                                              ? '收起候选帧'
                                              : `换帧 (${slot.candidates.length}张)`}
                                          </button>
                                          <button
                                            type="button"
                                            className="figure-chip-btn"
                                            onClick={() =>
                                              updateSlotLocal(slot.slot_id, {
                                                included: !slot.included,
                                              })
                                            }
                                          >
                                            {slot.included ? '移除此图' : '恢复此图'}
                                          </button>
                                        </div>
                                      </div>
                                    </>
                                  ) : (
                                    <figcaption className="prose-caption-static">
                                      {slot.caption}{' '}
                                      <a
                                        className="timestamp-link"
                                        href={frameDeepLink}
                                        target="_blank"
                                        rel="noreferrer"
                                        title="跳转到该帧对应的原视频时间"
                                      >
                                        [{selectedCand?.frame_label ?? '-'} ↗]
                                      </a>
                                    </figcaption>
                                  )}

                                  {isPickerOpen && (
                                    <div className="cand-strip">
                                      {slot.candidates.map((cand) => (
                                        <button
                                          key={cand.filename}
                                          type="button"
                                          className={`cand-btn ${cand.filename === slot.selected_filename ? 'active' : ''} ${cand.rejected ? 'rejected' : ''}`}
                                          onClick={() =>
                                            updateSlotLocal(slot.slot_id, {
                                              selected_filename: cand.filename,
                                              included: true,
                                            })
                                          }
                                        >
                                          <img src={cand.image_url} alt={cand.frame_label} />
                                          <div style={{ marginTop: 3 }}>
                                            {cand.frame_label}
                                            {cand.vlm_score > 0 ? ` · ${cand.vlm_score.toFixed(1)}` : ''}
                                            {cand.filename === slot.vlm_recommended_filename
                                              ? ' ★'
                                              : cand.rejected
                                                ? ' ✕'
                                                : ''}
                                          </div>
                                        </button>
                                      ))}
                                    </div>
                                  )}
                                </figure>
                              );
                            })}
                        </React.Fragment>
                      ))}

                      {sec.editor_notes.map((note, nIdx) => (
                        <blockquote key={nIdx}>
                          <strong>
                            {activeJob.mode === 'structured_notes' ? '核心要点：' : '编者注：'}
                          </strong>
                          {renderInlineProse(note)}
                        </blockquote>
                      ))}
                    </section>
                  );
                })}
              </div>

              {(hasUnsavedFrameEdits || activeJob.status === 'waiting_review') && (
                <div className="sticky-recompile-bar">
                  <span>已调整文章插图或图注，重新编译即可同步更新 PDF 与发布资源。</span>
                  <button
                    type="button"
                    className="pill-primary"
                    disabled={confirming || activeJob.status === 'running'}
                    onClick={handleConfirmReview}
                  >
                    {confirming ? '重新编译中…' : '应用修改并重编译 PDF'}
                  </button>
                </div>
              )}
            </article>
          )}
        </main>
      )}

      {settingsOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          onClick={(e) => {
            if (e.target === e.currentTarget) setSettingsOpen(false);
          }}
        >
          <form className="settings-shell" onSubmit={handleSaveSettings}>
            <aside className="settings-sidebar" aria-label="设置分类">
              <div className="settings-sidebar-title">设置</div>
              <button
                type="button"
                className={`settings-nav-btn ${settingsTab === 'models' ? 'active' : ''}`}
                onClick={() => setSettingsTab('models')}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                  <path d="M12 2L2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5" />
                </svg>
                <span>模型服务</span>
              </button>
              <button
                type="button"
                className={`settings-nav-btn ${settingsTab === 'sources' ? 'active' : ''}`}
                onClick={() => setSettingsTab('sources')}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                  <rect x="2" y="4" width="20" height="16" rx="2" />
                  <path d="M10 9l5 3-5 3V9z" />
                </svg>
                <span>平台与字幕</span>
              </button>
              <button
                type="button"
                className={`settings-nav-btn ${settingsTab === 'publish' ? 'active' : ''}`}
                onClick={() => setSettingsTab('publish')}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                  <path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M16 6l-4-4-4 4M12 2v13" />
                </svg>
                <span>站点发布</span>
              </button>
              <button
                type="button"
                className={`settings-nav-btn ${settingsTab === 'env' ? 'active' : ''}`}
                onClick={() => {
                  refreshHealth();
                  setSettingsTab('env');
                }}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                  <path d="M22 12h-4l-3 9L9 3l-3 9H2" />
                </svg>
                <span>环境诊断</span>
              </button>
            </aside>

            <div className="settings-content-col">
              <header className="settings-pane-header">
                <div>
                  <h2>
                    {settingsTab === 'models' && '模型服务（BYOK）'}
                    {settingsTab === 'sources' && '平台与字幕提取'}
                    {settingsTab === 'publish' && '站点发布目标'}
                    {settingsTab === 'env' && '本机工具链诊断'}
                  </h2>
                  <p>
                    {settingsTab === 'models' && '选好厂商并填入 1 个 API Key 即可全自动跑通，仅保存在本机。'}
                    {settingsTab === 'sources' && '默认零登录云端 ASR 即可解析视频，Cookie 仅为可选加速项。'}
                    {settingsTab === 'publish' && '一体化仓库默认自动识别当前目录，无需手动配置路径。'}
                    {settingsTab === 'env' && '检查 yt-dlp、ffmpeg、XeLaTeX 与 API 连通状态。'}
                  </p>
                </div>
                <button
                  type="button"
                  className="icon-button"
                  onClick={() => setSettingsOpen(false)}
                  aria-label="关闭设置"
                >
                  ✕
                </button>
              </header>

              <div className="settings-pane-body">
                {settingsTab === 'models' && (
                  <>
                    <div className="modal-field">
                      <label>服务商预设</label>
                      <div className="preset-grid">
                        <button
                          type="button"
                          className={`preset-btn ${activePreset === 'dashscope' ? 'active' : ''}`}
                          onClick={() => applyProviderPreset('dashscope')}
                        >
                          <div className="preset-title">阿里云百炼 ★</div>
                          <div className="preset-sub">千问全套 + 云端 ASR</div>
                        </button>
                        <button
                          type="button"
                          className={`preset-btn ${activePreset === 'openai' ? 'active' : ''}`}
                          onClick={() => applyProviderPreset('openai')}
                        >
                          <div className="preset-title">OpenAI 官方</div>
                          <div className="preset-sub">gpt-4o-mini 标准接口</div>
                        </button>
                        <button
                          type="button"
                          className={`preset-btn ${activePreset === 'custom' ? 'active' : ''}`}
                          onClick={() => applyProviderPreset('custom')}
                        >
                          <div className="preset-title">自定义兼容</div>
                          <div className="preset-sub">OpenRouter / 硅基 / 本地</div>
                        </button>
                      </div>
                      {activePreset === 'custom' && (
                        <div className="custom-endpoint-chips">
                          <span className="custom-chip-label">快捷填充：</span>
                          <button
                            type="button"
                            className="custom-chip-btn"
                            onClick={() =>
                              applyCustomEndpointTemplate(
                                'https://openrouter.ai/api/v1',
                                'google/gemini-2.5-flash',
                                'google/gemini-2.5-flash',
                                'whisper-1',
                              )
                            }
                          >
                            OpenRouter
                          </button>
                          <button
                            type="button"
                            className="custom-chip-btn"
                            onClick={() =>
                              applyCustomEndpointTemplate(
                                'https://api.siliconflow.cn/v1',
                                'Qwen/Qwen2.5-72B-Instruct',
                                'Qwen/Qwen2.5-VL-72B-Instruct',
                                'FunAudioLLM/SenseVoiceSmall',
                              )
                            }
                          >
                            硅基流动
                          </button>
                          <button
                            type="button"
                            className="custom-chip-btn"
                            onClick={() =>
                              applyCustomEndpointTemplate(
                                'https://api.deepseek.com/v1',
                                'deepseek-chat',
                                'qwen3-vl-plus',
                                'qwen3-asr-flash',
                              )
                            }
                          >
                            DeepSeek
                          </button>
                          <button
                            type="button"
                            className="custom-chip-btn"
                            onClick={() =>
                              applyCustomEndpointTemplate(
                                'http://127.0.0.1:11434/v1',
                                'qwen2.5:14b',
                                'qwen2.5vl:7b',
                                'whisper-1',
                              )
                            }
                          >
                            本地 Ollama
                          </button>
                        </div>
                      )}
                    </div>

                    <div className="modal-field">
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                        <label style={{ margin: 0 }}>API Key</label>
                        {activePreset === 'dashscope' && (
                          <a
                            href="https://bailian.console.aliyun.com/?apiKey=1#/api-key"
                            target="_blank"
                            rel="noreferrer"
                            style={{ fontSize: 12, color: 'var(--accent)' }}
                          >
                            获取百炼 Key ↗
                          </a>
                        )}
                      </div>
                      <div style={{ display: 'flex', gap: 8 }}>
                        <input
                          className="field-input"
                          type="password"
                          placeholder={publicSettings?.api_key_configured ? '已配置（留空保持不变）' : '粘贴 sk-...'}
                          value={settingsForm.api_key}
                          onChange={(e) => {
                            setTestResult(null);
                            setSettingsForm({ ...settingsForm, api_key: e.target.value });
                          }}
                        />
                        <button
                          type="button"
                          className="pill-secondary"
                          style={{ height: 38, flexShrink: 0 }}
                          disabled={testingConn}
                          onClick={handleTestConnection}
                        >
                          {testingConn ? '检测中…' : '测试连接'}
                        </button>
                      </div>
                      {testResult && (
                        <div className={`test-result ${testResult.ok ? 'ok' : 'err'}`}>
                          {testResult.ok ? '✓ ' : '✕ '}
                          {testResult.message}
                        </div>
                      )}
                    </div>

                    <div className="settings-group" style={{ marginTop: 16 }}>
                      <div className="settings-row">
                        <div>
                          <div className="settings-row-label">Base URL</div>
                          <div className="settings-row-sub">任意 OpenAI 兼容接口地址（如 .../v1）</div>
                        </div>
                        <input
                          ref={baseUrlInputRef}
                          className="settings-inline-input"
                          placeholder="https://your-gateway/v1"
                          value={settingsForm.base_url}
                          onChange={(e) => {
                            const nextUrl = e.target.value;
                            setSettingsForm({ ...settingsForm, base_url: nextUrl });
                            setProviderPreset(inferPresetFromUrl(nextUrl));
                          }}
                        />
                      </div>
                      <div className="settings-row">
                        <div>
                          <div className="settings-row-label">精读文本模型</div>
                          <div className="settings-row-sub">负责正文整理与全文简介</div>
                        </div>
                        <input
                          className="settings-inline-input"
                          value={settingsForm.text_model}
                          onChange={(e) => setSettingsForm({ ...settingsForm, text_model: e.target.value })}
                        />
                      </div>
                      <div className="settings-row">
                        <div>
                          <div className="settings-row-label">VLM 视觉审帧模型</div>
                          <div className="settings-row-sub">负责画面评分、剔除模糊帧</div>
                        </div>
                        <input
                          className="settings-inline-input"
                          value={settingsForm.vision_model}
                          onChange={(e) => setSettingsForm({ ...settingsForm, vision_model: e.target.value })}
                        />
                      </div>
                      <div className="settings-row">
                        <div>
                          <div className="settings-row-label">云端语音识别模型</div>
                          <div className="settings-row-sub">无 CC 字幕时自动 60s 切片转写</div>
                        </div>
                        <input
                          className="settings-inline-input"
                          value={settingsForm.asr_model}
                          onChange={(e) => setSettingsForm({ ...settingsForm, asr_model: e.target.value })}
                        />
                      </div>
                    </div>
                  </>
                )}

                {settingsTab === 'sources' && (
                  <div className="settings-group">
                    <div className="settings-row">
                      <div>
                        <div className="settings-row-label">读取本机浏览器登录态</div>
                        <div className="settings-row-sub">可选：开启后可优先免费拉取 B 站 AI 字幕</div>
                      </div>
                      <select
                        className="settings-inline-input"
                        value={settingsForm.cookies_from_browser}
                        onChange={(e) =>
                          setSettingsForm({ ...settingsForm, cookies_from_browser: e.target.value })
                        }
                      >
                        <option value="">关闭（推荐 · 零登录模式）</option>
                        <option value="edge">Microsoft Edge</option>
                        <option value="chrome">Google Chrome</option>
                        <option value="firefox">Firefox</option>
                      </select>
                    </div>
                    <div className="settings-row">
                      <div>
                        <div className="settings-row-label">手动粘贴 B 站 Cookie</div>
                        <div className="settings-row-sub">支持直接粘贴 SESSDATA 或完整 Cookie 字符串</div>
                      </div>
                      <input
                        className="settings-inline-input"
                        type="password"
                        placeholder="留空则使用零登录模式"
                        value={settingsForm.bilibili_cookie}
                        onChange={(e) =>
                          setSettingsForm({ ...settingsForm, bilibili_cookie: e.target.value })
                        }
                      />
                    </div>
                  </div>
                )}

                {settingsTab === 'publish' && (
                  <>
                    <div className="modal-field">
                      <label>发布目标类型</label>
                      <div className="preset-grid two-col">
                        <button
                          type="button"
                          className={`preset-btn ${settingsForm.publish_mode === 'nailong_share' ? 'active' : ''}`}
                          onClick={() =>
                            setSettingsForm({ ...settingsForm, publish_mode: 'nailong_share' })
                          }
                        >
                          <div className="preset-title">Nailong Share 站点</div>
                          <div className="preset-sub">写入 Astro 仓库 + 自动重建 MCP 索引</div>
                        </button>
                        <button
                          type="button"
                          className={`preset-btn ${settingsForm.publish_mode === 'custom_markdown' ? 'active' : ''}`}
                          onClick={() =>
                            setSettingsForm({ ...settingsForm, publish_mode: 'custom_markdown' })
                          }
                        >
                          <div className="preset-title">自定义 Markdown 目录</div>
                          <div className="preset-sub">导出至 Obsidian / Hexo / 任意博客目录</div>
                        </button>
                      </div>
                    </div>

                    <div className="settings-group" style={{ marginTop: 14 }}>
                      <div className="settings-row">
                        <div>
                          <div className="settings-row-label">站点名称</div>
                          <div className="settings-row-sub">显示在顶栏外链按钮上的名称</div>
                        </div>
                        <input
                          className="settings-inline-input"
                          placeholder="我的精读站"
                          value={settingsForm.site_name}
                          onChange={(e) =>
                            setSettingsForm({ ...settingsForm, site_name: e.target.value })
                          }
                        />
                      </div>
                      <div className="settings-row">
                        <div>
                          <div className="settings-row-label">线上站点地址（URL）</div>
                          <div className="settings-row-sub">Fork 部署至 Vercel 后改为你的域名；留空则隐藏外链</div>
                        </div>
                        <input
                          className="settings-inline-input"
                          placeholder="https://your-notes.vercel.app"
                          value={settingsForm.site_url}
                          onChange={(e) =>
                            setSettingsForm({ ...settingsForm, site_url: e.target.value })
                          }
                        />
                      </div>
                      <div className="settings-row">
                        <div style={{ minWidth: 0 }}>
                          <div className="settings-row-label">
                            {settingsForm.publish_mode === 'custom_markdown'
                              ? '本地导出根目录'
                              : '本地站点仓库目录'}
                          </div>
                          <div className="settings-row-sub">
                            {settingsForm.publish_mode === 'custom_markdown'
                              ? '如 Obsidian Vault 或任意博客根目录（不存在时发布会自动创建）'
                              : '默认指向当前仓库根目录，也可指向本机其它 Fork 目录'}
                          </div>
                          {publicSettings?.default_repo_dir &&
                            settingsForm.nailong_share_dir !== publicSettings.default_repo_dir && (
                              <button
                                type="button"
                                className="custom-chip-btn"
                                style={{ marginTop: 6 }}
                                onClick={() =>
                                  setSettingsForm({
                                    ...settingsForm,
                                    nailong_share_dir: publicSettings.default_repo_dir,
                                  })
                                }
                              >
                                恢复当前仓库目录
                              </button>
                            )}
                        </div>
                        <input
                          className="settings-inline-input"
                          placeholder="D:\path\to\your-site"
                          value={settingsForm.nailong_share_dir}
                          onChange={(e) =>
                            setSettingsForm({ ...settingsForm, nailong_share_dir: e.target.value })
                          }
                        />
                      </div>
                      {settingsForm.publish_mode === 'custom_markdown' && (
                        <>
                          <div className="settings-row">
                            <div>
                              <div className="settings-row-label">文章子目录</div>
                              <div className="settings-row-sub">Markdown 笔记写入的相对子路径</div>
                            </div>
                            <input
                              className="settings-inline-input"
                              value={settingsForm.custom_notes_subdir}
                              onChange={(e) =>
                                setSettingsForm({
                                  ...settingsForm,
                                  custom_notes_subdir: e.target.value,
                                })
                              }
                            />
                          </div>
                          <div className="settings-row">
                            <div>
                              <div className="settings-row-label">媒体与 PDF 子目录</div>
                              <div className="settings-row-sub">封面、插图与 PDF 写入的相对子路径</div>
                            </div>
                            <input
                              className="settings-inline-input"
                              value={settingsForm.custom_media_subdir}
                              onChange={(e) =>
                                setSettingsForm({
                                  ...settingsForm,
                                  custom_media_subdir: e.target.value,
                                })
                              }
                            />
                          </div>
                        </>
                      )}
                    </div>
                  </>
                )}

                {settingsTab === 'env' && health && (
                  <>
                    <div className="env-toolbar">
                      <span className="settings-row-sub" style={{ margin: 0 }}>
                        首次拉取仓库可运行 <code>.\studio\start.ps1</code>（Win）或{' '}
                        <code>./studio/start.sh</code>（Mac/Linux）一键引导安装
                      </span>
                      <button
                        type="button"
                        className="custom-chip-btn"
                        onClick={() => refreshHealth()}
                      >
                        重新检测
                      </button>
                    </div>
                    <div className="settings-group">
                      {Object.entries(health.toolchain).map(([name, info]) => {
                        const isCliTool = ['yt-dlp', 'ffmpeg', 'xelatex', 'node'].includes(name);
                        const isBusy = installingTool === name;
                        return (
                          <div key={name} className="settings-row env-row">
                            <div style={{ minWidth: 0, flex: 1 }}>
                              <div className="env-title-line">
                                <span className="settings-row-label">{name}</span>
                                <span className={`status-chip ${info.available ? 'ok' : 'err'}`}>
                                  <span className="dot" />
                                  {info.available ? '就绪' : '缺失'}
                                </span>
                              </div>
                              {info.purpose && <div className="settings-row-sub">{info.purpose}</div>}
                              {info.version && <div className="env-diag-path">{info.version}</div>}
                              {!info.version && info.path && (
                                <div className="env-diag-path">{info.path}</div>
                              )}
                            </div>
                            {isCliTool && (
                              <div className="env-actions">
                                {(!info.available || name === 'yt-dlp') && info.can_auto_install && (
                                  <button
                                    type="button"
                                    className={`card-btn ${!info.available ? 'primary' : ''}`}
                                    disabled={installingTool !== null}
                                    onClick={() => handleInstallTool(name)}
                                  >
                                    {isBusy
                                      ? '安装中…'
                                      : !info.available
                                        ? '一键安装'
                                        : '更新版本'}
                                  </button>
                                )}
                                {info.install_hint && (
                                  <button
                                    type="button"
                                    className="card-btn"
                                    title={info.install_hint}
                                    onClick={() => handleCopyInstallHint(name, info.install_hint!)}
                                  >
                                    {copiedHintTool === name ? '已复制命令' : '复制命令'}
                                  </button>
                                )}
                                {!info.available && info.download_url && (
                                  <a
                                    className="card-btn"
                                    href={info.download_url}
                                    target="_blank"
                                    rel="noreferrer"
                                  >
                                    官网 ↗
                                  </a>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                    {installFeedback && (
                      <div className={`test-result ${installFeedback.ok ? 'ok' : 'err'}`}>
                        <div>
                          {installFeedback.ok ? '✓ ' : '✕ '}
                          <strong>{installFeedback.tool}</strong>：{installFeedback.message}
                        </div>
                        {installFeedback.log_tail && (
                          <pre className="env-install-log">{installFeedback.log_tail}</pre>
                        )}
                      </div>
                    )}
                  </>
                )}
              </div>

              <footer className="settings-pane-footer">
                <span style={{ fontSize: 12, color: 'var(--faint)' }}>
                  保存至本机 studio/workspace/settings.json
                </span>
                <div style={{ display: 'flex', gap: 10 }}>
                  <button
                    type="button"
                    className="pill-secondary"
                    onClick={() => setSettingsOpen(false)}
                  >
                    取消
                  </button>
                  <button type="submit" className="pill-primary" disabled={savingSettings}>
                    {savingSettings ? '保存中…' : '保存更改'}
                  </button>
                </div>
              </footer>
            </div>
          </form>
        </div>
      )}

      {showPipelinePanel && activeJob && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="流水线状态与断点重跑"
          onClick={(e) => {
            if (e.target === e.currentTarget) setShowPipelinePanel(false);
          }}
        >
          <div className="studio-modal wide">
            <header className="settings-pane-header">
              <div>
                <h2>流水线状态与断点重跑</h2>
                <p>
                  {(activeJob.total_prompt_tokens + activeJob.total_completion_tokens).toLocaleString()} tokens
                  {' · '}预估费用 ¥{activeJob.total_cost_cny.toFixed(4)}
                  {' · '}点击任意步骤可从该检查点重跑，不重复消耗前置步骤 Token
                </p>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                <span className={`status-chip ${(STATUS_BADGE[activeJob.status] ?? {}).cls ?? ''}`}>
                  <span className="dot" />
                  {(STATUS_BADGE[activeJob.status] ?? { label: activeJob.status }).label}
                </span>
                <button
                  type="button"
                  className="icon-button"
                  onClick={() => setShowPipelinePanel(false)}
                  aria-label="关闭弹窗"
                >
                  ✕
                </button>
              </div>
            </header>

            <div className="studio-modal-body">
              <div className="stepper-grid">
                {activeJob.steps.map((s) => (
                  <div key={s.step_name} className={`step-card ${s.status}`}>
                    <div className="step-title">{STEP_LABELS[s.step_name] ?? s.step_name}</div>
                    <div className="step-sub">
                      {s.status}
                      {s.duration_ms > 0 ? ` · ${(s.duration_ms / 1000).toFixed(1)}s` : ''}
                    </div>
                    {s.cost_cny > 0 && <div className="step-sub">¥{s.cost_cny.toFixed(4)}</div>}
                    {s.error_message && <div className="step-err">{s.error_message}</div>}
                    {(s.status === 'failed' || s.status === 'done') && activeJob.status !== 'running' && (
                      <button
                        type="button"
                        className="step-retry-btn"
                        onClick={() => handleRetryStep(s.step_name)}
                      >
                        从此步重跑
                      </button>
                    )}
                  </div>
                ))}
              </div>

              <div className="modal-field" style={{ marginTop: 18 }}>
                <label>实时执行日志</label>
                <div className="log-console">
                  {logs.length > 0 ? logs.join('\n') : '暂无本轮实时日志；触发重跑或断点续跑后会在此实时滚动输出。'}
                </div>
              </div>
            </div>

            <footer className="settings-pane-footer">
              <span style={{ fontSize: 12, color: 'var(--faint)' }}>
                任务 ID：{activeJob.id} · 按 Esc 或点击空白处可随时关闭（后台继续执行）
              </span>
              <div style={{ display: 'flex', gap: 10 }}>
                {(activeJob.status === 'running' || activeJob.status === 'pending') && (
                  <button
                    type="button"
                    className="pill-secondary"
                    onClick={() => handleCancelJob(activeJob.id)}
                  >
                    取消任务
                  </button>
                )}
                {activeJob.status === 'failed' && (
                  <button
                    type="button"
                    className="pill-primary"
                    onClick={() => handleResumeJob(activeJob.id)}
                  >
                    断点续跑
                  </button>
                )}
                <button
                  type="button"
                  className="pill-secondary"
                  onClick={() => setShowPipelinePanel(false)}
                >
                  关闭
                </button>
              </div>
            </footer>
          </div>
        </div>
      )}

      {showPublishPanel && activeJob && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="发布到站点"
          onClick={(e) => {
            if (e.target === e.currentTarget) setShowPublishPanel(false);
          }}
        >
          <form className="studio-modal" onSubmit={handlePublish}>
            <header className="settings-pane-header">
              <div>
                <h2>
                  {publicSettings?.publish_mode === 'custom_markdown'
                    ? '导出至自定义 Markdown 目录'
                    : `发布至 ${publicSettings?.site_name || 'Nailong Share'}`}
                </h2>
                <p>
                  目标目录：{publicSettings?.nailong_share_dir || '未配置（请前往设置 → 站点发布）'}
                </p>
              </div>
              <button
                type="button"
                className="icon-button"
                onClick={() => setShowPublishPanel(false)}
                aria-label="关闭弹窗"
              >
                ✕
              </button>
            </header>

            <div className="studio-modal-body">
              <div className="modal-field">
                <label>文章路径标识（Slug）</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input
                    className="field-input"
                    placeholder={
                      suggestingSlug
                        ? '正在由模型根据标题自动生成英文路径…'
                        : '小写英文与短横线，如 cs-career-map'
                    }
                    value={pubSlug}
                    onChange={(e) => {
                      setPubErr(null);
                      setPubSlug(e.target.value);
                    }}
                    required
                  />
                  <button
                    type="button"
                    className="pill-secondary"
                    style={{ height: 38, flexShrink: 0 }}
                    disabled={suggestingSlug || !activeJob}
                    onClick={() => activeJob && handleSuggestSlug(activeJob.id, true)}
                    title="由模型根据标题与简介自动生成英文路径"
                  >
                    {suggestingSlug ? '生成中…' : 'AI 生成'}
                  </button>
                </div>
                {publicSettings?.publish_mode !== 'custom_markdown' &&
                  publicSettings?.site_url &&
                  normalizeSlugInput(pubSlug) && (
                    <div className="publish-url-preview">
                      线上预览地址：{publicSettings.site_url.replace(/\/+$/, '')}/read/
                      {normalizeSlugInput(pubSlug)}/
                    </div>
                  )}
              </div>

              <div className="modal-field">
                <label>主题标签（逗号分隔）</label>
                <input
                  className="field-input"
                  placeholder="如：软件工厂, AI工程化, Agent架构"
                  value={pubTags}
                  onChange={(e) => setPubTags(e.target.value)}
                />
              </div>

              <div className="modal-field">
                <label>全文导读简介（展示在首页卡片与 MCP 检索摘要中）</label>
                <textarea
                  className="field-textarea"
                  rows={3}
                  placeholder="一句话概括核心观点与价值"
                  value={pubDesc}
                  onChange={(e) => setPubDesc(e.target.value)}
                  required
                />
              </div>

              {publicSettings?.publish_mode !== 'custom_markdown' && (
                <div className="modal-field">
                  <label
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 8,
                      fontSize: 13,
                      fontWeight: 500,
                      color: 'var(--ink)',
                      cursor: 'pointer',
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={pubAutoPush}
                      onChange={(e) => setPubAutoPush(e.target.checked)}
                    />
                    <span>
                      自动执行 <code>git commit &amp; push</code>，直接触发线上 Vercel 部署与 Remote MCP 更新
                    </span>
                  </label>
                </div>
              )}

              {pubMsg && (
                <div className="test-result ok" style={{ marginTop: 14 }}>
                  <div>✓ {pubMsg}</div>
                  {pubLiveUrl && (
                    <div style={{ marginTop: 8 }}>
                      <a
                        href={pubLiveUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="card-btn primary"
                      >
                        打开线上文章 ↗
                      </a>
                    </div>
                  )}
                </div>
              )}
              {pubErr && (
                <div className="test-result err" style={{ marginTop: 14 }}>
                  ✕ {pubErr}
                </div>
              )}
            </div>

            <footer className="settings-pane-footer">
              <button
                type="button"
                className="text-toggle-btn"
                onClick={() => {
                  setShowPublishPanel(false);
                  setSettingsTab('publish');
                  setSettingsOpen(true);
                }}
              >
                修改站点发布配置 →
              </button>
              <div style={{ display: 'flex', gap: 10 }}>
                <button
                  type="button"
                  className="pill-secondary"
                  onClick={() => setShowPublishPanel(false)}
                >
                  关闭
                </button>
                <button className="pill-primary" type="submit" disabled={publishing}>
                  {publishing
                    ? pubAutoPush && publicSettings?.publish_mode !== 'custom_markdown'
                      ? '写入索引并推送中…'
                      : '写入资源中…'
                    : publicSettings?.publish_mode === 'custom_markdown'
                      ? '导出至自定义目录'
                      : pubAutoPush
                        ? '一键发布并推送至线上站点'
                        : '仅写入本地仓库并刷新 MCP'}
                </button>
              </div>
            </footer>
          </form>
        </div>
      )}

      {showVerifyPanel && activeJob?.verify_report && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Verify 自动化质检报告"
          onClick={(e) => {
            if (e.target === e.currentTarget) setShowVerifyPanel(false);
          }}
        >
          <div className="studio-modal">
            <header className="settings-pane-header">
              <div>
                <h2>Verify 自动化质检报告</h2>
                <p>
                  时间轴覆盖 {activeJob.verify_report.transcript_coverage_pct}% · PDF{' '}
                  {activeJob.verify_report.pdf_pages} 页 · 配图{' '}
                  {activeJob.verify_report.final_figures_included}/
                  {activeJob.verify_report.total_figures_requested} 张
                </p>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                <span className={`status-chip ${activeJob.verify_report.passed ? 'ok' : 'warn'}`}>
                  <span className="dot" />
                  {activeJob.verify_report.passed ? '全部通过' : '存在告警'}
                </span>
                <button
                  type="button"
                  className="icon-button"
                  onClick={() => setShowVerifyPanel(false)}
                  aria-label="关闭弹窗"
                >
                  ✕
                </button>
              </div>
            </header>

            <div className="studio-modal-body">
              <div className="verify-list">
                {activeJob.verify_report.checks.map((c) => (
                  <div key={c.name} className="verify-item">
                    <strong>
                      {c.passed ? '✓ ' : '⚠ '}
                      {c.name}
                    </strong>
                    <span>{c.detail}</span>
                  </div>
                ))}
              </div>
            </div>

            <footer className="settings-pane-footer">
              <span style={{ fontSize: 12, color: 'var(--faint)' }}>
                若存在语言漂移或过度压缩告警，可通过「重跑与详情」单步重跑高保真成稿
              </span>
              <button
                type="button"
                className="pill-secondary"
                onClick={() => setShowVerifyPanel(false)}
              >
                关闭
              </button>
            </footer>
          </div>
        </div>
      )}
    </div>
  );
}
