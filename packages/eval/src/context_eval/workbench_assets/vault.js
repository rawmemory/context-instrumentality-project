// ==================== View 2: Vault (Magpie Masking + Providers aesthetic) ====================
async function loadVault() {
  STATE.vault = await fetch("/api/vault/status").then(r => r.json());
  renderVault();
  if (STATE.vault.unlocked) await loadAutofillPreview();
}

function renderVault() {
  const el = document.getElementById("tab-vault");
  const v = STATE.vault;
  if (!v) { el.innerHTML = `<div class="list"><div class="empty">加载加密资料库中…</div></div>`; return; }

  if (!v.initialized || !v.unlocked) {
    const mode = v.initialized ? "unlock" : "init";
    el.innerHTML = `
      <div class="lead">
        <span>本人与合伙人身份信息、营业执照原件、多手机号/邮箱/住址均逐条 <strong>AES-256-GCM</strong> 加密存放于本机独立 Vault。</span>
      </div>
      <div class="list" style="max-width:460px;margin:28px auto;">
        <div class="list-pad" style="padding:24px 22px;">
          <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px;">
            <div class="row-ic accent">${channelIconSvg("vault")}</div>
            <div>
              <div class="row-title">${v.initialized ? "解锁本地加密资料库" : "初始化 Vault for Agent"}</div>
              <div class="row-sub">口令仅驻留进程内存 · 绝不写入磁盘或 Git</div>
            </div>
          </div>
          <div style="font-size:12px;color:var(--muted);margin-bottom:14px;">
            存储路径：<code>${esc(v.vault_path)}</code>
          </div>
          <div style="display:flex;gap:8px;">
            <input id="vaultPw" type="password" style="flex:1;height:34px;" placeholder="${v.initialized ? "输入主口令解锁" : "设置一个主口令（请妥善牢记）"}" onkeydown="if(event.key==='Enter') vaultAuth('${mode}')" />
            <button class="pill primary" style="height:34px;padding:0 14px;" onclick="vaultAuth('${mode}')">${v.initialized ? "解锁" : "初始化"}</button>
          </div>
          <div id="vaultAuthErr" style="margin-top:8px;font-size:12px;color:var(--red);"></div>
        </div>
      </div>
    `;
    return;
  }

  const subjects = v.subjects || [];
  const subjOpts = Array.from(new Set(["self", ...subjects.map(s => s.subject_id)]));
  if (!subjOpts.includes(STATE.vaultSubject)) STATE.vaultSubject = subjOpts[0];
  const recs = v.records || [];
  const showForm = STATE.showVaultForm || recs.length === 0;

  const SAFE_PREVIEW_MIMES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif", "application/pdf"]);
  const recRows = recs.map(r => {
    const atts = (r.attachments || []).map(a => {
      const dlUrl = `/api/vault/attachment/${encodeURIComponent(a.id)}`;
      const mime = String(a.mime_type || "").split(";")[0].trim().toLowerCase();
      const kb = Math.max(1, Math.round(a.byte_size / 1024));
      if (SAFE_PREVIEW_MIMES.has(mime)) {
        const previewUrl = `${dlUrl}?preview=1`;
        return `<button class="chip accent" style="cursor:pointer;" onclick="openPreviewModal(${esc(JSON.stringify(previewUrl))}, ${esc(JSON.stringify(a.filename))}, ${esc(JSON.stringify(mime))}, ${esc(JSON.stringify(dlUrl))})">${esc(a.filename)} · ${kb}KB</button>`;
      }
      return `<a href="${dlUrl}" download="${esc(a.filename)}" class="chip accent" style="text-decoration:none;">⬇ ${esc(a.filename)} · ${kb}KB</a>`;
    }).join("");
    return `<div class="row">
      <div class="row-ic accent">${channelIconSvg("vault")}</div>
      <div class="row-who">
        <div class="row-title">${esc(r.label)} <span class="chip mono">${esc(r.subject_id)}</span> <span class="chip">${esc(r.kind)}</span></div>
        <div class="row-sub wrap">${atts || "暂无加密原件附件（可上传身份证/营业执照扫描件）"}</div>
      </div>
      <div class="row-right">
        <label class="pill sm" style="cursor:pointer;">+ 上传原件<input type="file" style="display:none;" onchange="uploadVaultAtt('${esc(r.id)}', this)" /></label>
        <button class="pill sm danger" onclick="deleteVaultRec('${esc(r.id)}')">删除</button>
      </div>
    </div>`;
  }).join("");

  el.innerHTML = `
    <div class="lead">
      <span>支持同一主体维护多个电话/邮箱/住址，并自动把身份证与营业执照聚合进下方一键填表视图。</span>
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
        <button class="pill sm outline" onclick="syncVaultReceipts()">同步脱敏指针</button>
        <button class="pill sm ${showForm ? "accent" : "primary"}" onclick="toggleVaultForm()">${showForm ? "收起录入面板" : "+ 录入资料"}</button>
        <button class="pill sm outline" onclick="vaultLock()">锁定</button>
      </div>
    </div>

    ${showForm ? `
    <div class="list">
      <div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
          <strong style="font-size:13px;">新增实体档案 / 证件 / 营业执照</strong>
          <select id="vFormKind" class="pill-sel" onchange="renderVaultFormFields()">
            <option value="person_profile">个人 / 合伙人基础资料（多电话/邮箱/地址）</option>
            <option value="identity_doc">身份证 / 护照（18位自动抽生日性别）</option>
            <option value="business_license">营业执照（可附加密原件）</option>
            <option value="company_entity">企业实体档案</option>
            <option value="api_key">API Key / 凭据</option>
          </select>
        </div>
        <div class="grid-2" style="margin-bottom:8px;">
          <input id="vSubj" type="text" value="${esc(STATE.vaultSubject)}" placeholder="主体 ID：self / partner:name / company:rawmemory" />
          <input id="vLabel" type="text" placeholder="记录名称（如：本人档案 / 营业执照正本）" />
        </div>
        <div id="vFormFields"></div>
        <div style="margin-top:10px;display:flex;justify-content:flex-end;gap:8px;">
          ${recs.length > 0 ? `<button class="pill outline" onclick="toggleVaultForm()">取消</button>` : ""}
          <button class="pill primary" onclick="saveVaultForm()">加密保存</button>
        </div>
      </div>
    </div>` : ""}

    <div class="sec-head">
      <div class="sub-seg">
        ${subjOpts.map(s => `<button class="${s === STATE.vaultSubject ? "on" : ""}" data-action="select-vault-subject" data-subject="${esc(s)}">${esc(s)}</button>`).join("")}
      </div>
      <div style="display:flex;align-items:center;gap:8px;">
        <span style="font-size:12px;color:var(--muted);">明文显示</span>
        <button class="switch ${!STATE.vaultMasked ? "on" : ""}" role="switch" aria-checked="${!STATE.vaultMasked}" onclick="STATE.vaultMasked=!STATE.vaultMasked; renderVault(); loadAutofillPreview();"></button>
      </div>
    </div>

    <div class="list" id="autofillView">
      <div class="empty">加载填表视图中…</div>
    </div>

    <div class="sec-head">
      <span class="sec-title">已加密存储记录与扫描原件（${recs.length}）</span>
    </div>
    <div class="list">
      ${recRows || `<div class="empty"><strong>尚未录入任何加密记录</strong>先在上方录入一份本人基础资料、合伙人信息或营业执照。</div>`}
    </div>
  `;
  if (showForm) renderVaultFormFields();
}

function toggleVaultForm() {
  STATE.showVaultForm = !STATE.showVaultForm;
  renderVault();
  if (STATE.vault?.unlocked) loadAutofillPreview();
}

function selectVaultSubject(s) {
  STATE.vaultSubject = s;
  renderVault();
  loadAutofillPreview();
}

function renderVaultFormFields() {
  const kind = document.getElementById("vFormKind")?.value || "person_profile";
  const box = document.getElementById("vFormFields");
  if (!box) return;
  if (kind === "person_profile") {
    box.innerHTML = `
      <div class="grid-2">
        <input id="vf_full_name" type="text" placeholder="姓名（中文）" />
        <input id="vf_legal_name_en" type="text" placeholder="英文法定名 / 拼音" />
        <input id="vf_birth_date" type="text" placeholder="出生日期 YYYY-MM-DD" />
        <input id="vf_role_relation" type="text" placeholder="身份关系（本人 / 合伙人）" />
      </div>
      <div style="margin-top:8px;font-size:11.5px;color:var(--muted);">多个电话（每行一条：标签|号码，例如 <code>国内主力|13800138000</code>）</div>
      <textarea id="vf_phones" rows="2" style="width:100%;margin-top:4px;"></textarea>
      <div style="margin-top:6px;font-size:11.5px;color:var(--muted);">多个邮箱（每行一条：标签|邮箱）</div>
      <textarea id="vf_emails" rows="2" style="width:100%;margin-top:4px;"></textarea>
      <div style="margin-top:6px;font-size:11.5px;color:var(--muted);">多个住址（每行一条：标签|完整地址|邮编）</div>
      <textarea id="vf_addresses" rows="2" style="width:100%;margin-top:4px;"></textarea>
    `;
  } else if (kind === "identity_doc") {
    box.innerHTML = `
      <div class="grid-2">
        <select id="vf_doc_type"><option value="cn_id_card">中国居民身份证</option><option value="passport">护照</option><option value="hk_macau_pass">港澳通行证</option><option value="driver_license">驾照</option><option value="other">其他证件</option></select>
        <input id="vf_holder_name" type="text" placeholder="持证人姓名" />
        <input id="vf_doc_number" type="text" placeholder="证件号码（18位自动抽生日性别）" />
        <input id="vf_birth_date" type="text" placeholder="出生日期（身份证可留空自动解析）" />
        <input id="vf_issue_date" type="text" placeholder="签发日期" />
        <input id="vf_expiry_date" type="text" placeholder="有效期至" />
      </div>
      <input id="vf_address" type="text" style="width:100%;margin-top:8px;" placeholder="证件住址（如户籍地址）" />
    `;
  } else if (kind === "company_entity" || kind === "business_license") {
    box.innerHTML = `
      <div class="grid-2">
        <input id="vf_company_name" type="text" placeholder="企业全称" />
        <input id="vf_credit_code" type="text" placeholder="统一社会信用代码" />
        <input id="vf_legal_rep" type="text" placeholder="法定代表人" />
        <input id="vf_capital" type="text" placeholder="注册资本" />
        <input id="vf_established" type="text" placeholder="成立日期 YYYY-MM-DD" />
        <input id="vf_valid_until" type="text" placeholder="营业期限 / 长期" />
      </div>
      <input id="vf_reg_addr" type="text" style="width:100%;margin-top:8px;" placeholder="注册地址" />
      <input id="vf_scope" type="text" style="width:100%;margin-top:8px;" placeholder="经营范围（选填）" />
    `;
  } else {
    box.innerHTML = `<input id="vf_secret_val" type="password" style="width:100%;" placeholder="输入密钥或凭据值" />`;
  }
}

function parseLines(raw, keys) {
  return String(raw || "").split("\n").map(l => l.trim()).filter(Boolean).map((line, idx) => {
    const parts = line.split("|").map(x => x.trim());
    const obj = { primary: idx === 0 };
    if (parts.length === 1) { obj[keys[0]] = "默认"; obj[keys[1]] = parts[0]; }
    else { keys.forEach((k, i) => { if (parts[i] !== undefined) obj[k] = parts[i]; }); }
    return obj;
  });
}

async function saveVaultForm() {
  const kind = document.getElementById("vFormKind").value;
  const subject_id = document.getElementById("vSubj").value.trim() || "self";
  const label = document.getElementById("vLabel").value.trim() || `${subject_id} · ${kind}`;
  let payload = {};
  const g = id => document.getElementById(id)?.value?.trim() || "";
  if (kind === "person_profile") {
    payload = {
      full_name: g("vf_full_name"), legal_name_en: g("vf_legal_name_en"),
      birth_date: g("vf_birth_date"), role_relation: g("vf_role_relation"),
      phones: parseLines(g("vf_phones"), ["label", "number"]),
      emails: parseLines(g("vf_emails"), ["label", "address"]),
      addresses: parseLines(g("vf_addresses"), ["label", "full_address", "postal_code"]),
    };
  } else if (kind === "identity_doc") {
    payload = {
      doc_type: g("vf_doc_type"), holder_name: g("vf_holder_name"), doc_number: g("vf_doc_number"),
      birth_date: g("vf_birth_date"), issue_date: g("vf_issue_date"), expiry_date: g("vf_expiry_date"),
      address: g("vf_address"),
    };
  } else if (kind === "company_entity" || kind === "business_license") {
    payload = {
      company_name: g("vf_company_name"), unified_social_credit_code: g("vf_credit_code"),
      legal_representative: g("vf_legal_rep"), registered_capital: g("vf_capital"),
      established_date: g("vf_established"), valid_until: g("vf_valid_until"),
      registered_address: g("vf_reg_addr"), business_scope: g("vf_scope"),
    };
  } else {
    payload = { value: g("vf_secret_val") };
  }
  const r = await fetch("/api/vault/record", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ kind, subject_id, label, payload }),
  });
  if (!r.ok) { showToast("保存失败: " + await r.text()); return; }
  STATE.vaultSubject = subject_id;
  STATE.showVaultForm = false;
  await loadVault();
  showToast(`已加密保存「${label}」`);
}

let _COPY_BUF = [];
let _vaultAutofillSeq = 0;

function copyFieldIdx(idx, btn) {
  const val = _COPY_BUF[idx] ?? "";
  navigator.clipboard.writeText(val).then(() => {
    const prev = btn.textContent;
    btn.textContent = "已复制";
    setTimeout(() => { btn.textContent = prev; }, 1200);
    showToast(STATE.vaultMasked ? "已复制脱敏值（开启「明文显示」可复制原值）" : "已复制明文到剪贴板");
  }).catch(() => showToast("浏览器阻止了剪贴板写入"));
}

function openPreviewModal(url, filename, mimeType, downloadUrl) {
  const modal = document.getElementById("previewModal");
  const title = document.getElementById("previewTitle");
  const link = document.getElementById("previewOpenLink");
  const body = document.getElementById("previewBody");
  if (!modal || !body) return;
  title.textContent = filename || "加密附件预览";
  if (link) {
    link.href = downloadUrl || url;
    link.setAttribute("download", filename || "attachment");
  }
  if (String(mimeType || "").startsWith("image/")) {
    body.innerHTML = `<img src="${esc(url)}" alt="${esc(filename)}" />`;
  } else {
    body.innerHTML = `<iframe src="${esc(url)}" title="${esc(filename)}"></iframe>`;
  }
  modal.classList.remove("hidden");
}

function closePreviewModal() {
  const modal = document.getElementById("previewModal");
  const body = document.getElementById("previewBody");
  if (modal) modal.classList.add("hidden");
  if (body) body.innerHTML = "";
}

document.addEventListener("keydown", e => { if (e.key === "Escape") closePreviewModal(); });

async function loadAutofillPreview() {
  const box = document.getElementById("autofillView");
  if (!box || !STATE.vault?.unlocked) return;
  const reqSeq = ++_vaultAutofillSeq;
  const subj = STATE.vaultSubject;
  const masked = Boolean(STATE.vaultMasked);
  const res = await fetch(`/api/vault/autofill/${encodeURIComponent(subj)}?masked=${masked}`).then(r => r.json());
  if (reqSeq !== _vaultAutofillSeq || !STATE.vault?.unlocked || STATE.vaultSubject !== subj || Boolean(STATE.vaultMasked) !== masked) {
    return;
  }
  const fieldLabels = {
    full_name: "姓名",
    legal_name_en: "英文法定名",
    nickname: "常用称呼",
    role_relation: "身份 / 关系",
    birth_date: "出生日期",
    gender: "性别",
    nationality: "国籍 / 民族",
    company_name: "企业全称",
    company_name_en: "英文企业名",
    unified_social_credit_code: "统一社会信用代码",
    company_type: "企业类型",
    legal_representative: "法定代表人",
    registered_capital: "注册资本",
    established_date: "成立日期",
    tax_id: "纳税人识别号",
    business_scope: "经营范围",
  };
  const docLabels = {
    cn_id_card: "居民身份证",
    passport: "护照",
    hk_macau_pass: "港澳通行证",
    driver_license: "驾驶证",
    business_license: "营业执照",
  };
  _COPY_BUF = [];
  const row = (tag, tagCls, val, copyVal, sub) => {
    const idx = _COPY_BUF.push(String(copyVal ?? val)) - 1;
    return `<div class="row" style="min-height:46px;">
      <div style="width:168px;flex:none;"><span class="chip ${tagCls}">${esc(tag)}</span></div>
      <div class="row-who" style="font-size:13px;font-variant-numeric:tabular-nums;word-break:break-all;">
        <div>${esc(val)}</div>
        ${sub ? `<div style="font-size:11.5px;color:var(--muted);margin-top:1px;">${esc(sub)}</div>` : ""}
      </div>
      <div class="row-right"><button class="pill sm" onclick="copyFieldIdx(${idx}, this)">复制</button></div>
    </div>`;
  };
  const rows = [];
  for (const [k, v] of Object.entries(res.basic_fields || {})) rows.push(row(fieldLabels[k] || k, "", v, v));
  for (const p of (res.phones || [])) {
    const val = `${p.country_code ? p.country_code + " " : ""}${p.number}`.trim();
    rows.push(row(`电话 · ${p.label}`, "accent", val, p.number, p.note || ""));
  }
  for (const e of (res.emails || [])) rows.push(row(`邮箱 · ${e.label}`, "accent", e.address, e.address, e.note || ""));
  for (const a of (res.addresses || [])) rows.push(row(`地址 · ${a.label}`, "", `${a.full_address} ${a.postal_code || ""}`.trim(), a.full_address));
  for (const d of (res.documents || [])) {
    const sub = [d.issuing_authority, d.issue_date && d.expiry_date ? `有效期 ${d.issue_date} ~ ${d.expiry_date}` : (d.expiry_date ? `有效至 ${d.expiry_date}` : "")].filter(Boolean).join(" · ");
    rows.push(row(docLabels[d.doc_type] || d.doc_type, "amber", d.doc_number, d.doc_number, sub));
  }
  for (const b of (res.bank_accounts || [])) {
    const sub = [b.bank_name, b.swift_code ? `SWIFT/ACH: ${b.swift_code}` : "", b.account_name ? `户名: ${b.account_name}` : ""].filter(Boolean).join(" · ");
    rows.push(row(`银行 · ${b.label}`, "ok", b.account_number, b.account_number, sub));
  }
  for (const [k, v] of Object.entries(res.custom_fields || {})) rows.push(row(k, "mono", v, v));
  box.innerHTML = rows.join("") || `<div class="empty">主体 <code>${esc(STATE.vaultSubject)}</code> 暂无可填表字段，点击右上角「+ 录入资料」添加。</div>`;
}

async function vaultAuth(mode) {
  const pw = document.getElementById("vaultPw")?.value || "";
  const err = document.getElementById("vaultAuthErr");
  const r = await fetch(`/api/vault/${mode}`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ passphrase: pw }),
  });
  if (!r.ok) { const j = await r.json().catch(() => ({})); if (err) err.textContent = j.detail || "口令错误"; return; }
  await loadVault();
  showToast(mode === "init" ? "加密资料库已初始化并解锁" : "资料库已解锁");
}

async function vaultLock() {
  _vaultAutofillSeq += 1;
  _COPY_BUF = [];
  STATE.vaultMasked = true;
  closePreviewModal();
  const box = document.getElementById("autofillView");
  if (box) box.innerHTML = "";
  const r = await fetch("/api/vault/lock", { method: "POST" });
  if (!r.ok) { showToast("锁定请求失败，请重试"); return; }
  await loadVault();
  showToast("资料库已锁定并清空本页明文缓存");
}

async function uploadVaultAtt(recordId, input) {
  if (!input.files || !input.files.length) return;
  const file = input.files[0];
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result || ""));
      fr.onerror = () => reject(fr.error || new Error("读取文件失败"));
      fr.readAsDataURL(file);
    });
    const content_b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
    const r = await fetch(`/api/vault/record/${encodeURIComponent(recordId)}/attach`, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ filename: file.name, mime_type: file.type || "application/octet-stream", content_b64 }),
    });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      showToast("加密上传失败: " + (j.detail || r.status));
      return;
    }
    await loadVault();
    showToast(`已加密保存原件 ${file.name}`);
  } finally {
    input.value = "";
  }
}

async function deleteVaultRec(recordId) {
  if (!confirm("确定删除该加密记录并擦除密文附件？")) return;
  await fetch(`/api/vault/record/${encodeURIComponent(recordId)}`, { method: "DELETE" });
  await loadVault();
  showToast("已删除加密记录");
}

async function syncVaultReceipts() {
  const res = await fetch("/api/vault/sync-receipts", { method: "POST" }).then(r => r.json());
  showToast(`脱敏指针已同步 · 新增 ${res.created || 0} 条，已有 ${res.existing || 0} 条`);
}

