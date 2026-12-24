export type JobStatus =
  | 'pending'
  | 'running'
  | 'waiting_review'
  | 'ready'
  | 'published'
  | 'failed';

export interface StepRunRecord {
  step_name: string;
  status: string;
  duration_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_cny: number;
  artifact_path: string | null;
  error_message: string | null;
  updated_at: string;
}

export interface VerifyCheckItem {
  name: string;
  passed: boolean;
  detail: string;
}

export interface VerifyReport {
  passed: boolean;
  transcript_coverage_pct: number;
  total_figures_requested: number;
  total_candidates_extracted: number;
  vlm_rejected_candidates: number;
  human_overridden_slots: number;
  final_figures_included: number;
  pdf_pages: number;
  empty_pdf_pages: number;
  checks: VerifyCheckItem[];
}

export interface JobDetail {
  id: string;
  url: string;
  platform: string;
  mode: 'illustrated_transcript' | 'structured_notes' | string;
  title: string;
  description: string;
  channel: string;
  publish_date: string;
  duration_label: string;
  tags: string[];
  cover_url: string | null;
  status: JobStatus;
  current_step: string | null;
  pause_for_review: boolean;
  max_figures: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_cost_cny: number;
  pdf_url: string | null;
  markdown_url: string | null;
  published_slug: string | null;
  verify_report: VerifyReport | null;
  steps: StepRunRecord[];
  created_at: string;
  updated_at: string;
}

export interface FrameCandidate {
  frame_ts: number;
  frame_label: string;
  filename: string;
  image_url: string;
  width: number;
  height: number;
  vlm_score: number;
  vlm_reason: string;
  rejected: boolean;
}

export interface FrameSlot {
  slot_id: string;
  section_id: string;
  section_heading: string;
  time_range: string;
  start_sec: number;
  end_sec: number;
  excerpt: string;
  caption: string;
  included: boolean;
  selected_filename: string | null;
  vlm_recommended_filename: string | null;
  candidates: FrameCandidate[];
}

export interface ToolchainEntry {
  available: boolean;
  path?: string | null;
  version?: string | null;
  purpose?: string;
  can_auto_install?: boolean;
  install_hint?: string;
  download_url?: string;
  base_url?: string;
  text_model?: string;
  vision_model?: string;
  asr_model?: string;
  publish_mode?: string;
  is_astro_repo?: boolean;
  site_name?: string;
  site_url?: string;
}

export interface HealthPayload {
  status: string;
  supported_platforms: string[];
  toolchain: Record<string, ToolchainEntry>;
}

export interface PublicSettings {
  api_key_configured: boolean;
  api_key_masked: string;
  base_url: string;
  text_model: string;
  vision_model: string;
  asr_model: string;
  nailong_share_dir: string;
  default_repo_dir: string;
  site_name: string;
  site_url: string;
  publish_mode: 'nailong_share' | 'custom_markdown' | string;
  custom_notes_subdir: string;
  custom_media_subdir: string;
  cookies_from_browser: string;
  bilibili_cookie_configured: boolean;
}

export interface ArticleSection {
  section_id: string;
  heading: string;
  start_sec: number;
  end_sec: number;
  time_range: string;
  paragraphs: string[];
  editor_notes: string[];
  slots: FrameSlot[];
}

export interface ArticlePayload {
  meta: {
    platform: string;
    source_id: string;
    url: string;
    title: string;
    channel: string;
    publish_date: string;
    duration_sec: number;
    duration_label: string;
  };
  cover_url: string | null;
  title: string;
  description: string;
  suggested_slug?: string;
  suggested_tags: string[];
  sections: ArticleSection[];
}
