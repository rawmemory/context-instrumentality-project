/**
 * Resilient multi-tier page Markdown extractor (REC-246 / REC-287):
 *   0. Native Markdown First:
 *      - Direct `text/markdown` documents, raw `.md` `<pre>` views, or embedded raw Markdown sources
 *      - Same-origin `<link rel="alternate" type="text/markdown">` safe zero-cookie fetch (`extractPageArticleAsync`)
 *      - Single-document rendered Markdown views (`.markdown-body`, wiki/README/blob views) -> `dom_markdown`
 *   1. Primary: `defuddle` + full-fidelity GFM HTML-to-Markdown conversion (preserving H1-H6, tables, nested lists, tasks, code langs, links, images)
 *   2. Fallback: `@mozilla/readability` + full-fidelity GFM HTML-to-Markdown conversion
 *   3. Structured SPA & Shadow-DOM container extractor (live DOM, preserves open ShadowRoots & `<slot>`)
 *   4. Structured metadata fallback: JSON-LD `articleBody` / `text`
 *   5. Final fallback: cleaned visible DOM Markdown (`dom_markdown` — NEVER raw `document.body.textContent`
 *      which leaks `<script>` / `<style>` / `__NEXT_DATA__` payloads)
 */

import Defuddle from 'defuddle';
import { Readability } from '@mozilla/readability';
import {
  containsInlineSecret,
  isDomainBlocked,
  isSensitiveQueryParam,
  redactInlineSecrets,
} from './sanitizer';
import type { ContentFormat, ExtractorKind } from './types';

export type { ContentFormat, ExtractorKind };

export interface ExtractedArticle {
  title: string;
  markdown: string;
  summary: string;
  author?: string;
  site?: string;
  format: ContentFormat;
  extractor: ExtractorKind;
  wordCount: number;
  markdownSourceUrl?: string;
}

const MAX_EXTRACTED_CHARS = 60_000;
const MAX_ALTERNATE_FETCH_CHARS = 250_000;
const DEFAULT_ALTERNATE_TIMEOUT_MS = 2_500;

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

// Single-document rendered Markdown views (code-hosting README/blob/wiki & docs sites)
const RENDERED_MARKDOWN_SELECTORS: readonly string[] = [
  '#readme article.markdown-body',
  '#repo-content-turbo-frame article.markdown-body',
  '.blob-wrapper .markdown-body',
  '.wiki-content .markdown-body',
  '.file-holder .md',
  '[data-testid="markdown-body"]',
  'article.markdown-body',
  '.markdown-body',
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

const UNSAFE_URL_SCHEMES = new Set(['javascript:', 'data:', 'vbscript:', 'file:', 'blob:', 'about:']);
const MARKDOWN_MEDIA_TYPES = new Set(['text/markdown', 'text/x-markdown']);
const DECORATIVE_ALT_WORDS = new Set([
  'icon',
  'logo',
  'spacer',
  'pixel',
  'tracking',
  'bullet',
  'divider',
  'dot',
  'badge',
]);
const TRACKER_IMG_FILENAME_RE =
  /(?:^|\/)(?:1x1|0x0|spacer|blank|clear|pixel|beacon|px)\.(?:gif|png|jpe?g|webp|svg)$/i;
const LANG_CLASS_RE = /(?:^|\s)(?:language|lang)-([a-z0-9_+#.-]+)/i;
const GH_HIGHLIGHT_LANG_RE = /(?:^|\s)highlight-source-([a-z0-9_+#.-]+)/i;
const FENCE_LINE_RE = /^([ \t]*)(`{3,}|~{3,})(.*)$/;
const LIST_LINE_RE = /^([ \t]*)(?:[-*+]|\d+\.)\s+/;
const BLOCKQUOTE_LINE_RE = /^([ \t]*)>(?:\s|$)/;
const TABLE_LINE_RE = /^\|.*\|$/;
const FRONTMATTER_RE = /^---[ \t]*\n([\s\S]{1,2000}?)\n---[ \t]*(?:\n|$)/;
const FRONTMATTER_KV_RE = /^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$/;
const MD_H1_RE = /^#[ \t]+(.+?)[ \t]*#*$/;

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

function looksLikeHtmlDocument(text: string): boolean {
  const head = (text || '').trimStart().slice(0, 256).toLowerCase();
  return (
    head.startsWith('<!doctype html') ||
    head.startsWith('<html') ||
    head.startsWith('<head') ||
    head.startsWith('<body')
  );
}

export function normalizeMarkdown(raw: string): string {
  const lines = (raw || '').replace(/\r\n?/g, '\n').split('\n');
  const out: string[] = [];
  let inFence = false;
  let fenceChar = '';
  let fenceLen = 0;

  for (const ln of lines) {
    if (inFence) {
      out.push(ln.trimEnd());
      const fm = FENCE_LINE_RE.exec(ln);
      if (fm && fm[2][0] === fenceChar && fm[2].length >= fenceLen && !fm[3].trim()) {
        inFence = false;
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }

    const fm = FENCE_LINE_RE.exec(ln);
    if (fm) {
      inFence = true;
      fenceChar = fm[2][0];
      fenceLen = fm[2].length;
      const lead = fm[1].replace(/\t/g, '  ');
      const info = fm[3].trim();
      out.push(`${lead}${fm[2]}${info}`);
      continue;
    }

    const expanded = ln.replace(/\t/g, '  ').trimEnd();
    if (!expanded.trim()) {
      if (out.length > 0 && out[out.length - 1] !== '') {
        out.push('');
      }
      continue;
    }

    if (LIST_LINE_RE.test(expanded)) {
      const leadLen = expanded.length - expanded.trimStart().length;
      const body = expanded.slice(leadLen).replace(/[ \t]{2,}/g, ' ');
      out.push(`${' '.repeat(leadLen)}${body}`);
      continue;
    }

    if (BLOCKQUOTE_LINE_RE.test(expanded)) {
      const leadLen = expanded.length - expanded.trimStart().length;
      out.push(`${' '.repeat(leadLen)}${expanded.slice(leadLen).trimEnd()}`);
      continue;
    }

    const stripped = expanded.trim();
    if (TABLE_LINE_RE.test(stripped)) {
      out.push(stripped);
      continue;
    }

    // Preserve indented continuation lines inside list items (including after blank lines)
    let prevNonEmpty = '';
    for (let i = out.length - 1; i >= 0; i--) {
      if (out[i]) {
        prevNonEmpty = out[i];
        break;
      }
    }
    if (
      expanded.startsWith('  ') &&
      prevNonEmpty &&
      (LIST_LINE_RE.test(prevNonEmpty) || prevNonEmpty.startsWith('  '))
    ) {
      const leadLen = expanded.length - expanded.trimStart().length;
      const body = expanded.slice(leadLen).replace(/[ \t]{2,}/g, ' ');
      out.push(`${' '.repeat(leadLen)}${body}`);
      continue;
    }

    const clean = stripped.replace(/[ \t]{2,}/g, ' ');
    const isStructural =
      clean.startsWith('#') ||
      clean.startsWith('>') ||
      clean.startsWith('|') ||
      clean === '---' ||
      clean === '***' ||
      clean === '___' ||
      LIST_LINE_RE.test(clean);
    if (!isStructural && out.length > 0 && out[out.length - 1] === clean && clean.length < 80) {
      continue;
    }
    out.push(clean);
  }

  return out
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function resolveDocumentBaseUrl(doc: Document | null | undefined, pageUrl: string): string {
  const cleanPage = (pageUrl || '').trim();
  const baseHref = doc?.querySelector?.('base[href]')?.getAttribute('href')?.trim() || '';
  if (baseHref) {
    try {
      const resolved = cleanPage ? new URL(baseHref, cleanPage) : new URL(baseHref);
      if (resolved.protocol === 'https:' || resolved.protocol === 'http:') {
        return resolved.href;
      }
    } catch {
      // Fall back to pageUrl
    }
  }
  if (cleanPage) return cleanPage;
  const docUrl = (doc?.URL || '').trim();
  if (/^https?:\/\//i.test(docUrl)) return docUrl;
  return '';
}

function resolveSafeUrl(rawHref: string | null, baseUrl: string, opts: { httpsOnly?: boolean } = {}): string | null {
  const href = (rawHref || '').trim();
  if (!href || href.startsWith('#')) return null;
  if (/[\x00-\x1f\x7f]/.test(href)) return null;

  const schemeMatch = /^([a-z][a-z0-9+.-]*:)/i.exec(href);
  if (schemeMatch && UNSAFE_URL_SCHEMES.has(schemeMatch[1].toLowerCase())) {
    return null;
  }

  let parsed: URL;
  try {
    parsed = baseUrl ? new URL(href, baseUrl) : new URL(href);
  } catch {
    return null;
  }
  if (opts.httpsOnly) {
    if (parsed.protocol !== 'https:') return null;
  } else if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    return null;
  }
  if (!parsed.hostname) return null;
  parsed.username = '';
  parsed.password = '';
  return parsed.href.replace(/ /g, '%20').replace(/\(/g, '%28').replace(/\)/g, '%29');
}

function wrapInlineMarker(marker: string, inner: string): string {
  if (!inner || !inner.trim()) return inner;
  const lead = inner.match(/^\s*/)?.[0] || '';
  const trail = inner.match(/\s*$/)?.[0] || '';
  const core = inner.trim();
  if (!core) return inner;
  return `${lead}${marker}${core}${marker}${trail}`;
}

function formatInlineCode(raw: string): string {
  const cleaned = raw.replace(/\s+/g, ' ').trim();
  if (!cleaned) return '';
  let maxRun = 0;
  for (const m of cleaned.matchAll(/`+/g)) {
    if (m[0].length > maxRun) maxRun = m[0].length;
  }
  const fence = '`'.repeat(maxRun + 1);
  if (cleaned.startsWith('`') || cleaned.endsWith('`')) {
    return `${fence} ${cleaned} ${fence}`;
  }
  return `${fence}${cleaned}${fence}`;
}

function extractRawCodeText(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) {
    return node.textContent || '';
  }
  if (node.nodeType !== Node.ELEMENT_NODE && node.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) {
    return '';
  }
  if (node.nodeType === Node.ELEMENT_NODE) {
    const el = node as Element;
    const tag = el.tagName.toLowerCase();
    if (tag === 'br') return '\n';
    if (SKIP_TAGS.has(tag) || isElementHidden(el)) return '';
  }
  const parts: string[] = [];
  for (const ch of Array.from(node.childNodes)) {
    parts.push(extractRawCodeText(ch));
  }
  return parts.join('');
}

function detectCodeLanguage(preEl: Element): string {
  const codeEl = preEl.querySelector('code');
  const candidates: Array<Element | null> = [
    codeEl,
    preEl,
    preEl.closest?.('[class*="highlight-source-"]') ?? null,
    preEl.parentElement,
  ];
  for (const el of candidates) {
    if (!el) continue;
    for (const attr of ['data-lang', 'data-language', 'data-code-language']) {
      const val = (el.getAttribute(attr) || '').trim();
      if (val && /^[a-z0-9_+#.-]{1,32}$/i.test(val)) {
        return val.toLowerCase();
      }
    }
    const cls = typeof el.className === 'string' ? el.className : el.getAttribute('class') || '';
    if (cls) {
      const m = LANG_CLASS_RE.exec(cls);
      if (m) return m[1].toLowerCase();
      const gm = GH_HIGHLIGHT_LANG_RE.exec(cls);
      if (gm) return gm[1].toLowerCase();
    }
  }
  return '';
}

function parsePxDimension(el: Element, key: 'width' | 'height'): number | null {
  const attrVal = (el.getAttribute(key) || '').trim().toLowerCase();
  if (attrVal) {
    const m = /^(\d+(?:\.\d+)?)(?:px)?$/.exec(attrVal);
    if (m) {
      const n = Number(m[1]);
      if (Number.isFinite(n)) return n;
    }
  }
  const style = el.getAttribute('style') || '';
  if (style) {
    const re =
      key === 'width'
        ? /(?:^|;)\s*width\s*:\s*(\d+(?:\.\d+)?)\s*px\b/i
        : /(?:^|;)\s*height\s*:\s*(\d+(?:\.\d+)?)\s*px\b/i;
    const sm = re.exec(style);
    if (sm) {
      const n = Number(sm[1]);
      if (Number.isFinite(n)) return n;
    }
  }
  return null;
}

function renderImageElement(el: Element, baseUrl: string): string {
  const role = (el.getAttribute('role') || '').trim().toLowerCase();
  if (role === 'presentation' || role === 'none') return '';
  const alt = (el.getAttribute('alt') || '').replace(/\s+/g, ' ').trim();
  if (alt.length < 2) return '';

  const w = parsePxDimension(el, 'width');
  const h = parsePxDimension(el, 'height');
  if ((w !== null && w <= 3) || (h !== null && h <= 3)) return '';
  if (w !== null && h !== null && w <= 24 && h <= 24) return '';

  let src = (el.getAttribute('src') || '').trim();
  if (!src || src.toLowerCase().startsWith('data:')) {
    for (const lazyAttr of ['data-src', 'data-original', 'data-lazy-src']) {
      const cand = (el.getAttribute(lazyAttr) || '').trim();
      if (cand && !cand.toLowerCase().startsWith('data:')) {
        src = cand;
        break;
      }
    }
  }

  const safeSrc = resolveSafeUrl(src, baseUrl, { httpsOnly: true });
  if (!safeSrc) return '';
  try {
    const pathname = new URL(safeSrc).pathname;
    if (TRACKER_IMG_FILENAME_RE.test(pathname)) return '';
  } catch {
    return '';
  }

  if (DECORATIVE_ALT_WORDS.has(alt.toLowerCase()) && (w === null || w < 48) && (h === null || h < 48)) {
    return '';
  }

  const cleanAlt = redactInlineSecrets(alt)
    .replace(/\[/g, '\\[')
    .replace(/\]/g, '\\]')
    .slice(0, 200);
  return `![${cleanAlt}](${safeSrc})`;
}

function cellAlignment(cell: Element): 'left' | 'center' | 'right' | '' {
  const align = (cell.getAttribute('align') || '').trim().toLowerCase();
  if (align === 'left' || align === 'center' || align === 'right') return align;
  const style = cell.getAttribute('style') || '';
  const m = /text-align\s*:\s*(left|center|right)\b/i.exec(style);
  if (m) return m[1].toLowerCase() as 'left' | 'center' | 'right';
  return '';
}

function collectDirectTableRows(tableEl: Element): { rows: Element[]; hasTh: boolean } {
  const rows: Element[] = [];
  let hasTh = false;
  const visit = (parent: Element): void => {
    for (const ch of Array.from(parent.children)) {
      const tag = ch.tagName.toLowerCase();
      if (tag === 'tr') {
        rows.push(ch);
        if (Array.from(ch.children).some((c) => c.tagName.toLowerCase() === 'th')) {
          hasTh = true;
        }
      } else if (tag === 'thead' || tag === 'tbody' || tag === 'tfoot') {
        visit(ch);
      }
    }
  };
  visit(tableEl);
  return { rows, hasTh };
}

function findLeadingCheckbox(liEl: Element): { checked: boolean; inputEl: Element } | null {
  const checkNodeList = (parent: Element): { checked: boolean; inputEl: Element } | null => {
    for (const ch of Array.from(parent.childNodes)) {
      if (ch.nodeType === Node.TEXT_NODE) {
        if ((ch.textContent || '').trim()) return null;
        continue;
      }
      if (ch.nodeType !== Node.ELEMENT_NODE) continue;
      const el = ch as Element;
      const tag = el.tagName.toLowerCase();
      if (tag === 'input' && (el.getAttribute('type') || '').toLowerCase() === 'checkbox') {
        const checked = el.hasAttribute('checked') || Boolean((el as HTMLInputElement).checked);
        return { checked, inputEl: el };
      }
      if (tag === 'p' || tag === 'label' || tag === 'span' || tag === 'div') {
        return checkNodeList(el);
      }
      return null;
    }
    return null;
  };
  return checkNodeList(liEl);
}

export function extractCleanMarkdownFromRoot(
  root: Node | null | undefined,
  opts: { stripBoilerplate?: boolean; baseUrl?: string } = {},
): string {
  if (!root) return '';
  const stripBoilerplate = opts.stripBoilerplate !== false;
  const ownerDoc = root.nodeType === Node.DOCUMENT_NODE ? (root as Document) : root.ownerDocument;
  const baseUrl = resolveDocumentBaseUrl(ownerDoc, opts.baseUrl || '');
  const consumedCheckboxes = new WeakSet<Element>();

  const walkChildren = (parent: Node): string => {
    const parts: string[] = [];
    for (const child of Array.from(parent.childNodes)) {
      const piece = walk(child);
      if (piece) parts.push(piece);
    }
    return parts.join('');
  };

  const renderTable = (tableEl: Element): string => {
    const { rows, hasTh } = collectDirectTableRows(tableEl);
    const role = (tableEl.getAttribute('role') || '').trim().toLowerCase();
    if ((role === 'presentation' || role === 'none') && !hasTh) {
      return `\n\n${walkChildren(tableEl).trim()}\n\n`;
    }
    if (rows.length === 0) return '';

    const parsedRows: Array<Array<{ text: string; align: 'left' | 'center' | 'right' | '' }>> = [];
    for (const tr of rows) {
      const cells: Array<{ text: string; align: 'left' | 'center' | 'right' | '' }> = [];
      for (const cell of Array.from(tr.children)) {
        const ctag = cell.tagName.toLowerCase();
        if (ctag !== 'td' && ctag !== 'th') continue;
        const rawCell = walkChildren(cell);
        const cellLines = rawCell
          .replace(/\r\n?/g, '\n')
          .split('\n')
          .map((ln) => ln.replace(/[ \t]+/g, ' ').trim())
          .filter(Boolean);
        const escaped = cellLines.join('<br>').replace(/(?<!\\)\|/g, '\\|');
        cells.push({ text: escaped, align: cellAlignment(cell) });
      }
      if (cells.length > 0) parsedRows.push(cells);
    }

    if (parsedRows.length === 0 || parsedRows.every((r) => r.every((c) => !c.text))) {
      return '';
    }

    const colCount = Math.max(...parsedRows.map((r) => r.length));
    const padRow = (r: Array<{ text: string; align: 'left' | 'center' | 'right' | '' }>) => {
      const padded = [...r];
      while (padded.length < colCount) padded.push({ text: '', align: '' });
      return padded;
    };

    const header = padRow(parsedRows[0]);
    const second = parsedRows.length > 1 ? padRow(parsedRows[1]) : null;
    const aligns: string[] = [];
    for (let i = 0; i < colCount; i++) {
      const al = header[i].align || second?.[i]?.align || '';
      if (al === 'left') aligns.push(':---');
      else if (al === 'center') aligns.push(':---:');
      else if (al === 'right') aligns.push('---:');
      else aligns.push('---');
    }

    const mdLines: string[] = [
      `| ${header.map((c) => c.text).join(' | ')} |`,
      `| ${aligns.join(' | ')} |`,
    ];
    for (let i = 1; i < parsedRows.length; i++) {
      const row = padRow(parsedRows[i]);
      mdLines.push(`| ${row.map((c) => c.text).join(' | ')} |`);
    }
    return `\n\n${mdLines.join('\n')}\n\n`;
  };

  const renderList = (listEl: Element, indent: string): string => {
    const ordered = listEl.tagName.toLowerCase() === 'ol';
    const rawStart = ordered ? Number.parseInt(listEl.getAttribute('start') || '', 10) : 1;
    let idx = Number.isFinite(rawStart) && rawStart > 0 ? rawStart : 1;
    const lines: string[] = [];

    for (const ch of Array.from(listEl.children)) {
      const ctag = ch.tagName.toLowerCase();
      if (ctag === 'ul' || ctag === 'ol') {
        const nested = renderList(ch, `${indent}  `);
        if (nested) lines.push(nested);
        continue;
      }
      if (ctag !== 'li') {
        const piece = walk(ch).trim();
        if (piece) lines.push(`${indent}${piece}`);
        continue;
      }
      if (isElementHidden(ch)) continue;

      const cb = findLeadingCheckbox(ch);
      if (cb) consumedCheckboxes.add(cb.inputEl);

      let marker: string;
      let childIndent: string;
      if (cb) {
        marker = cb.checked ? '- [x] ' : '- [ ] ';
        childIndent = `${indent}  `;
      } else if (ordered) {
        marker = `${idx}. `;
        idx += 1;
        childIndent = `${indent}${' '.repeat(marker.length)}`;
      } else {
        marker = '- ';
        childIndent = `${indent}  `;
      }

      const textParts: string[] = [];
      const nestedBlocks: string[] = [];
      for (const itemChild of Array.from(ch.childNodes)) {
        if (itemChild.nodeType === Node.ELEMENT_NODE) {
          const itag = (itemChild as Element).tagName.toLowerCase();
          if (itag === 'ul' || itag === 'ol') {
            const sub = renderList(itemChild as Element, childIndent);
            if (sub) nestedBlocks.push(sub);
            continue;
          }
        }
        const piece = walk(itemChild);
        if (piece) textParts.push(piece);
      }

      const body = normalizeMarkdown(textParts.join(''));
      if (body) {
        const bodyLines = body.split('\n');
        lines.push(`${indent}${marker}${bodyLines[0]}`);
        for (let i = 1; i < bodyLines.length; i++) {
          const extra = bodyLines[i];
          lines.push(extra.trim() ? `${childIndent}${extra}` : '');
        }
      } else if (nestedBlocks.length > 0 || cb) {
        lines.push(`${indent}${marker}`.trimEnd());
      }
      lines.push(...nestedBlocks);
    }

    const joined = lines.join('\n').replace(/^\n+|\n+$/g, '');
    if (!joined) return '';
    return indent ? joined : `\n\n${joined}\n\n`;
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
    if (tag === 'input' && consumedCheckboxes.has(el)) return '';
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

    if (tag === 'img') {
      return renderImageElement(el, baseUrl);
    }
    if (tag === 'pre') {
      const code = extractRawCodeText(el).replace(/\r\n?/g, '\n').replace(/^\n+|\n+$/g, '');
      if (!code.trim()) return '';
      const lang = detectCodeLanguage(el);
      let maxTicks = 0;
      for (const m of code.matchAll(/`+/g)) {
        if (m[0].length > maxTicks) maxTicks = m[0].length;
      }
      const fence = '`'.repeat(Math.max(3, maxTicks + 1));
      return `\n\n${fence}${lang}\n${code.trimEnd()}\n${fence}\n\n`;
    }
    if (tag === 'code') {
      return formatInlineCode(extractRawCodeText(el));
    }
    if (tag === 'br') {
      return '\n';
    }
    if (tag === 'hr') {
      return '\n\n---\n\n';
    }
    if (tag === 'table') {
      return renderTable(el);
    }
    if (tag === 'ul' || tag === 'ol') {
      return renderList(el, '');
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

    switch (tag) {
      case 'strong':
      case 'b':
        return wrapInlineMarker('**', inner);
      case 'em':
      case 'i':
        return wrapInlineMarker('*', inner);
      case 'del':
      case 's':
      case 'strike':
        return wrapInlineMarker('~~', inner);
      case 'a': {
        const label = inner.replace(/\s+/g, ' ').trim();
        if (!label) return '';
        const safeHref = resolveSafeUrl(el.getAttribute('href'), baseUrl, { httpsOnly: false });
        if (safeHref && safeHref !== label && label.length <= 240) {
          const lead = /^\s/.test(inner) ? ' ' : '';
          const trail = /\s$/.test(inner) ? ' ' : '';
          return `${lead}[${label}](${safeHref})${trail}`;
        }
        return inner;
      }
      default:
        break;
    }

    const trimmed = inner.trim();
    if (!trimmed) return '';

    switch (tag) {
      case 'h1':
      case 'h2':
      case 'h3':
      case 'h4':
      case 'h5':
      case 'h6': {
        const level = Number(tag[1]);
        const single = trimmed.replace(/\s+/g, ' ').trim();
        return `\n\n${'#'.repeat(level)} ${single}\n\n`;
      }
      case 'p':
      case 'div':
      case 'section':
      case 'article':
      case 'main':
      case 'header':
      case 'figcaption':
      case 'figure':
      case 'dl':
      case 'dt':
      case 'dd':
        return `\n\n${trimmed}\n\n`;
      case 'blockquote': {
        const normInner = normalizeMarkdown(trimmed);
        if (!normInner) return '';
        const bq = normInner
          .split('\n')
          .map((ln) => (ln.trim() ? `> ${ln}` : '>'))
          .join('\n');
        return `\n\n${bq}\n\n`;
      }
      case 'li':
        return `\n- ${trimmed}`;
      default:
        return inner;
    }
  };

  return normalizeMarkdown(walk(root));
}

function restoreDefuddleSemantics(parsedDoc: Document, sourceDoc?: Document): void {
  if (!sourceDoc) return;

  // 1. Restore Defuddle-demoted H1 (Defuddle rewrites <h1> -> <h2>)
  if (!parsedDoc.querySelector('h1')) {
    const visibleH1Texts = new Set<string>();
    for (const h1 of Array.from(sourceDoc.querySelectorAll('h1'))) {
      if (hasHiddenOrSkippedAncestor(h1)) continue;
      const txt = (h1.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
      if (txt) visibleH1Texts.add(txt);
    }
    if (visibleH1Texts.size > 0) {
      const firstH2 = parsedDoc.querySelector('h2');
      if (firstH2) {
        const h2Text = (firstH2.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
        if (visibleH1Texts.has(h2Text)) {
          const promoted = parsedDoc.createElement('h1');
          while (firstH2.firstChild) {
            promoted.appendChild(firstH2.firstChild);
          }
          firstH2.replaceWith(promoted);
        }
      }
    }
  }

  // 2. Restore `<ol start="N">` stripped by Defuddle's attribute sanitizer
  const olStartByFirstItem = new Map<string, string>();
  for (const ol of Array.from(sourceDoc.querySelectorAll('ol[start]'))) {
    if (hasHiddenOrSkippedAncestor(ol)) continue;
    const startVal = (ol.getAttribute('start') || '').trim();
    if (!/^\d+$/.test(startVal) || Number(startVal) <= 1) continue;
    const firstLi = ol.querySelector(':scope > li');
    const key = (firstLi?.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120).toLowerCase();
    if (key && !olStartByFirstItem.has(key)) {
      olStartByFirstItem.set(key, startVal);
    }
  }
  if (olStartByFirstItem.size > 0) {
    for (const ol of Array.from(parsedDoc.querySelectorAll('ol'))) {
      if (ol.hasAttribute('start')) continue;
      const firstLi = ol.querySelector(':scope > li');
      const key = (firstLi?.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120).toLowerCase();
      const restored = key ? olStartByFirstItem.get(key) : undefined;
      if (restored) ol.setAttribute('start', restored);
    }
  }
}

function htmlToCleanMarkdown(html: string, baseUrl = '', sourceDoc?: Document): string {
  const parser = new DOMParser();
  const doc = parser.parseFromString(html, 'text/html');
  restoreDefuddleSemantics(doc, sourceDoc);
  return extractCleanMarkdownFromRoot(doc.body, { stripBoilerplate: false, baseUrl });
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
    .find((p) => p.length >= 24 && !p.startsWith('```') && !p.startsWith('~~~') && !p.startsWith('|'));
  const base = (firstPara || markdown).replace(/\s+/g, ' ').trim();
  return base.length > 260 ? `${base.slice(0, 259)}…` : base;
}

function looksLikeCodeOrScriptLeak(text: string): boolean {
  const sample = text.trim();
  if (!sample) return true;
  const unfenced = sample.replace(/```[\s\S]*?```/g, ' ').replace(/~~~[\s\S]*?~~~/g, ' ').trim();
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

function parseFrontmatter(raw: string): { meta: Record<string, string>; body: string } {
  const m = FRONTMATTER_RE.exec(raw);
  if (!m) return { meta: {}, body: raw };
  const meta: Record<string, string> = {};
  let matched = 0;
  for (const line of m[1].split('\n')) {
    const s = line.trim();
    if (!s || s.startsWith('#')) continue;
    const kvm = FRONTMATTER_KV_RE.exec(s);
    if (!kvm) continue;
    matched += 1;
    const key = kvm[1].trim().toLowerCase();
    let val = kvm[2].trim();
    if (val.length >= 2 && val[0] === val[val.length - 1] && (val[0] === '"' || val[0] === "'")) {
      val = val.slice(1, -1).trim();
    }
    if (val && !(key in meta)) meta[key] = val;
  }
  if (matched === 0) return { meta: {}, body: raw };
  return { meta, body: raw.slice(m[0].length) };
}

function firstMarkdownHeading(md: string): string {
  let inFence = false;
  for (const ln of md.split('\n')) {
    const s = ln.trim();
    if (s.startsWith('```') || s.startsWith('~~~')) {
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;
    const m = MD_H1_RE.exec(s);
    if (m) return m[1].trim();
  }
  return '';
}

function buildNativeMarkdownArticle(
  rawMarkdown: string,
  meta: PageMeta,
  url: string,
  markdownSourceUrl?: string,
): ExtractedArticle | null {
  if (!rawMarkdown || looksLikeHtmlDocument(rawMarkdown)) return null;
  const text = rawMarkdown.replace(/\r\n?/g, '\n');
  const { meta: fm, body } = parseFrontmatter(text);
  const normalized = normalizeMarkdown(body);
  const safe = redactInlineSecrets(normalized).slice(0, MAX_EXTRACTED_CHARS).trim();
  if (safe.length < 40 || looksLikeCodeOrScriptLeak(safe)) return null;

  const h1Title = firstMarkdownHeading(safe);
  const title = redactInlineSecrets(fm.title || h1Title || meta.title || url).trim().slice(0, 220);
  const summarySrc = fm.description || fm.summary || meta.description || summarize(safe);
  return {
    title,
    markdown: safe,
    summary: redactInlineSecrets(summarySrc).replace(/\s+/g, ' ').trim().slice(0, 280),
    author: fm.author ? redactInlineSecrets(fm.author) : meta.author,
    site: fm.site || fm.site_name || meta.site,
    format: 'markdown',
    extractor: 'native_markdown',
    wordCount: countWords(safe),
    ...(markdownSourceUrl ? { markdownSourceUrl } : {}),
  };
}

const PRIVATE_HOST_SUFFIXES = [
  '.local',
  '.localhost',
  '.internal',
  '.lan',
  '.home',
  '.corp',
  '.intranet',
  '.arpa',
];

const BENIGN_TRACKING_PARAM_KEYS = new Set([
  'fbclid',
  'gclid',
  'dclid',
  'msclkid',
  'mc_cid',
  'mc_eid',
  'yclid',
  'spm',
  'spm_id_from',
  'vd_source',
  'from',
  'isappinstalled',
  'share_source',
  'ref',
  'ref_src',
  'ref_url',
]);

function isBenignTrackingParam(key: string, value: string): boolean {
  if (containsInlineSecret(value)) return false;
  const kl = key.toLowerCase();
  return kl.startsWith('utm_') || BENIGN_TRACKING_PARAM_KEYS.has(kl);
}

function isUrlEligibleForPublicNativeFetch(
  rawUrl: string,
  blockedDomains: string[] = [],
  opts: { allowTrackingParams?: boolean } = {},
): boolean {
  if (!rawUrl || isDomainBlocked(rawUrl, blockedDomains)) return false;
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return false;
  }
  if (parsed.protocol !== 'https:') return false;
  if (parsed.username || parsed.password) return false;
  if (parsed.port && parsed.port !== '443') return false;
  const host = parsed.hostname.toLowerCase().replace(/\.$/, '');
  if (!host || !host.includes('.') || PRIVATE_HOST_SUFFIXES.some((sfx) => host.endsWith(sfx))) {
    return false;
  }
  for (const [k, v] of parsed.searchParams.entries()) {
    if (opts.allowTrackingParams && isBenignTrackingParam(k, v)) {
      continue;
    }
    if (isSensitiveQueryParam(k, v)) return false;
  }
  return true;
}

export function findSameOriginMarkdownAlternates(
  doc: Document,
  pageUrl: string,
  blockedDomains: string[] = [],
): string[] {
  if (!isUrlEligibleForPublicNativeFetch(pageUrl, blockedDomains, { allowTrackingParams: true })) {
    return [];
  }
  let pageParsed: URL;
  try {
    pageParsed = new URL(pageUrl);
  } catch {
    return [];
  }

  const out: string[] = [];
  const links = Array.from(doc.querySelectorAll('link[rel][href]'));
  for (const link of links) {
    if (link.closest('template, noscript, svg, iframe')) continue;
    const relTokens = (link.getAttribute('rel') || '')
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);
    if (!relTokens.includes('alternate')) continue;
    const media = (link.getAttribute('type') || '').split(';', 1)[0].trim().toLowerCase();
    if (!MARKDOWN_MEDIA_TYPES.has(media)) continue;
    const href = (link.getAttribute('href') || '').trim();
    if (!href) continue;

    let resolved: URL;
    try {
      // Resolve strictly against pageUrl (never <base href>) to prevent base-tag origin hijacking
      resolved = new URL(href, pageUrl);
    } catch {
      continue;
    }
    if (resolved.protocol !== 'https:') continue;
    if (resolved.origin !== pageParsed.origin) continue;
    if (resolved.href === pageParsed.href) continue;
    if (!isUrlEligibleForPublicNativeFetch(resolved.href, blockedDomains)) continue;
    if (!out.includes(resolved.href)) {
      out.push(resolved.href);
      if (out.length >= 4) break;
    }
  }
  return out;
}

function isMarkdownDocumentPath(rawUrl: string): boolean {
  try {
    const pathname = new URL(rawUrl).pathname.toLowerCase();
    return /\.(?:md|markdown|mdx)$/.test(pathname);
  } catch {
    return false;
  }
}

function extractSyncNativeMarkdown(doc: Document, url: string, meta: PageMeta): ExtractedArticle | null {
  const ctype = (doc.contentType || '').split(';', 1)[0].trim().toLowerCase();
  const isMdPath = isMarkdownDocumentPath(url);

  // 1. Direct `text/markdown` document or raw `.md` file rendered by browser as single <pre>
  if (MARKDOWN_MEDIA_TYPES.has(ctype) || isMdPath) {
    const bodyChildren = doc.body ? Array.from(doc.body.children) : [];
    if (bodyChildren.length === 1 && bodyChildren[0].tagName.toLowerCase() === 'pre') {
      const rawText = bodyChildren[0].textContent || '';
      const built = buildNativeMarkdownArticle(rawText, meta, url);
      if (built) return built;
    }
    if (MARKDOWN_MEDIA_TYPES.has(ctype) && doc.body) {
      const rawText = doc.body.textContent || '';
      const built = buildNativeMarkdownArticle(rawText, meta, url);
      if (built) return built;
    }
  }

  // 2. Embedded `<script type="text/markdown">` source
  const mdScript = doc.querySelector('script[type="text/markdown"], script[type="text/x-markdown"]');
  if (mdScript?.textContent) {
    const built = buildNativeMarkdownArticle(mdScript.textContent, meta, url);
    if (built) return built;
  }

  // 3. Explicit raw Markdown view containers (e.g. GitHub `.md` code-view textarea or data-markdown-source)
  if (isMdPath) {
    const rawTextarea = doc.querySelector('#read-only-cursor-text-area, textarea[data-testid="read-only-cursor-text-area"]');
    if (rawTextarea) {
      const rawVal = (rawTextarea as HTMLTextAreaElement).value || rawTextarea.textContent || '';
      const built = buildNativeMarkdownArticle(rawVal, meta, url);
      if (built) return built;
    }
  }

  const rawAttrEl = doc.querySelector('[data-testid="raw-markdown"], [data-markdown-source]');
  if (rawAttrEl && !hasHiddenOrSkippedAncestor(rawAttrEl)) {
    const rawVal = rawAttrEl.getAttribute('data-markdown-source') || rawAttrEl.textContent || '';
    const built = buildNativeMarkdownArticle(rawVal, meta, url);
    if (built) return built;
  }

  return null;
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

function extractRenderedMarkdownContainer(
  doc: Document,
  baseUrl: string,
  meta: PageMeta,
): ExtractedArticle | null {
  // Multi-comment issue/PR threads should go through Defuddle / multi-node thread extraction
  const isMultiCommentThread =
    doc.querySelectorAll('[data-testid="issue-body-viewer"], .comment-body').length > 1;
  if (isMultiCommentThread) return null;

  const scopes = collectVisibleScopes(doc);
  for (const sel of RENDERED_MARKDOWN_SELECTORS) {
    const nodes = dropNestedElements(queryVisibleInScopes(scopes, sel, 4));
    if (nodes.length === 0) continue;
    if (sel === '.markdown-body' && nodes.length > 1) continue;
    const md = extractCleanMarkdownFromRoot(nodes[0], { stripBoilerplate: true, baseUrl });
    const safe = redactInlineSecrets(md).slice(0, MAX_EXTRACTED_CHARS).trim();
    if (safe.length >= 80 && !looksLikeCodeOrScriptLeak(safe)) {
      const h1Title = firstMarkdownHeading(safe);
      return {
        title: (h1Title || meta.title).trim().slice(0, 220),
        markdown: safe,
        summary: redactInlineSecrets(meta.description || summarize(safe)).slice(0, 280),
        author: meta.author,
        site: meta.site,
        format: 'markdown',
        extractor: 'dom_markdown',
        wordCount: countWords(safe),
      };
    }
  }
  return null;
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

function extractFromSpaContainers(doc: Document, baseUrl: string): SpaCandidate {
  const scopes = collectVisibleScopes(doc);
  let bestSpecific = '';

  // 1. Multi-node threads/conversations (deduplicating nested elements)
  for (const sel of MULTI_NODE_SELECTORS) {
    const nodes = dropNestedElements(queryVisibleInScopes(scopes, sel, 60));
    if (!nodes.length) continue;
    const chunks: string[] = [];
    for (const node of nodes) {
      const role = node.getAttribute('data-message-author-role');
      const md = extractCleanMarkdownFromRoot(node, { stripBoilerplate: true, baseUrl });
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
      const md = extractCleanMarkdownFromRoot(node, { stripBoilerplate: true, baseUrl });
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
      const md = extractCleanMarkdownFromRoot(node, { stripBoilerplate: true, baseUrl });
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

  // Preserve semantics that Defuddle/Readability attribute sanitizers otherwise strip:
  // 1. Inline-styled tracking pixels / tiny decorative icons -> strip before `style` is dropped
  for (const img of Array.from(clone.querySelectorAll('img'))) {
    const w = parsePxDimension(img, 'width');
    const h = parsePxDimension(img, 'height');
    if ((w !== null && w <= 3) || (h !== null && h <= 3) || (w !== null && h !== null && w <= 24 && h <= 24)) {
      img.remove();
    }
  }
  // 2. Table cell `style="text-align: ..."` -> standard `align` attribute preserved by Defuddle
  for (const cell of Array.from(clone.querySelectorAll('th[style], td[style]'))) {
    if (!cell.hasAttribute('align')) {
      const al = cellAlignment(cell);
      if (al) cell.setAttribute('align', al);
    }
  }
  // 3. Code block wrapper languages (`highlight-source-*`, `data-language`, `lang-*`) -> `data-lang`
  for (const pre of Array.from(clone.querySelectorAll('pre'))) {
    const lang = detectCodeLanguage(pre);
    if (lang) {
      if (!pre.hasAttribute('data-lang')) pre.setAttribute('data-lang', lang);
      const code = pre.querySelector('code');
      if (code && !code.hasAttribute('data-lang')) {
        code.setAttribute('data-lang', lang);
      }
    }
  }

  return clone;
}

export function extractPageArticle(doc: Document, url: string): ExtractedArticle {
  const meta = extractPageMeta(doc, url);
  const fallbackTitle = meta.title;
  const baseUrl = resolveDocumentBaseUrl(doc, url);

  // 0. Synchronous Native Markdown detection (direct text/markdown, raw .md <pre>, raw textarea/script)
  const syncNative = extractSyncNativeMarkdown(doc, url, meta);
  if (syncNative) {
    return syncNative;
  }

  // 0.5 Single-document rendered Markdown views (GitHub/GitLab/Wiki/Docs `.markdown-body`)
  const renderedMd = extractRenderedMarkdownContainer(doc, baseUrl, meta);
  if (renderedMd) {
    return renderedMd;
  }

  // Pre-compute live-DOM SPA/Shadow-DOM candidate before cloneNode(true) loses ShadowRoots
  const spaCand = extractFromSpaContainers(doc, baseUrl);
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
      const looksLikeHtmlFragment = /<(?:article|div|p|section|main|h[1-6]|ul|ol|li|table|pre|blockquote|span|a|img|strong|em)\b/i.test(
        res.content.replace(/```[\s\S]*?```/g, ''),
      );
      const cleaned = looksLikeHtmlFragment
        ? htmlToCleanMarkdown(res.content, baseUrl, doc)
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
          format: 'markdown',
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
      const md = redactInlineSecrets(htmlToCleanMarkdown(article.content, baseUrl, doc)).slice(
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
          format: 'markdown',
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
      format: 'markdown',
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
      format: 'markdown',
      extractor: 'json_ld',
      wordCount: countWords(safe),
    };
  }

  // 5. Final fallback: cleaned visible DOM Markdown (NEVER raw textContent with scripts/styles!)
  let cleanedBody = extractCleanMarkdownFromRoot(doc.body, { stripBoilerplate: true, baseUrl });
  if (cleanedBody.length < 40 && doc.body) {
    cleanedBody = extractCleanMarkdownFromRoot(doc.body, { stripBoilerplate: false, baseUrl });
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
    format: 'markdown',
    extractor: 'dom_markdown',
    wordCount: countWords(safe),
  };
}

export async function extractPageArticleAsync(
  doc: Document,
  url: string,
  opts: {
    fetchFn?: typeof fetch;
    blockedDomains?: string[];
    timeoutMs?: number;
  } = {},
): Promise<ExtractedArticle> {
  const meta = extractPageMeta(doc, url);

  // 1. Synchronous native Markdown in DOM (zero network)
  const syncNative = extractSyncNativeMarkdown(doc, url, meta);
  if (syncNative) {
    return syncNative;
  }

  // 2. Strictly same-origin `<link rel="alternate" type="text/markdown">` zero-cookie fetch
  const fetchFn = opts.fetchFn || (typeof fetch === 'function' ? fetch : undefined);
  if (fetchFn) {
    const altUrls = findSameOriginMarkdownAlternates(doc, url, opts.blockedDomains || []);
    const timeoutMs = Math.max(500, Math.min(opts.timeoutMs ?? DEFAULT_ALTERNATE_TIMEOUT_MS, 5_000));
    for (const altUrl of altUrls.slice(0, 2)) {
      const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
      const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
      try {
        const resp = await fetchFn(altUrl, {
          method: 'GET',
          credentials: 'omit',
          mode: 'same-origin',
          redirect: 'error',
          headers: { Accept: 'text/markdown, text/x-markdown;q=0.9' },
          ...(controller ? { signal: controller.signal } : {}),
        });
        if (!resp.ok) continue;
        const ctype = (resp.headers?.get?.('content-type') || '').split(';', 1)[0].trim().toLowerCase();
        if (!MARKDOWN_MEDIA_TYPES.has(ctype)) continue;
        const rawText = await resp.text();
        if (!rawText || rawText.length > MAX_ALTERNATE_FETCH_CHARS) continue;
        const built = buildNativeMarkdownArticle(rawText, meta, url, altUrl);
        if (built) return built;
      } catch {
        // Cleanly fall through to next alternate or HTML->MD extraction
      } finally {
        if (timer !== null) clearTimeout(timer);
      }
    }
  }

  // 3. Full-fidelity DOM / Defuddle / Readability / SPA / JSON-LD extraction
  return extractPageArticle(doc, url);
}
