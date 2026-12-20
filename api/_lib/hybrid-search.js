// Shared hybrid search core (Chinese/English BM25 + Int8-quantized Vector Cosine + RRF).
// Used by build-mcp-index.mjs (build time), api/mcp.ts (Vercel runtime), and scripts/eval-search.mjs.

export const DEFAULT_EMBEDDING_BASE_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1';
export const DEFAULT_EMBEDDING_MODEL = 'text-embedding-v4';
export const DEFAULT_EMBEDDING_DIMENSIONS = 512;
export const DEFAULT_EMBEDDING_BATCH_SIZE = 10; // DashScope text-embedding-v4 max 10 items per batch

const RRF_K = 60;
const BM25_K1 = 1.5;
const BM25_B = 0.75;
const MIN_VECTOR_SIMILARITY = 0.32;
const MIN_BM25_SCORE = 1.2;
const QUERY_LRU_MAX = 200;
const QUERY_TIMEOUT_MS = 3000;

// Compact Traditional -> Simplified mapping covering common editorial/engineering chars
const TRAD_TO_SIMP = new Map(
  [
    ['迴', '回'], ['複', '复'], ['進', '进'], ['讓', '让'], ['庫', '库'], ['總', '总'],
    ['結', '结'], ['與', '与'], ['內', '内'], ['驗', '验'], ['證', '证'], ['並', '并'],
    ['動', '动'], ['併', '并'], ['從', '从'], ['協', '协'], ['煉', '炼'], ['個', '个'],
    ['為', '为'], ['無', '无'], ['對', '对'], ['時', '时'], ['間', '间'], ['問', '问'],
    ['題', '题'], ['說', '说'], ['這', '这'], ['裡', '里'], ['體', '体'], ['設', '设'],
    ['計', '计'], ['測', '测'], ['試', '试'], ['碼', '码'], ['資', '资'], ['訊', '讯'],
    ['學', '学'], ['習', '习'], ['業', '业'], ['務', '务'], ['發', '发'], ['現', '现'],
    ['開', '开'], ['關', '关'], ['係', '系'], ['統', '统'], ['應', '应'], ['該', '该'],
    ['點', '点'], ['線', '线'], ['過', '过'], ['質', '质'], ['標', '标'], ['準', '准'],
    ['構', '构'], ['寫', '写'], ['讀', '读'], ['書', '书'], ['圖', '图'], ['畫', '画'],
    ['視', '视'], ['頻', '频'], ['轉', '转'], ['換', '换'], ['刪', '删'], ['檔', '档'],
    ['網', '网'], ['頁', '页'], ['連', '连'], ['鏈', '链'], ['機', '机'], ['實', '实'],
    ['踐', '践'], ['經', '经'], ['歷', '历'], ['論', '论'], ['談', '谈'], ['講', '讲'],
    ['話', '话'], ['語', '语'], ['詞', '词'], ['術', '术'], ['專', '专'], ['門', '门'],
    ['類', '类'], ['層', '层'], ['級', '级'], ['節', '节'], ['組', '组'], ['織', '织'],
    ['隊', '队'], ['團', '团'], ['員', '员'], ['長', '长'], ['頭', '头'], ['腦', '脑'],
    ['態', '态'], ['勢', '势'], ['趨', '趋'], ['變', '变'], ['異', '异'], ['錯', '错'],
    ['誤', '误'], ['敗', '败'], ['勝', '胜'], ['優', '优'], ['壞', '坏'], ['難', '难'],
    ['簡', '简'], ['單', '单'], ['雜', '杂'], ['亂', '乱'], ['潔', '洁'], ['淨', '净'],
    ['穩', '稳'], ['強', '强'], ['軟', '软'], ['輕', '轻'], ['遠', '远'], ['後', '后'],
    ['來', '来'], ['終', '终'], ['價', '价'], ['費', '费'], ['錢', '钱'], ['場', '场'],
    ['銷', '销'], ['薦', '荐'], ['評', '评'], ['選', '选'], ['擇', '择'], ['劃', '划'],
    ['數', '数'], ['據', '据'], ['條', '条'], ['項', '项'], ['號', '号'], ['鍵', '键'],
    ['鎖', '锁'], ['權', '权'], ['責', '责'], ['邊', '边'], ['範', '范'], ['圍', '围'],
    ['區', '区'], ['環', '环'], ['規', '规'], ['則', '则'], ['約', '约'], ['臺', '台'],
    ['絡', '络'], ['傳', '传'], ['遞', '递'], ['輸', '输'], ['饋', '馈'], ['報', '报'],
    ['記', '记'], ['錄', '录'], ['筆', '笔'], ['歸', '归'], ['納', '纳'], ['譯', '译'],
    ['編', '编'], ['輯', '辑'], ['審', '审'], ['檢', '检'], ['補', '补'], ['調', '调'],
    ['裝', '装'], ['載', '载'], ['運', '运'], ['執', '执'], ['啟', '启'], ['斷', '断'],
    ['續', '续'], ['滾', '滚'], ['儲', '储'], ['備', '备'], ['還', '还'], ['釋', '释'],
    ['佔', '占'], ['擴', '扩'], ['縮', '缩'], ['減', '减'], ['別', '别'], ['見', '见'],
    ['豐', '丰'], ['當', '当'], ['嗎', '吗'], ['麼', '么'], ['樣', '样'], ['處', '处'],
    ['裡', '里'], ['廠', '厂'], ['藝', '艺'], ['僅', '仅'], ['獨', '独'], ['際', '际'],
    ['腳', '脚'], ['觸', '触'], ['擬', '拟'], ['驅', '驱'], ['濾', '滤'], ['達', '达'],
    ['衛', '卫'], ['護', '护'], ['擊', '击'], ['極', '极'], ['獲', '获'], ['畢', '毕'],
    ['職', '职'], ['崗', '岗'], ['歷', '历'], ['屆', '届'], ['營', '营'], ['銷', '销'],
    ['顯', '显'], ['示', '示'], ['確', '确'], ['認', '认'], ['維', '维'], ['護', '护'],
  ],
);

const STOP_BIGRAMS = new Set([
  '什么', '怎么', '如何', '为什', '什么', '时候', '可以', '不是', '没有', '自己',
  '一个', '一些', '这个', '那个', '我们', '他们', '如果', '因为', '所以', '但是',
  '还是', '或者', '已经', '需要', '进行', '通过', '关于', '以及', '是否', '应该',
  '怎么', '怎样', '哪些', '哪里', '多少', '为什么',
]);

const STOP_CHARS = new Set([
  '的', '了', '在', '是', '我', '有', '和', '就', '不', '都', '一', '上', '也',
  '很', '到', '要', '去', '你', '会', '着', '看', '好', '这', '那', '吗', '呢',
  '啊', '吧', '把', '被', '让', '给', '从', '向', '对', '与', '及', '或', '而',
  '之', '其', '将', '并', '且', '等', '于', '为', '以', '中', '里', '来', '得',
]);

const LATIN_STOPWORDS = new Set([
  'the', 'and', 'for', 'with', 'that', 'this', 'from', 'are', 'was', 'were',
  'have', 'has', 'had', 'not', 'but', 'you', 'your', 'can', 'how', 'why',
  'what', 'when', 'where', 'who', 'into', 'about', 'out', 'use', 'using',
]);

export function normalizeText(text) {
  if (!text) return '';
  let out = '';
  const lowered = String(text).toLowerCase();
  for (let i = 0; i < lowered.length; i += 1) {
    const ch = lowered[i];
    out += TRAD_TO_SIMP.get(ch) ?? ch;
  }
  return out;
}

/**
 * Strip Markdown URLs/images/noise and emit CJK bigrams + Latin/numeric terms.
 * Identical tokenization is used at build time and query time.
 */
export function tokenize(text) {
  if (!text) return [];
  const cleaned = normalizeText(text)
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/https?:\/\/\S+/g, ' ');

  const tokens = [];

  // 1. Latin / alphanumeric tokens (e.g., deepseek, mcp, react, ci, offer, k)
  const latinMatches = cleaned.match(/[a-z0-9][a-z0-9_+#.-]*/g);
  if (latinMatches) {
    for (const raw of latinMatches) {
      const tok = raw.replace(/^[._+-]+|[._+-]+$/g, '');
      if (!tok || LATIN_STOPWORDS.has(tok)) continue;
      if (tok.length === 1 && !/[a-z]/.test(tok)) continue;
      tokens.push(tok);
    }
  }

  // 2. CJK spans -> bigrams (plus single char only when span length === 1 and not stopword)
  const cjkSpans = cleaned.match(/[\u4e00-\u9fff]+/g);
  if (cjkSpans) {
    for (const span of cjkSpans) {
      if (span.length === 1) {
        if (!STOP_CHARS.has(span)) tokens.push(span);
        continue;
      }
      // Split span around pure filler chars only at boundaries, emit bigrams inside
      for (let i = 0; i < span.length - 1; i += 1) {
        const bg = span.slice(i, i + 2);
        if (STOP_BIGRAMS.has(bg)) continue;
        if (STOP_CHARS.has(bg[0]) && STOP_CHARS.has(bg[1])) continue;
        tokens.push(bg);
      }
    }
  }

  return tokens;
}

/**
 * Compute per-vector Int8 scalar quantization for compact storage (~8x smaller than JSON float arrays).
 */
export function quantizeVector(vec) {
  let maxAbs = 0;
  for (let i = 0; i < vec.length; i += 1) {
    const a = Math.abs(vec[i]);
    if (a > maxAbs) maxAbs = a;
  }
  const scale = maxAbs > 0 ? maxAbs / 127 : 1;
  const bytes = new Uint8Array(vec.length);
  const view = new Int8Array(bytes.buffer);
  for (let i = 0; i < vec.length; i += 1) {
    const q = Math.round(vec[i] / scale);
    view[i] = Math.max(-127, Math.min(127, q));
  }
  return {
    s: Number(scale.toPrecision(6)),
    b64: Buffer.from(bytes).toString('base64'),
  };
}

const decodedVectorCache = new WeakMap();

export function dequantizeVector(quantized) {
  if (!quantized || !quantized.b64) return null;
  const cached = decodedVectorCache.get(quantized);
  if (cached) return cached;

  const buf = Buffer.from(quantized.b64, 'base64');
  const int8 = new Int8Array(buf.buffer, buf.byteOffset, buf.byteLength);
  const floats = new Float32Array(int8.length);
  const scale = quantized.s;
  let normSq = 0;
  for (let i = 0; i < int8.length; i += 1) {
    const v = int8[i] * scale;
    floats[i] = v;
    normSq += v * v;
  }
  const norm = Math.sqrt(normSq) || 1;
  for (let i = 0; i < floats.length; i += 1) {
    floats[i] /= norm;
  }
  decodedVectorCache.set(quantized, floats);
  return floats;
}

export function cosineSimilarityNormalized(a, b) {
  if (!a || !b || a.length !== b.length) return 0;
  let dot = 0;
  for (let i = 0; i < a.length; i += 1) {
    dot += a[i] * b[i];
  }
  return dot;
}

function l2Normalize(vec) {
  const out = new Float32Array(vec.length);
  let normSq = 0;
  for (let i = 0; i < vec.length; i += 1) {
    normSq += vec[i] * vec[i];
  }
  const norm = Math.sqrt(normSq) || 1;
  for (let i = 0; i < vec.length; i += 1) {
    out[i] = vec[i] / norm;
  }
  return out;
}

export function resolveEmbeddingConfig(env = globalThis.process?.env ?? {}) {
  const apiKey = (
    env.EMBEDDING_API_KEY ||
    env.DASHSCOPE_API_KEY ||
    env.OPENAI_API_KEY ||
    ''
  ).trim();
  const baseUrl = (env.EMBEDDING_BASE_URL || DEFAULT_EMBEDDING_BASE_URL)
    .trim()
    .replace(/\/+$/, '');
  const model = (env.EMBEDDING_MODEL || DEFAULT_EMBEDDING_MODEL).trim();
  const dimsRaw = Number.parseInt(
    String(env.EMBEDDING_DIMENSIONS || DEFAULT_EMBEDDING_DIMENSIONS),
    10,
  );
  const dimensions = Number.isFinite(dimsRaw) && dimsRaw > 0 ? dimsRaw : DEFAULT_EMBEDDING_DIMENSIONS;
  return { apiKey, baseUrl, model, dimensions };
}

/**
 * Batch call OpenAI-compatible /embeddings endpoint (respects DashScope max batch_size = 10).
 */
export async function fetchEmbeddingsBatch(texts, config, options = {}) {
  const batchSize = Math.min(Math.max(options.batchSize ?? DEFAULT_EMBEDDING_BATCH_SIZE, 1), 10);
  const timeoutMs = options.timeoutMs ?? 15000;
  const results = [];

  for (let i = 0; i < texts.length; i += batchSize) {
    const batch = texts.slice(i, i + batchSize);
    const body = {
      model: config.model,
      input: batch,
      encoding_format: 'float',
    };
    if (config.dimensions) {
      body.dimensions = config.dimensions;
    }

    const response = await fetch(`${config.baseUrl}/embeddings`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${config.apiKey}`,
      },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });

    if (!response.ok) {
      const errText = await response.text().catch(() => '');
      throw new Error(`Embedding API ${response.status}: ${errText.slice(0, 240)}`);
    }

    const payload = await response.json();
    if (!Array.isArray(payload?.data) || payload.data.length !== batch.length) {
      throw new Error('Unexpected Embedding API response shape');
    }

    const sorted = [...payload.data].sort((a, b) => (a.index ?? 0) - (b.index ?? 0));
    for (const item of sorted) {
      results.push(item.embedding);
    }
  }

  return results;
}

// Simple Map-based LRU cache for runtime query embeddings
const queryVectorLru = new Map();

export async function embedQueryWithCache(query, config, timeoutMs = QUERY_TIMEOUT_MS) {
  const normalized = query.trim().slice(0, 512);
  const cacheKey = `${config.model}:${config.dimensions}:${normalized}`;
  if (queryVectorLru.has(cacheKey)) {
    const hit = queryVectorLru.get(cacheKey);
    queryVectorLru.delete(cacheKey);
    queryVectorLru.set(cacheKey, hit);
    return { vector: hit, cacheHit: true };
  }

  const [rawVec] = await fetchEmbeddingsBatch([normalized], config, {
    batchSize: 1,
    timeoutMs,
  });
  const normVec = l2Normalize(rawVec);
  queryVectorLru.set(cacheKey, normVec);
  if (queryVectorLru.size > QUERY_LRU_MAX) {
    const oldestKey = queryVectorLru.keys().next().value;
    queryVectorLru.delete(oldestKey);
  }
  return { vector: normVec, cacheHit: false };
}

function resolveUrl(baseUrl, pathOrUrl) {
  if (/^https?:\/\//i.test(pathOrUrl)) return pathOrUrl;
  const trimmed = baseUrl.replace(/\/+$/, '');
  const normalized = pathOrUrl.startsWith('/') ? pathOrUrl : `/${pathOrUrl}`;
  return `${trimmed}${normalized}`;
}

export function buildSnippet(text, queryTerms, maxLen = 240) {
  const compact = text.replace(/\s+/g, ' ').trim();
  if (!compact) return '';
  const normCompact = normalizeText(compact);

  let matchIdx = -1;
  for (const term of queryTerms) {
    if (!term) continue;
    const idx = normCompact.indexOf(term);
    if (idx !== -1 && (matchIdx === -1 || idx < matchIdx)) {
      matchIdx = idx;
    }
  }

  if (matchIdx === -1) {
    return compact.length <= maxLen ? compact : `${compact.slice(0, maxLen)}…`;
  }

  const start = Math.max(0, matchIdx - Math.floor(maxLen / 3));
  const end = Math.min(compact.length, start + maxLen);
  return `${start > 0 ? '…' : ''}${compact.slice(start, end)}${end < compact.length ? '…' : ''}`;
}

/**
 * Build in-memory BM25 inverted statistics once per module lifecycle.
 */
const bm25IndexCache = new WeakMap();

function getOrBuildBm25Corpus(notes) {
  const cached = bm25IndexCache.get(notes);
  if (cached) return cached;

  const docs = [];
  const df = new Map();
  let totalLen = 0;

  for (const note of notes) {
    const titleTokens = tokenize(note.title);
    const tagTokens = tokenize(note.tags.join(' '));
    const descTokens = tokenize(note.description);

    for (const sec of note.sections) {
      const headingTokens = tokenize(sec.heading);
      const bodyTokens = tokenize(sec.content);

      // Weighted term frequencies (BM25F-style field boosts)
      const tf = new Map();
      const addWeighted = (arr, weight) => {
        for (const t of arr) {
          tf.set(t, (tf.get(t) ?? 0) + weight);
        }
      };

      addWeighted(titleTokens, 3.0);
      addWeighted(tagTokens, 2.5);
      addWeighted(headingTokens, 2.5);
      addWeighted(descTokens, 1.5);
      addWeighted(bodyTokens, 1.0);

      for (const term of tf.keys()) {
        df.set(term, (df.get(term) ?? 0) + 1);
      }

      // Effective doc length based on body + heading
      const dl = Math.max(bodyTokens.length + headingTokens.length, 1);
      totalLen += dl;

      docs.push({
        note,
        sec,
        tf,
        dl,
        normTitle: normalizeText(note.title),
        normHeading: normalizeText(sec.heading),
        normContent: normalizeText(sec.content),
      });
    }
  }

  const corpus = {
    docs,
    df,
    N: docs.length,
    avgdl: docs.length > 0 ? totalLen / docs.length : 1,
  };
  bm25IndexCache.set(notes, corpus);
  return corpus;
}

export function countIndexedVectors(notes) {
  let count = 0;
  for (const note of notes) {
    for (const sec of note.sections) {
      if (sec.vec && sec.vec.b64) count += 1;
    }
  }
  return count;
}

/**
 * Legacy v1 substring-AND search (retained for apples-to-apples Eval comparison).
 */
export function searchNotesLegacy(notes, baseUrl, options) {
  const rawQuery = options.query.trim();
  const limit = Math.min(Math.max(options.limit ?? 10, 1), 30);
  if (!rawQuery) {
    return { search_mode: 'legacy_substring', embedding_model: null, total_hits: 0, hits: [] };
  }

  const terms = rawQuery.toLowerCase().split(/\s+/).filter(Boolean).slice(0, 6);
  const tagFilter = options.tag?.trim().toLowerCase();
  const hits = [];

  for (const note of notes) {
    if (tagFilter && !note.tags.some((t) => t.toLowerCase() === tagFilter)) continue;
    const titleLower = note.title.toLowerCase();
    const descLower = note.description.toLowerCase();
    const tagsLower = note.tags.join(' ').toLowerCase();

    for (const sec of note.sections) {
      const headingLower = sec.heading.toLowerCase();
      const contentLower = sec.content.toLowerCase();
      let matchedAll = true;
      let score = 0;

      for (const term of terms) {
        const inTitle = titleLower.includes(term);
        const inTags = tagsLower.includes(term);
        const inHeading = headingLower.includes(term);
        const inDesc = descLower.includes(term);
        const inContent = contentLower.includes(term);
        if (!inTitle && !inTags && !inHeading && !inDesc && !inContent) {
          matchedAll = false;
          break;
        }
        if (inTitle) score += 8;
        if (inTags) score += 5;
        if (inHeading) score += 6;
        if (inDesc) score += 3;
        if (inContent) {
          let count = 0;
          let pos = 0;
          while (count < 10) {
            const idx = contentLower.indexOf(term, pos);
            if (idx === -1) break;
            count += 1;
            pos = idx + term.length;
          }
          score += Math.min(count, 10);
        }
      }

      if (matchedAll) {
        hits.push({
          score,
          date: note.date,
          note_slug: note.slug,
          note_title: note.title,
          tags: note.tags,
          section_index: sec.section_index,
          heading: sec.heading,
          timestamp_range: sec.timestamp_range,
          snippet: buildSnippet(sec.content, terms),
          source_url: note.source,
          page_url: resolveUrl(baseUrl, note.page_path),
          pdf_url: resolveUrl(baseUrl, note.pdf),
        });
      }
    }
  }

  hits.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    if (a.date !== b.date) return b.date.localeCompare(a.date);
    return a.section_index - b.section_index;
  });

  const sliced = hits.slice(0, limit).map(({ score, date: _date, ...rest }) => ({
    ...rest,
    score_breakdown: {
      rrf_score: null,
      bm25_score: Number(score.toFixed(4)),
      bm25_rank: null,
      vector_score: null,
      vector_rank: null,
    },
  }));

  return {
    search_mode: 'legacy_substring',
    embedding_model: null,
    total_hits: sliced.length,
    hits: sliced,
  };
}

/**
 * Upgraded Hybrid Search: Chinese/English Field-Weighted BM25 + Vector Cosine + RRF.
 * Automatically degrades gracefully to BM25 when embedding key is absent or API times out.
 */
export async function searchNotesHybrid(notes, baseUrl, options) {
  const rawQuery = (options.query ?? '').trim();
  const limit = Math.min(Math.max(options.limit ?? 10, 1), 30);
  const requestedMode = options.mode ?? 'auto'; // 'auto' | 'hybrid' | 'bm25'
  const embeddingMeta = options.embeddingMeta ?? null;

  if (!rawQuery) {
    return {
      search_mode: 'bm25',
      embedding_model: null,
      total_hits: 0,
      hits: [],
    };
  }

  const tagFilter = options.tag?.trim().toLowerCase();
  const corpus = getOrBuildBm25Corpus(notes);
  const queryTokens = tokenize(rawQuery);
  const uniqueQueryTokens = Array.from(new Set(queryTokens));
  const normQuery = normalizeText(rawQuery).replace(/\s+/g, ' ').trim();

  // Precompute query IDF mass over corpus-known terms + Latin entity terms
  // (avoids penalizing long Chinese sentences for cross-word boundary bigrams that have df=0)
  const maxIdf = Math.log(1 + (corpus.N + 0.5) / 0.5);
  const queryTermIdfs = new Map();
  let effectiveQueryIdf = 0;
  let latinEntityCount = 0;
  for (const term of uniqueQueryTokens) {
    const isLatinEntity = /^[a-z0-9][a-z0-9_+#.-]+$/.test(term);
    if (isLatinEntity) latinEntityCount += 1;
    const docFreq = corpus.df.get(term);
    if (docFreq) {
      const idf = Math.log(1 + (corpus.N - docFreq + 0.5) / (docFreq + 0.5));
      queryTermIdfs.set(term, idf);
      effectiveQueryIdf += idf;
    } else if (isLatinEntity) {
      queryTermIdfs.set(term, maxIdf);
      effectiveQueryIdf += maxIdf;
    }
  }

  // 1. BM25 retrieval
  const bm25Candidates = [];
  for (let idx = 0; idx < corpus.docs.length; idx += 1) {
    const doc = corpus.docs[idx];
    if (tagFilter && !doc.note.tags.some((t) => t.toLowerCase() === tagFilter)) {
      continue;
    }

    let score = 0;
    let matchedTerms = 0;
    let matchedLatin = 0;
    let matchedIdf = 0;
    for (const term of uniqueQueryTokens) {
      const f = doc.tf.get(term);
      if (!f) continue;
      matchedTerms += 1;
      if (/^[a-z0-9][a-z0-9_+#.-]+$/.test(term)) matchedLatin += 1;
      const idf = queryTermIdfs.get(term) ?? 1;
      matchedIdf += idf;
      const tfNorm =
        (f * (BM25_K1 + 1)) /
        (f + BM25_K1 * (1 - BM25_B + BM25_B * (doc.dl / corpus.avgdl)));
      score += idf * tfNorm;
    }

    // Mild contiguous phrase bonus for short/specific queries
    if (normQuery.length >= 2 && normQuery.length <= 24) {
      if (doc.normTitle.includes(normQuery)) score += 4.0;
      else if (doc.normHeading.includes(normQuery)) score += 3.5;
      else if (doc.normContent.includes(normQuery)) score += 2.0;
    }

    // Filter out weak accidental generic-word collisions on multi-token queries
    const minMatched = uniqueQueryTokens.length >= 4 ? 2 : 1;
    const idfCoverage = effectiveQueryIdf > 0 ? matchedIdf / effectiveQueryIdf : 0;
    const minScore = uniqueQueryTokens.length >= 6 ? 6.0 : MIN_BM25_SCORE;
    const passesLatinGuard = latinEntityCount < 2 || matchedLatin >= 1;
    const passesCoverage = uniqueQueryTokens.length < 5 || idfCoverage >= 0.28;
    if (score >= minScore && matchedTerms >= minMatched && passesCoverage && passesLatinGuard) {
      bm25Candidates.push({ idx, score });
    }
  }

  bm25Candidates.sort((a, b) => b.score - a.score);
  const topBm25 = bm25Candidates.slice(0, 30);

  // 2. Optional Vector retrieval
  const config =
    options.embeddingConfig ?? resolveEmbeddingConfig(options.env ?? globalThis.process?.env ?? {});
  const indexedVectors = countIndexedVectors(notes);
  const canUseVectors =
    requestedMode !== 'bm25' &&
    indexedVectors > 0 &&
    Boolean(config.apiKey) &&
    (!embeddingMeta?.model || embeddingMeta.model === config.model);

  let searchMode = 'bm25';
  let fallbackReason = null;
  let vectorCandidates = [];
  let usedEmbeddingModel = null;

  if (canUseVectors) {
    try {
      const { vector: qVec } = await embedQueryWithCache(rawQuery, config, options.timeoutMs ?? QUERY_TIMEOUT_MS);
      usedEmbeddingModel = config.model;
      searchMode = 'hybrid_rrf';

      for (let idx = 0; idx < corpus.docs.length; idx += 1) {
        const doc = corpus.docs[idx];
        if (tagFilter && !doc.note.tags.some((t) => t.toLowerCase() === tagFilter)) {
          continue;
        }
        const dVec = dequantizeVector(doc.sec.vec);
        if (!dVec || dVec.length !== qVec.length) continue;
        const sim = cosineSimilarityNormalized(qVec, dVec);
        if (sim >= MIN_VECTOR_SIMILARITY) {
          vectorCandidates.push({ idx, sim });
        }
      }
      vectorCandidates.sort((a, b) => b.sim - a.sim);
      vectorCandidates = vectorCandidates.slice(0, 30);
    } catch (err) {
      searchMode = 'bm25_fallback';
      fallbackReason = err instanceof Error ? err.message : String(err);
    }
  } else if (requestedMode === 'hybrid' && !canUseVectors) {
    searchMode = 'bm25_fallback';
    fallbackReason =
      indexedVectors === 0
        ? 'No section embeddings present in index'
        : !config.apiKey
          ? 'Embedding API key not configured'
          : `Model mismatch (index: ${embeddingMeta?.model}, runtime: ${config.model})`;
  }

  // 3. Fuse rankings (RRF when hybrid, BM25-only otherwise)
  const merged = new Map();

  topBm25.forEach((entry, i) => {
    const rank = i + 1;
    merged.set(entry.idx, {
      idx: entry.idx,
      bm25Score: entry.score,
      bm25Rank: rank,
      vectorScore: null,
      vectorRank: null,
      rrfScore: searchMode === 'hybrid_rrf' ? 1 / (RRF_K + rank) : entry.score,
    });
  });

  if (searchMode === 'hybrid_rrf') {
    vectorCandidates.forEach((entry, i) => {
      const rank = i + 1;
      const existing = merged.get(entry.idx);
      const vecRrf = 1 / (RRF_K + rank);
      if (existing) {
        existing.vectorScore = entry.sim;
        existing.vectorRank = rank;
        existing.rrfScore += vecRrf;
      } else {
        merged.set(entry.idx, {
          idx: entry.idx,
          bm25Score: null,
          bm25Rank: null,
          vectorScore: entry.sim,
          vectorRank: rank,
          rrfScore: vecRrf,
        });
      }
    });
  }

  const ranked = Array.from(merged.values());
  ranked.sort((a, b) => {
    if (b.rrfScore !== a.rrfScore) return b.rrfScore - a.rrfScore;
    const simDiff = (b.vectorScore ?? 0) - (a.vectorScore ?? 0);
    if (simDiff !== 0) return simDiff;
    const bmDiff = (b.bm25Score ?? 0) - (a.bm25Score ?? 0);
    if (bmDiff !== 0) return bmDiff;
    const docA = corpus.docs[a.idx];
    const docB = corpus.docs[b.idx];
    if (docA.note.date !== docB.note.date) return docB.note.date.localeCompare(docA.note.date);
    return docA.sec.section_index - docB.sec.section_index;
  });

  const snippetTerms = uniqueQueryTokens.length > 0 ? uniqueQueryTokens : [normQuery];
  const hits = ranked.slice(0, limit).map((item) => {
    const { note, sec } = corpus.docs[item.idx];
    return {
      note_slug: note.slug,
      note_title: note.title,
      tags: note.tags,
      section_index: sec.section_index,
      heading: sec.heading,
      timestamp_range: sec.timestamp_range,
      snippet: buildSnippet(sec.content, snippetTerms),
      source_url: note.source,
      page_url: resolveUrl(baseUrl, note.page_path),
      pdf_url: resolveUrl(baseUrl, note.pdf),
      score_breakdown: {
        rrf_score: searchMode === 'hybrid_rrf' ? Number(item.rrfScore.toFixed(6)) : null,
        bm25_score: item.bm25Score !== null ? Number(item.bm25Score.toFixed(4)) : null,
        bm25_rank: item.bm25Rank,
        vector_score: item.vectorScore !== null ? Number(item.vectorScore.toFixed(4)) : null,
        vector_rank: item.vectorRank,
      },
    };
  });

  const result = {
    search_mode: searchMode,
    embedding_model: usedEmbeddingModel,
    total_hits: hits.length,
    hits,
  };
  if (fallbackReason) {
    result.fallback_reason = fallbackReason;
  }
  return result;
}
