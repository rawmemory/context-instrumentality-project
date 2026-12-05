/**
 * Local Origin-Bound Vault Blind Fill DOM Engine.
 *
 * Security invariants:
 * - Only writes to visible, enabled form controls (refuses `type="hidden"` / disabled fields
 *   to defend against hidden-field exfiltration traps).
 * - Uses native prototype value setters + `input`/`change` events so React/Vue/Next.js controlled
 *   inputs update cleanly.
 * - Never echoes filled secret values in its return object — returns field keys only.
 */

export interface BlindFillResult {
  filledFields: string[];
  skippedFields: string[];
}

const FIELD_PATTERNS: Record<string, RegExp> = {
  card_number: /\b(cc-number|card[-_ ]?num|cardnumber|pan)\b|卡号/i,
  cardholder_name: /\b(cc-name|card[-_ ]?holder|name[-_ ]?on[-_ ]?card)\b|持卡人/i,
  expiry_month: /\b(cc-exp-month|exp[-_ ]?month)\b/i,
  expiry_year: /\b(cc-exp-year|exp[-_ ]?year)\b/i,
  expiry: /\b(cc-exp|expir|exp[-_ ]?date)\b|有效期/i,
  cvv: /\b(cc-csc|cvv|cvc|security[-_ ]?code)\b|安全码/i,
  username: /\b(username|login|user[-_ ]?id)\b|账号|用户名/i,
  password: /\b(current-password|new-password|password|passwd)\b|密码/i,
  doc_number: /\b(id[-_ ]?num(ber)?|id[-_ ]?card|passport|doc[-_ ]?num(ber)?|national[-_ ]?id)\b|身份证|证件号|护照号/i,
  unified_social_credit_code: /\b(uscc|credit[-_ ]?code|tax[-_ ]?id|vat[-_ ]?id)\b|统一社会信用代码|信用代码|税号/i,
  company_name: /\b(company[-_ ]?name|organization|org[-_ ]?name|company)\b|企业名称|公司名称|企业全称/i,
  legal_representative: /\b(legal[-_ ]?rep(resentative)?)\b|法定代表人|法人/i,
  bank_accounts: /\b(bank[-_ ]?acct|account[-_ ]?num(ber)?|iban|bank[-_ ]?account)\b|银行账号|收款账号/i,
  emails: /\b(e?mail)\b|邮箱/i,
  phones: /\b(tel|phone|mobile)\b|手机|电话/i,
  postal_code: /\b(postal|zip|postcode)\b|邮编/i,
  city: /\b(city|locality)\b|城市/i,
  province: /\b(province|state|region)\b|省份/i,
  country: /\b(country)\b|国家/i,
  addresses: /\b(street-address|address-line1|address|addr)\b|地址/i,
  legal_name_en: /\b(legal[-_ ]?name[-_ ]?en|billing[-_ ]?name)\b/i,
  full_name: /\b(full[-_ ]?name|your[-_ ]?name|applicant[-_ ]?name|holder[-_ ]?name)\b|姓名/i,
};

const MATCH_PRIORITY: string[] = [
  'card_number',
  'cardholder_name',
  'expiry_month',
  'expiry_year',
  'expiry',
  'cvv',
  'password',
  'username',
  'doc_number',
  'unified_social_credit_code',
  'company_name',
  'legal_representative',
  'bank_accounts',
  'emails',
  'phones',
  'postal_code',
  'city',
  'province',
  'country',
  'addresses',
  'legal_name_en',
  'full_name',
];

function setNativeControlValue(
  el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
  value: string,
): void {
  const proto =
    el instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : el instanceof HTMLSelectElement
        ? HTMLSelectElement.prototype
        : HTMLInputElement.prototype;
  const desc = Object.getOwnPropertyDescriptor(proto, 'value');
  if (desc?.set) {
    desc.set.call(el, value);
  } else {
    el.value = value;
  }
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
}

function isFillableElement(el: Element): el is HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement {
  if (
    !(el instanceof HTMLInputElement) &&
    !(el instanceof HTMLTextAreaElement) &&
    !(el instanceof HTMLSelectElement)
  ) {
    return false;
  }
  if (el.disabled || (el instanceof HTMLInputElement && el.readOnly)) {
    return false;
  }
  if (el instanceof HTMLInputElement) {
    const t = (el.type || 'text').toLowerCase();
    if (['hidden', 'submit', 'button', 'checkbox', 'radio', 'file', 'image', 'reset'].includes(t)) {
      return false;
    }
  }
  if (el.hasAttribute('hidden') || el.getAttribute('aria-hidden') === 'true') {
    return false;
  }
  const style = (el as HTMLElement).style;
  if (style && (style.display === 'none' || style.visibility === 'hidden')) {
    return false;
  }
  return true;
}

function coercePrimaryString(fieldKey: string, raw: unknown): string {
  if (typeof raw === 'string') return raw.trim();
  if (typeof raw === 'number') return String(raw);
  if (Array.isArray(raw) && raw.length > 0) {
    const first = raw.find((x) => x && typeof x === 'object' && (x as Record<string, unknown>).primary) ?? raw[0];
    if (typeof first === 'string') return first.trim();
    if (first && typeof first === 'object') {
      const rec = first as Record<string, unknown>;
      if (fieldKey === 'phones') return String(rec.number || '').trim();
      if (fieldKey === 'emails') return String(rec.address || '').trim();
      if (fieldKey === 'addresses') return String(rec.full_address || rec.address || '').trim();
      if (fieldKey === 'bank_accounts') return String(rec.account_number || rec.account_no || '').trim();
    }
  }
  return '';
}

function controlSignalText(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement): string {
  const parts = [
    el.getAttribute('autocomplete') || '',
    el.getAttribute('name') || '',
    el.id || '',
    el.getAttribute('placeholder') || '',
    el.getAttribute('aria-label') || '',
  ];
  return parts.join(' ').trim();
}

export function fillFieldsInDocument(
  doc: Document,
  fields: Record<string, unknown>,
  selectorMap: Record<string, string> = {},
): BlindFillResult {
  const filledFields: string[] = [];
  const skippedFields: string[] = [];

  const expanded: Record<string, unknown> = { ...fields };
  if (expanded.expiry_month && expanded.expiry_year && !expanded.expiry) {
    const m = String(expanded.expiry_month).padStart(2, '0');
    const y = String(expanded.expiry_year).slice(-2);
    expanded.expiry = `${m}/${y}`;
  }

  const allControls = Array.from(doc.querySelectorAll('input, textarea, select')).filter(isFillableElement);
  const used = new Set<Element>();

  const orderedEntries = Object.entries(expanded).sort(([a], [b]) => {
    const ia = MATCH_PRIORITY.indexOf(a);
    const ib = MATCH_PRIORITY.indexOf(b);
    return (ia === -1 ? 999 : ia) - (ib === -1 ? 999 : ib);
  });

  for (const [fieldKey, rawVal] of orderedEntries) {
    const strVal = coercePrimaryString(fieldKey, rawVal);
    if (!strVal) {
      skippedFields.push(fieldKey);
      continue;
    }

    let target: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement | null = null;
    const explicitSel = selectorMap[fieldKey];
    if (explicitSel) {
      try {
        const cand = doc.querySelector(explicitSel);
        if (cand && isFillableElement(cand) && !used.has(cand)) {
          target = cand;
        }
      } catch {
        // Invalid selector falls through to semantic matching
      }
    }

    if (!target) {
      const pattern = FIELD_PATTERNS[fieldKey];
      if (pattern) {
        for (const ctrl of allControls) {
          if (used.has(ctrl)) continue;
          if (fieldKey === 'password' && ctrl instanceof HTMLInputElement && ctrl.type.toLowerCase() === 'password') {
            target = ctrl;
            break;
          }
          if (
            fieldKey === 'full_name' &&
            ((ctrl.getAttribute('autocomplete') || '').toLowerCase() === 'name' ||
              (ctrl.getAttribute('name') || '').toLowerCase() === 'name' ||
              ctrl.id.toLowerCase() === 'name')
          ) {
            target = ctrl;
            break;
          }
          if (pattern.test(controlSignalText(ctrl))) {
            target = ctrl;
            break;
          }
        }
      }
    }

    if (target) {
      setNativeControlValue(target, strVal);
      used.add(target);
      filledFields.push(fieldKey);
    } else {
      skippedFields.push(fieldKey);
    }
  }

  return { filledFields, skippedFields };
}
