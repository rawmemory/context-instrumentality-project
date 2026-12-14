/**
 * Resilient multi-tier page content extractor (REC-246):
 *   1. Structured SPA & Shadow-DOM container extractor (live DOM, preserves open ShadowRoots
 *      which `doc.cloneNode(true)` drops, respects ancestor visibility and `<slot>` projection)
 *   2. Primary: `defuddle` (preserves code blocks, math, headings, clean Markdown)
 *   3. Fallback: `@mozilla/readability` + clean HTML-to-Markdown converter
 *   4. Structured metadata fallback: JSON-LD `articleBody` / `text`
 *   5. Final fallback: cleaned visible DOM Markdown (NEVER raw `document.body.textContent`
 *      which leaks `<script>` / `<style>` / `__NEXT_DATA__` payloads)
 */

import Defuddle from 'defuddle';
import { Readability } from '@mozilla/readability';
import { redactInlineSecrets } from './sanitizer';

export type ExtractorKind = 'defuddle' | 'readability' | 'spa_container' | 'json_ld' | 'dom_fallback';

export interface ExtractedArticle {
  title: string;
  markdown: string;
  summary: string;
  author?: string;
  site?: string;
  extractor: ExtractorKind;
  wordCount: number;
}

const MAX_EXTRACTED_CHARS = 60_000;

const SKIP_TAGS = new Set([
  'script',
  'style',
  'noscript',
  'template',
  'svg',
  'iframe',
  'canvas',
  'audio',
  'video',
  'object',
  'embed',
  'form',
  'button',
  'input',
  'select',
  'textarea',
  'option',
  'dialog',
  'menu',
  'head',
  'meta',
  'link',
]);

const BOILERPLATE_TAGS = new Set(['nav', 'footer', 'aside']);
const OWN_EXTENSION_IDS = new Set([
  'context-hub-contextual-sidebar-host',
  'context-hub-clip-toast-host',
  'context-hub-promnesia-sidebar',
  'raw-memory-clip-toast',
]);

// Multi-node thread/conversation selectors
const MULTI_NODE_SELECTORS: readonly string[] = [
  '[data-testid="tweetText"]',
  '[data-message-author-role]',
  '[data-testid="user-message"], [data-testid="assistant-message"]',
  '.comment-body',
];

// High-precision editorial/article containers (can supersede truncated Defuddle/Readability)
const SPECIFIC_ARTICLE_SELECTORS: readonly string[] = [
  '#js_content',
  '.rich_media_content',
  '.Post-RichText',
  '.RichContent-inner',
  '.markdown-body',
  '.notion-page-content',
  '.docx-editor-container',
  '[itemprop="articleBody"]',
  'shreddit-post [slot="text-body"]',
  '[data-test-id="post-content"]',
  '[data-testid="post-content"]',
  '.article-content',
  '.post-content',
  '.entry-content',
  'article',
];

// Broader layout fallbacks (used only if specific article selectors yielded nothing substantial)
const GENERIC_MAIN_SELECTORS: readonly string[] = [
  'shreddit-post',
  'main',
  '[role="main"]',
  '#main-content',
];

interface PageMeta {
  title: string;
  description: string;
  author?: string;
  site?: string;
}

interface JsonLdArticle {
  title?: string;
  body?: string;
  description?: string;
  author?: string;
  site?: string;
}

interface SpaCandidate {
  markdown: string;
  specific: boolean;
}

function isElementHidden(el: Element): boolean {
  if (el.hasAttribute('hidden')) return true;
  const ariaHidden = el.getAttribute('aria-hidden');
  if (ariaHidden && ariaHidden.toLowerCase() === 'true') return true;
  const id = el.id;
  if (id && OWN_EXTENSION_IDS.has(id)) return true;
  const style = (el.getAttribute('style') || '').toLowerCase();
  if (style) {
    if (/display\s*:\s*none/.test(style) || /visibility\s*:\s*hidden/.test(style)) {
      return true;
    }
  }
  return false;
}

function hasHiddenOrSkippedAncestor(el: Element): boolean {
  let cur: Element | null = el;
  while (cur) {
    const tag = cur.tagName.toLowerCase();
    if (SKIP_TAGS.has(tag) || isElementHidden(cur)) return true;
    if (cur.parentElement) {
      cur = cur.parentElement;
      continue;
    }
    const root = cur.getRootNode?.();
    if (root && typeof (root as ShadowRoot).host === 'object' && (root as ShadowRoot).host) {
      cur = (root as ShadowRoot).host;
      continue;
    }
    break;
  }
  return false;
}

function normalizeMarkdown(raw: string): string {
  const lines = raw
    .replace(/\r\n?/g, '\n')
    .split('\n')
    .map((ln) => ln.replace(/[ \t]+/g, ' ').trimEnd());
  const deduped: string[] = [];
  let inFence = false;
  for (const ln of lines) {
    const trimmed = ln.trim();
    if (trimmed.startsWith('```')) {
      inFence = !inFence;
      deduped.push(trimmed);
      continue;
    }
    if (inFence) {
      deduped.push(ln);
      continue;
    }
    if (!trimmed) {
      if (deduped.length > 0 && deduped[deduped.length - 1] !== '') {
        deduped.push('');
      }
      continue;
    }
    if (deduped.length > 0 && deduped[deduped.length - 1] === trimmed && trimmed.length < 80) {
      continue;
    }
    deduped.push(trimmed);
  }
  return deduped
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

export function extractCleanMarkdownFromRoot(
  root: Node | null | undefined,
  opts: { stripBoilerplate?: boolean } = {},
): string {
  if (!root) return '';
  const stripBoilerplate = opts.stripBoilerplate !== false;

  const walkChildren = (parent: Node): string => {
    const parts: string[] = [];
    for (const child of Array.from(parent.childNodes)) {
      const piece = walk(child);
      if (piece) parts.push(piece);
    }
    return parts.join('');
  };

  const walk = (node: Node): string => {
    if (node.nodeType === Node.TEXT_NODE) {
      return (node.textContent || '').replace(/\s+/g, ' ');
    }
    if (node.nodeType === Node.DOCUMENT_FRAGMENT_NODE) {
      return walkChildren(node);
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return '';
    const el = node as Element;
    const tag = el.tagName.toLowerCase();
    if (SKIP_TAGS.has(tag)) return '';
    if (stripBoilerplate && BOILERPLATE_TAGS.has(tag)) return '';
    if (isElementHidden(el)) return '';

    if (tag === 'slot') {
      const slotEl = el as HTMLSlotElement;
      const assigned = typeof slotEl.assignedNodes === 'function'
        ? slotEl.assignedNodes({ flatten: true })
        : [];
      if (assigned.length > 0) {
        return assigned.map(walk).join('');
      }
      return walkChildren(el);
    }

    if (tag === 'pre') {
      const code = el.textContent || '';
      if (!code.trim()) return '';
      const langMatch = (el.querySelector('code')?.className || '').match(/language-([a-z0-9_+-]+)/i);
      const lang = langMatch ? langMatch[1] : '';
      return `\n\n\`\`\`${lang}\n${code.trimEnd()}\n\`\`\`\n\n`;
    }
    if (tag === 'code') {
      const inline = (el.textContent || '').trim();
      return inline ? `\`${inline}\`` : '';
    }
    if (tag === 'br') {
      return '\n';
    }
    if (tag === 'hr') {
      return '\n\n---\n\n';
    }

    // If an open ShadowRoot is attached, render it (with <slot> projecting assigned light nodes);
    // only walk light DOM separately when the ShadowRoot has no <slot> elements.
    let inner = '';
    const shadow = (el as HTMLElement).shadowRoot;
    if (shadow) {
      inner = walkChildren(shadow);
      const hasSlot = Boolean(shadow.querySelector('slot'));
      if (!hasSlot) {
        const light = walkChildren(el);
        if (light) inner = inner ? `${inner}\n${light}` : light;
      }
    } else {
      inner = walkChildren(el);
    }
    const trimmed = inner.trim();
    if (!trimmed) return '';

    switch (tag) {
      case 'h1':
        return `\n\n# ${trimmed}\n\n`;
      case 'h2':
        return `\n\n## ${trimmed}\n\n`;
      case 'h3':
        return `\n\n### ${trimmed}\n\n`;
      case 'h4':
      case 'h5':
      case 'h6':
        return `\n\n#### ${trimmed}\n\n`;
      case 'p':
      case 'div':
      case 'section':
      case 'article':
      case 'main':
      case 'header':
      case 'figcaption':
        return `\n\n${trimmed}\n\n`;
      case 'blockquote':
        return `\n\n> ${trimmed.replace(/\n+/g, '\n> ')}\n\n`;
      case 'li':
        return `\n- ${trimmed}`;
      case 'ul':
      case 'ol':
        return `\n${trimmed}\n\n`;
      case 'tr':
        return `\n${trimmed}`;
      case 'td':
      case 'th':
        return `${trimmed} | `;
      case 'a': {
        const href = el.getAttribute('href');
        if (href && /^https?:\/\//i.test(href) && href !== trimmed && trimmed.length <= 160) {
          return `[${trimmed}](${href})`;
        }
        return trimmed;
      }
      default:
        return inner;
    }
  };

  return normalizeMarkdown(walk(root));
}

function htmlToCleanMarkdown(html: string): string {
  const parser = new DOMParser();
  const doc = parser.parseFromString(html, 'text/html');
  return extractCleanMarkdownFromRoot(doc.body, { stripBoilerplate: false });
}

function countWords(text: string): number {
  const cjk = (text.match(/[\u4e00-\u9fff]/g) || []).length;
  const latin = (text.replace(/[\u4e00-\u9fff]+/g, ' ').match(/[A-Za-z0-9_]+/g) || []).length;
  return cjk + latin;
}

function summarize(markdown: string): string {
  const firstPara = markdown
    .split(/\n{2,}/)
    .map((p) => p.replace(/^#+\s+/, '').trim())
    .find((p) => p.length >= 24 && !p.startsWith('```'));
  const base = (firstPara || markdown).replace(/\s+/g, ' ').trim();
  return base.length > 260 ? `${base.slice(0, 259)}…` : base;
}

function looksLikeCodeOrScriptLeak(text: string): boolean {
  const sample = text.trim();
  if (!sample) return true;
  const unfenced = sample.replace(/```[\s\S]*?```/g, ' ').trim();
  if (!unfenced) return false;
  if (
    /(?:window\.__INITIAL_STATE__|__NEXT_DATA__|self\.__next_f\.push|webpackChunk|@media\s*\([^)]+\)\s*\{|function\s*\([^)]*\)\s*\{[^}]{20,}\})/.test(
      unfenced,
    )
  ) {
    return true;
  }
  const braces = (unfenced.match(/[{}]/g) || []).length;
  if (unfenced.length >= 120 && braces / unfenced.length > 0.08 && !/[\u4e00-\u9fff]{10,}/.test(unfenced)) {
    return true;
  }
  return false;
}

function collectVisibleScopes(doc: Document): Array<Document | ShadowRoot> {
  const scopes: Array<Document | ShadowRoot> = [doc];
  const seen = new Set<ShadowRoot>();
  const scan = (scope: Document | ShadowRoot): void => {
    if (scopes.length >= 40) return;
    const allEls = scope.querySelectorAll('*');
    for (const el of Array.from(allEls)) {
      if (scopes.length >= 40) return;
      const sr = (el as HTMLElement).shadowRoot;
      if (!sr || seen.has(sr)) continue;
      if (hasHiddenOrSkippedAncestor(el)) continue;
      seen.add(sr);
      scopes.push(sr);
      scan(sr);
    }
  };
  scan(doc);
  return scopes;
}

function queryVisibleInScopes(
  scopes: Array<Document | ShadowRoot>,
  selector: string,
  maxNodes = 60,
): Element[] {
  const out: Element[] = [];
  const seen = new Set<Element>();
  for (const scope of scopes) {
    if (out.length >= maxNodes) break;
    try {
      for (const match of Array.from(scope.querySelectorAll(selector))) {
        if (!seen.has(match) && !hasHiddenOrSkippedAncestor(match)) {
          seen.add(match);
          out.push(match);
          if (out.length >= maxNodes) break;
        }
      }
    } catch {
      // Ignore unsupported selectors
    }
  }
  return out;
}

function dropNestedElements(nodes: Element[]): Element[] {
  if (nodes.length <= 1) return nodes;
  const set = new Set(nodes);
  return nodes.filter((el) => {
    let p = el.parentElement;
    while (p) {
      if (set.has(p)) return false;
      p = p.parentElement;
    }
    return true;
  });
}

function extractPageMeta(doc: Document, url: string): PageMeta {
  const metaContent = (selectors: string[]): string => {
    for (const sel of selectors) {
      const val = doc.querySelector(sel)?.getAttribute('content')?.trim();
      if (val) return val;
    }
    return '';
  };
  const h1 = doc.querySelector('h1')?.textContent?.replace(/\s+/g, ' ').trim() || '';
  const ogTitle = metaContent(['meta[property="og:title"]', 'meta[name="twitter:title"]']);
  const docTitle = (doc.title || '').trim();
  const title = (ogTitle && ogTitle.length >= 4 ? ogTitle : docTitle || h1 || url).slice(0, 220);
  const description = metaContent([
    'meta[property="og:description"]',
    'meta[name="description"]',
    'meta[name="twitter:description"]',
  ]);
  const author = metaContent(['meta[name="author"]', 'meta[property="article:author"]']) || undefined;
  const site = metaContent(['meta[property="og:site_name"]']) || undefined;
  return { title, description, author, site };
}

function extractJsonLdArticle(doc: Document): JsonLdArticle | null {
  const scripts = Array.from(doc.querySelectorAll('script[type="application/ld+json"]')).slice(0, 8);
  const candidates: Record<string, unknown>[] = [];
  const collect = (node: unknown): void => {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      for (const item of node) collect(item);
      return;
    }
    const rec = node as Record<string, unknown>;
    candidates.push(rec);
    if (Array.isArray(rec['@graph'])) {
      for (const g of rec['@graph']) collect(g);
    }
  };
  for (const s of scripts) {
    const raw = (s.textContent || '').trim();
    if (!raw || raw.length > 500_000) continue;
    try {
      collect(JSON.parse(raw));
    } catch {
      // Malformed JSON-LD
    }
  }
  let best: JsonLdArticle | null = null;
  let bestLen = 0;
  for (const c of candidates) {
    const rawBody =
      (typeof c.articleBody === 'string' && c.articleBody) ||
      (typeof c.text === 'string' && c.text) ||
      '';
    const body = rawBody.replace(/\s+/g, ' ').trim();
    if (body.length > bestLen) {
      bestLen = body.length;
      const authorObj = c.author;
      let author: string | undefined;
      if (typeof authorObj === 'string') author = authorObj.trim() || undefined;
      else if (authorObj && typeof authorObj === 'object' && !Array.isArray(authorObj)) {
        const n = (authorObj as Record<string, unknown>).name;
        if (typeof n === 'string' && n.trim()) author = n.trim();
      }
      const pub = c.publisher;
      let site: string | undefined;
      if (pub && typeof pub === 'object' && !Array.isArray(pub)) {
        const n = (pub as Record<string, unknown>).name;
        if (typeof n === 'string' && n.trim()) site = n.trim();
      }
      best = {
        title: typeof c.headline === 'string' ? c.headline.trim() : undefined,
        body,
        description: typeof c.description === 'string' ? c.description.trim() : undefined,
        author,
        site,
      };
    }
  }
  return best && bestLen >= 60 ? best : null;
}

function extractFromSpaContainers(doc: Document): SpaCandidate {
  const scopes = collectVisibleScopes(doc);
  let bestSpecific = '';

  // 1. Multi-node threads/conversations (deduplicating nested elements)
  for (const sel of MULTI_NODE_SELECTORS) {
    const nodes = dropNestedElements(queryVisibleInScopes(scopes, sel, 60));
    if (!nodes.length) continue;
    const chunks: string[] = [];
    for (const node of nodes) {
      const role = node.getAttribute('data-message-author-role');
      const md = extractCleanMarkdownFromRoot(node, { stripBoilerplate: true });
      if (!md || md.length < 4) continue;
      chunks.push(role ? `**${role}**: ${md}` : md);
    }
    if (!chunks.length) continue;
    const joined = normalizeMarkdown(chunks.join('\n\n'));
    if (!looksLikeCodeOrScriptLeak(joined) && joined.length > bestSpecific.length) {
      bestSpecific = joined;
    }
  }

  // 2. High-precision editorial/article containers
  for (const sel of SPECIFIC_ARTICLE_SELECTORS) {
    const nodes = queryVisibleInScopes(scopes, sel, 10);
    for (const node of nodes) {
      const md = extractCleanMarkdownFromRoot(node, { stripBoilerplate: true });
      if (md.length < 40 || looksLikeCodeOrScriptLeak(md)) continue;
      if (md.length > bestSpecific.length) {
        bestSpecific = md;
      }
    }
  }

  if (bestSpecific.length >= 150) {
    return { markdown: bestSpecific, specific: true };
  }

  // 3. Broader layout fallbacks only if specific article selectors were sparse
  let bestGeneric = '';
  for (const sel of GENERIC_MAIN_SELECTORS) {
    const nodes = queryVisibleInScopes(scopes, sel, 6);
    for (const node of nodes) {
      const md = extractCleanMarkdownFromRoot(node, { stripBoilerplate: true });
      if (md.length < 40 || looksLikeCodeOrScriptLeak(md)) continue;
      if (md.length > bestGeneric.length) {
        bestGeneric = md;
      }
    }
  }

  if (bestSpecific.length >= 40 && bestSpecific.length >= bestGeneric.length * 0.6) {
    return { markdown: bestSpecific, specific: true };
  }
  return { markdown: bestGeneric || bestSpecific, specific: Boolean(bestSpecific && !bestGeneric) };
}

function cloneSanitizedDocument(doc: Document): Document {
  const clone = doc.cloneNode(true) as Document;
  for (const id of OWN_EXTENSION_IDS) {
    clone.getElementById?.(id)?.remove();
  }
  return clone;
}

export function extractPageArticle(doc: Document, url: string): ExtractedArticle {
  const meta = extractPageMeta(doc, url);
  const fallbackTitle = meta.title;

  // Pre-compute live-DOM SPA/Shadow-DOM candidate before cloneNode(true) loses ShadowRoots
  const spaCand = extractFromSpaContainers(doc);
  const spaSafe = spaCand.markdown ? redactInlineSecrets(spaCand.markdown).slice(0, MAX_EXTRACTED_CHARS) : '';

  // 1. Primary: Defuddle
  try {
    const clone = cloneSanitizedDocument(doc);
    const defuddle = new Defuddle(clone, { url, markdown: true } as Record<string, unknown>);
    const res = defuddle.parse() as {
      title?: string;
      content?: string;
      description?: string;
      author?: string;
      site?: string;
    };
    if (res && typeof res.content === 'string' && res.content.trim().length >= 80) {
      const cleaned = res.content.includes('<') && !res.content.includes('\n#')
        ? htmlToCleanMarkdown(res.content)
        : normalizeMarkdown(res.content);
      const safe = redactInlineSecrets(cleaned).slice(0, MAX_EXTRACTED_CHARS);
      const severelyTruncated = spaCand.specific && spaSafe.length >= 400 && safe.length < spaSafe.length * 0.35;
      if (safe.length >= 80 && !looksLikeCodeOrScriptLeak(safe) && !severelyTruncated) {
        return {
          title: (res.title || fallbackTitle).trim().slice(0, 220),
          markdown: safe,
          summary: redactInlineSecrets(res.description || meta.description || summarize(safe)).slice(0, 280),
          author: res.author || meta.author,
          site: res.site || meta.site,
          extractor: 'defuddle',
          wordCount: countWords(safe),
        };
      }
    }
  } catch {
    // Fall through to Readability
  }

  // 2. Fallback: Mozilla Readability
  try {
    const clone = cloneSanitizedDocument(doc);
    const article = new Readability(clone).parse();
    if (article && article.content && article.content.trim().length >= 60) {
      const md = redactInlineSecrets(htmlToCleanMarkdown(article.content)).slice(
        0,
        MAX_EXTRACTED_CHARS,
      );
      const severelyTruncated = spaCand.specific && spaSafe.length >= 400 && md.length < spaSafe.length * 0.35;
      if (md.length >= 40 && !looksLikeCodeOrScriptLeak(md) && !severelyTruncated) {
        return {
          title: (article.title || fallbackTitle).trim().slice(0, 220),
          markdown: md,
          summary: redactInlineSecrets(article.excerpt || meta.description || summarize(md)).slice(0, 280),
          author: article.byline || meta.author,
          site: article.siteName || meta.site,
          extractor: 'readability',
          wordCount: countWords(md),
        };
      }
    }
  } catch {
    // Fall through to structured SPA / Shadow DOM extractor
  }

  // 3. Structured SPA & Shadow-DOM container extractor
  if (spaSafe.length >= 40) {
    return {
      title: fallbackTitle,
      markdown: spaSafe,
      summary: redactInlineSecrets(meta.description || summarize(spaSafe)).slice(0, 280),
      author: meta.author,
      site: meta.site,
      extractor: 'spa_container',
      wordCount: countWords(spaSafe),
    };
  }

  // 4. Structured JSON-LD articleBody fallback (SSR news/blog/paywall schemas)
  const ld = extractJsonLdArticle(doc);
  if (ld && ld.body && ld.body.length >= 60) {
    const safe = redactInlineSecrets(ld.body).slice(0, MAX_EXTRACTED_CHARS);
    return {
      title: (ld.title || fallbackTitle).trim().slice(0, 220),
      markdown: safe,
      summary: redactInlineSecrets(ld.description || meta.description || summarize(safe)).slice(0, 280),
      author: ld.author || meta.author,
      site: ld.site || meta.site,
      extractor: 'json_ld',
      wordCount: countWords(safe),
    };
  }

  // 5. Final fallback: cleaned visible DOM (NEVER raw textContent with scripts/styles!)
  let cleanedBody = extractCleanMarkdownFromRoot(doc.body, { stripBoilerplate: true });
  if (cleanedBody.length < 40 && doc.body) {
    cleanedBody = extractCleanMarkdownFromRoot(doc.body, { stripBoilerplate: false });
  }
  if (cleanedBody.length < 40 && meta.description.length >= 40) {
    cleanedBody = cleanedBody ? `${cleanedBody}\n\n${meta.description}` : meta.description;
  }
  const safe = redactInlineSecrets(cleanedBody).slice(0, MAX_EXTRACTED_CHARS);
  return {
    title: fallbackTitle,
    markdown: safe,
    summary: redactInlineSecrets(meta.description || summarize(safe)).slice(0, 280),
    author: meta.author,
    site: meta.site,
    extractor: 'dom_fallback',
    wordCount: countWords(safe),
  };
}
