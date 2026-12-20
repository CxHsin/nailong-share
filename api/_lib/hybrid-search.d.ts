import type { IndexedNote, QuantizedVector } from '../_generated/notes-index.js';

export const DEFAULT_EMBEDDING_BASE_URL: string;
export const DEFAULT_EMBEDDING_MODEL: string;
export const DEFAULT_EMBEDDING_DIMENSIONS: number;
export const DEFAULT_EMBEDDING_BATCH_SIZE: number;

export interface EmbeddingConfig {
  apiKey: string;
  baseUrl: string;
  model: string;
  dimensions: number;
}

export interface EmbeddingMeta {
  model: string | null;
  dimensions: number;
  indexed_sections: number;
  total_sections: number;
}

export interface ScoreBreakdown {
  rrf_score: number | null;
  bm25_score: number | null;
  bm25_rank: number | null;
  vector_score: number | null;
  vector_rank: number | null;
}

export interface SearchHit {
  note_slug: string;
  note_title: string;
  tags: string[];
  section_index: number;
  heading: string;
  timestamp_range: string;
  snippet: string;
  source_url: string;
  page_url: string;
  pdf_url: string;
  score_breakdown: ScoreBreakdown;
}

export interface SearchResult {
  search_mode: 'hybrid_rrf' | 'bm25' | 'bm25_fallback' | 'legacy_substring';
  embedding_model: string | null;
  fallback_reason?: string;
  total_hits: number;
  hits: SearchHit[];
}

export interface SearchOptions {
  query: string;
  tag?: string;
  limit?: number;
  mode?: 'auto' | 'hybrid' | 'bm25';
  embeddingMeta?: EmbeddingMeta | null;
  embeddingConfig?: EmbeddingConfig;
  timeoutMs?: number;
}

export function normalizeText(text: string): string;
export function tokenize(text: string): string[];
export function quantizeVector(vec: number[]): QuantizedVector;
export function dequantizeVector(quantized?: QuantizedVector | null): Float32Array | null;
export function cosineSimilarityNormalized(a: Float32Array, b: Float32Array): number;
export function resolveEmbeddingConfig(env?: Record<string, string | undefined>): EmbeddingConfig;
export function fetchEmbeddingsBatch(
  texts: string[],
  config: EmbeddingConfig,
  options?: { batchSize?: number; timeoutMs?: number },
): Promise<number[][]>;
export function embedQueryWithCache(
  query: string,
  config: EmbeddingConfig,
  timeoutMs?: number,
): Promise<{ vector: Float32Array; cacheHit: boolean }>;
export function buildSnippet(text: string, queryTerms: string[], maxLen?: number): string;
export function countIndexedVectors(notes: IndexedNote[]): number;
export function searchNotesLegacy(
  notes: IndexedNote[],
  baseUrl: string,
  options: { query: string; tag?: string; limit?: number },
): SearchResult;
export function searchNotesHybrid(
  notes: IndexedNote[],
  baseUrl: string,
  options: SearchOptions,
): Promise<SearchResult>;
