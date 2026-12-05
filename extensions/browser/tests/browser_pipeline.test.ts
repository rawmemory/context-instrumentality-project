import { describe, expect, it } from 'vitest';
import { fillFieldsInDocument } from '../src/blind_fill';
import { buildExcerptEvent } from '../src/content';
import { EffectiveDwellTracker } from '../src/dwell';
import { extractPageArticle } from '../src/extractor';
import {
  canonicalizeUrl,
  extractDomain,
  isDomainBlocked,
  redactInlineSecrets,
  stableShortHash,
} from '../src/sanitizer';
import { EventSpool, type KeyValueStorage } from '../src/spool';
import type { BrowserRawEvent } from '../src/types';

function memoryStorage(): KeyValueStorage {
  const map = new Map<string, unknown>();
  return {
    async get(key) {
      return map.get(key);
    },
    async set(key, value) {
      map.set(key, value);
    },
  };
}

describe('URL sanitizer & domain firewall (Python anchors.py parity)', () => {
  it('strips www., normalizes http->https, strips tracking/auth tokens, and sorts params', () => {
    const norm = canonicalizeUrl(
      'http://www.GitHub.com/kepano//defuddle/?utm_source=x&b=2&token=secret123&a=1&fbclid=999&spm_id_from=333',
    );
    expect(norm).toBe('https://github.com/kepano/defuddle?a=1&b=2');
    expect(extractDomain('https://www.docs.python.org/3/')).toBe('docs.python.org');
  });

  it('blocks banking, SSO, password managers, localhost, and user-blocked domains', () => {
    expect(isDomainBlocked('http://127.0.0.1:8741/#/timeline')).toBe(true);
    expect(isDomainBlocked('https://accounts.google.com/signin')).toBe(true);
    expect(isDomainBlocked('https://my.1password.com/vault')).toBe(true);
    expect(isDomainBlocked('https://ebank.example.com/transfer')).toBe(true);
    expect(isDomainBlocked('https://internal.corp.io/doc', ['corp.io'])).toBe(true);
    expect(isDomainBlocked('https://github.com/BENZEMA216/context-instrumentality-project')).toBe(
      false,
    );
  });

  it('redacts inline API keys and private keys', () => {
    const cleaned = redactInlineSecrets('Use token sk-proj-abcdefghijklmnopqrstuvwxyz123456 safely');
    expect(cleaned).toContain('[REDACTED_SECRET]');
    expect(cleaned).not.toContain('sk-proj-abcdefghijklmnopqrstuvwxyz');
  });
});

describe('3-layer effective dwell tracker', () => {
  it('counts time only when visible AND focused AND userActive are simultaneously true', () => {
    const tracker = new EffectiveDwellTracker(
      { pageVisible: true, windowFocused: true, userActive: true },
      1000,
    );
    expect(tracker.update({ windowFocused: false }, 11_000)).toBe(10_000);
    expect(tracker.update({ windowFocused: true }, 51_000)).toBe(10_000);
    expect(tracker.update({ userActive: false }, 56_000)).toBe(15_000);
    expect(tracker.update({ userActive: true }, 116_000)).toBe(15_000);
    expect(tracker.update({ pageVisible: false }, 136_000)).toBe(35_000);
    expect(tracker.getDwellMs(200_000)).toBe(35_000);

    tracker.recordScrollDepth(0.8);
    expect(tracker.computeAttention(200_000, true)).toBeGreaterThan(0.5);
  });
});

describe('Append-only excerpt events (L0 immutability safe)', () => {
  it('emits unique deterministic excerpt source_ids linked to parent page_read', () => {
    const ev1 = buildExcerptEvent({
      url: 'http://www.example.com/guide/?utm_source=test',
      title: 'Guide',
      sessionKey: 'sess-1',
      excerpt: {
        text: 'Raw Memory keeps L0 append-only logs immutable.',
        kind: 'selection',
        captured_at: 1764200000000,
        context: 'Full paragraph context around immutable L0 logs.',
      },
      dwellMs: 42_000,
      scrollDepth: 0.65,
      attention: 0.72,
    });
    const ev2 = buildExcerptEvent({
      url: 'https://example.com/guide',
      title: 'Guide',
      sessionKey: 'sess-1',
      excerpt: {
        text: 'Second highlight copied later in the same session.',
        kind: 'copy',
        captured_at: 1764200050000,
      },
      dwellMs: 90_000,
      scrollDepth: 0.9,
      attention: 0.85,
    });
    expect(ev1.kind).toBe('excerpt');
    expect(ev1.content.url_norm).toBe('https://example.com/guide');
    expect(ev1.context.parent_source_id).toBe('https://example.com/guide#sess-1');
    expect(ev1.provenance.source_id).not.toBe(ev1.context.parent_source_id);
    expect(ev1.provenance.source_id).not.toBe(ev2.provenance.source_id);
    expect(ev1.context.curation_tier).toBe('auto_curated');
    expect(stableShortHash('abc')).toBe(stableShortHash('abc'));
  });
});

describe('Offline event spool', () => {
  const sampleEvent = (id: string): BrowserRawEvent => ({
    source: 'browser',
    kind: 'page_read',
    t_start: 1000,
    t_end: 35_000,
    actor: 'self',
    content: {
      title: `Page ${id}`,
      url: `https://example.com/${id}`,
      url_norm: `https://example.com/${id}`,
      text: 'Sample markdown body',
    },
    context: {
      dwell_ms: 34_000,
      scroll_depth: 0.7,
      curation_tier: 'raw',
      extractor: 'defuddle',
      word_count: 3,
    },
    provenance: {
      connector: 'browser-mv3',
      source_id: `src-${id}`,
      locator: `https://example.com/${id}`,
    },
  });

  it('deduplicates by source_id, caps capacity, and retries flush on recovery', async () => {
    const spool = new EventSpool(memoryStorage(), 3);
    await spool.enqueue(sampleEvent('a'));
    await spool.enqueue(sampleEvent('a'));
    await spool.enqueue(sampleEvent('b'));
    await spool.enqueue(sampleEvent('c'));
    await spool.enqueue(sampleEvent('d'));

    const queued = await spool.list();
    expect(queued.map((e) => e.provenance.source_id)).toEqual(['src-b', 'src-c', 'src-d']);

    const failed = await spool.flush(async () => false);
    expect(failed).toEqual({ sent: 0, remaining: 3 });

    const received: string[] = [];
    const ok = await spool.flush(async (batch) => {
      received.push(...batch.map((b) => b.provenance.source_id));
      return true;
    }, 2);
    expect(ok).toEqual({ sent: 3, remaining: 0 });
    expect(received).toEqual(['src-b', 'src-c', 'src-d']);
  });
});

describe('Article Markdown extractor', () => {
  it('extracts clean article content preserving code blocks and strips secrets', () => {
    document.title = 'Context Hub Architecture Note';
    document.body.innerHTML = `
      <nav><a href="/">Home</a><a href="/pricing">Pricing</a></nav>
      <main>
        <article>
          <h1>Context Hub Architecture Note</h1>
          <p>Context Hub v2 separates raw append-only event logs from curated Markdown memory artifacts so agents can reason over verified evidence.</p>
          <p>Run the local server with the command below and connect your MCP client cleanly without sharing secret key sk-1234567890abcdefghijklmnop.</p>
          <pre><code class="language-bash">uv run context-hub serve --port 8741</code></pre>
        </article>
      </main>
      <footer>Copyright 2026</footer>
    `;
    const extracted = extractPageArticle(document, 'https://docs.example.com/context-hub');
    expect(extracted.title).toContain('Context Hub');
    expect(extracted.markdown).toContain('uv run context-hub serve --port 8741');
    expect(extracted.markdown).toContain('[REDACTED_SECRET]');
    expect(extracted.markdown).not.toContain('sk-1234567890');
    expect(extracted.wordCount).toBeGreaterThan(20);
  });
});

describe('Origin-bound Vault blind fill', () => {
  it('fills visible card/password controls, ignores hidden traps, and never echoes secret values', () => {
    document.body.innerHTML = `
      <form>
        <input type="hidden" name="card_number" id="trap_hidden" />
        <input type="text" autocomplete="cc-name" id="cc_name" />
        <input type="text" autocomplete="cc-number" id="cc_num" />
        <input type="text" autocomplete="cc-exp" id="cc_exp" />
        <input type="password" autocomplete="cc-csc" id="cc_cvv" />
      </form>
    `;
    const res = fillFieldsInDocument(document, {
      cardholder_name: 'Jane Doe',
      card_number: '4242424242424242',
      expiry_month: '08',
      expiry_year: '2029',
      cvv: '999',
    });
    expect(res.filledFields).toContain('card_number');
    expect(res.filledFields).toContain('cvv');
    expect(res.filledFields).toContain('expiry');
    expect((document.getElementById('trap_hidden') as HTMLInputElement).value).toBe('');
    expect((document.getElementById('cc_num') as HTMLInputElement).value).toBe('4242424242424242');
    expect((document.getElementById('cc_exp') as HTMLInputElement).value).toBe('08/29');
    expect((document.getElementById('cc_cvv') as HTMLInputElement).value).toBe('999');
    expect(JSON.stringify(res)).not.toContain('4242424242424242');
    expect(JSON.stringify(res)).not.toContain('999');
  });

  it('fills Q23 identity, company business license, email, phone & bank controls without leaking hidden traps', () => {
    document.body.innerHTML = `
      <form>
        <input type="hidden" name="doc_number" id="trap_doc" />
        <input type="text" name="company_name" id="co_name" />
        <input type="text" name="uscc" id="co_uscc" />
        <input type="text" name="legal_rep" id="co_rep" />
        <input type="text" autocomplete="name" id="person_name" />
        <input type="text" name="id_number" id="id_num" />
        <input type="email" name="email" id="user_email" />
        <input type="tel" name="phone" id="user_phone" />
        <input type="text" name="bank_account" id="bank_acct" />
      </form>
    `;
    const res = fillFieldsInDocument(document, {
      company_name: 'Example Tech Ltd',
      unified_social_credit_code: '91440300MA1234567X',
      legal_representative: 'Sample Founder',
      full_name: 'Sample User',
      doc_number: '44030119930415123X',
      emails: [{ label: 'work', address: 'sample@example.com', primary: true }],
      phones: [{ label: 'mobile', number: '13800138999', primary: true }],
      bank_accounts: [{ label: 'main', account_number: '6222020000123456789' }],
    });
    expect(res.filledFields).toEqual(
      expect.arrayContaining([
        'company_name',
        'unified_social_credit_code',
        'legal_representative',
        'full_name',
        'doc_number',
        'emails',
        'phones',
        'bank_accounts',
      ]),
    );
    expect((document.getElementById('trap_doc') as HTMLInputElement).value).toBe('');
    expect((document.getElementById('co_name') as HTMLInputElement).value).toBe('Example Tech Ltd');
    expect((document.getElementById('co_uscc') as HTMLInputElement).value).toBe('91440300MA1234567X');
    expect((document.getElementById('id_num') as HTMLInputElement).value).toBe('44030119930415123X');
    expect((document.getElementById('user_email') as HTMLInputElement).value).toBe('sample@example.com');
    expect((document.getElementById('bank_acct') as HTMLInputElement).value).toBe('6222020000123456789');
    expect(JSON.stringify(res)).not.toContain('44030119930415123X');
    expect(JSON.stringify(res)).not.toContain('91440300MA1234567X');
    expect(JSON.stringify(res)).not.toContain('6222020000123456789');
  });
});
