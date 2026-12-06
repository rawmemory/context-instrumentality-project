import { extractDomain } from './sanitizer';
import type { ExtensionSettings, PageLiveStatus } from './types';

let activeDomain = '';
let activeTabUrl = '';
let isDomainUserBlocked = false;

function setFeedback(text: string): void {
  const el = document.getElementById('feedback');
  if (el) el.textContent = text;
}

async function refresh(): Promise<void> {
  const statusEl = document.getElementById('status')!;
  const spoolEl = document.getElementById('spool')!;
  const hubInput = document.getElementById('hubUrl') as HTMLInputElement;
  const tokenInput = document.getElementById('ownerToken') as HTMLInputElement;
  const minDwellSel = document.getElementById('minDwell') as HTMLSelectElement;
  const enabledInput = document.getElementById('enabled') as HTMLInputElement;
  const sidebarInput = document.getElementById('sidebar') as HTMLInputElement;
  const domainEl = document.getElementById('curDomain')!;
  const pageMetaEl = document.getElementById('pageMeta')!;
  const blockBtn = document.getElementById('blockDomainBtn') as HTMLButtonElement;
  const pairBadgeEl = document.getElementById('vaultPairBadge');
  const pairBtn = document.getElementById('pairVaultBtn') as HTMLButtonElement | null;

  const [res, pairStatus] = await Promise.all([
    chrome.runtime.sendMessage({ type: 'GET_STATUS' }),
    chrome.runtime.sendMessage({ type: 'VAULT_PAIR_STATUS' }).catch(() => null),
  ]);
  const settings = res.settings as ExtensionSettings;
  const activeUrl = String(res.activeHubUrl || settings.hubUrl);

  if (pairBadgeEl && pairBtn) {
    if (pairStatus?.paired) {
      pairBadgeEl.textContent = '✓ 已绑定';
      pairBadgeEl.className = 'pill ok';
      pairBtn.style.display = 'none';
    } else if (pairStatus?.pending) {
      pairBadgeEl.textContent = '待确认…';
      pairBadgeEl.className = 'pill warn';
      pairBtn.style.display = '';
      pairBtn.textContent = '去确认绑定';
    } else {
      pairBadgeEl.textContent = '未绑定';
      pairBadgeEl.className = 'pill warn';
      pairBtn.style.display = '';
      pairBtn.textContent = '绑定自动填表';
    }
  }

  statusEl.textContent = res.online
    ? `● 在线 (${activeUrl.replace(/^https?:\/\//, '')})`
    : '○ 离线（队列缓冲）';
  statusEl.className = res.online ? 'pill ok' : 'pill warn';
  spoolEl.textContent = `离线待补传队列：${res.queuedCount} 条 · 已屏蔽 ${settings.blockedDomains.length} 个域名`;
  hubInput.value = settings.hubUrl;
  tokenInput.value = settings.ownerToken || '';
  minDwellSel.value = String(settings.minDwellMs || 30_000);
  enabledInput.checked = settings.enabled;
  sidebarInput.checked = settings.sidebarEnabled;

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTabUrl = tab?.url || '';
  activeDomain = extractDomain(activeTabUrl);
  domainEl.textContent = activeDomain || '特殊页面（不采集）';

  isDomainUserBlocked = Boolean(
    activeDomain && settings.blockedDomains.includes(activeDomain.toLowerCase()),
  );
  blockBtn.textContent = isDomainUserBlocked ? '取消屏蔽' : '屏蔽域名';
  blockBtn.disabled = !activeDomain;

  if (tab?.incognito) {
    pageMetaEl.textContent = '无痕模式已自动防火墙隔离，绝不采集';
    return;
  }

  if (tab?.id !== undefined && activeDomain) {
    const pageStatus = (await chrome.tabs
      .sendMessage(tab.id, { type: 'GET_PAGE_STATUS' })
      .catch(() => null)) as PageLiveStatus | null;
    if (pageStatus) {
      const sec = Math.round(pageStatus.dwellMs / 1000);
      const scrollPct = Math.round(pageStatus.scrollDepth * 100);
      const stateTag = pageStatus.blocked
        ? '已屏蔽'
        : pageStatus.captured
          ? '已采集'
          : '监测中';
      pageMetaEl.textContent = `${stateTag} · 停留 ${sec}s · 滚动 ${scrollPct}% · 划词 ${pageStatus.excerptCount} · 关联 ${pageStatus.relatedCount}`;
    } else {
      pageMetaEl.textContent = '刷新页面后即可启用实时正文与划词采集';
    }
  } else {
    pageMetaEl.textContent = '浏览器内置页 / 非 HTTP 页面不采集';
  }
}

document.addEventListener('DOMContentLoaded', () => {
  void refresh();

  document.getElementById('preset8741')?.addEventListener('click', () => {
    (document.getElementById('hubUrl') as HTMLInputElement).value = 'http://127.0.0.1:8741';
  });
  document.getElementById('preset8765')?.addEventListener('click', () => {
    (document.getElementById('hubUrl') as HTMLInputElement).value = 'http://127.0.0.1:8765';
  });

  document.getElementById('saveBtn')?.addEventListener('click', async () => {
    const hubUrl = (document.getElementById('hubUrl') as HTMLInputElement).value.trim();
    const ownerToken = (document.getElementById('ownerToken') as HTMLInputElement).value.trim();
    const minDwellMs = Number((document.getElementById('minDwell') as HTMLSelectElement).value) || 30_000;
    const enabled = (document.getElementById('enabled') as HTMLInputElement).checked;
    const sidebarEnabled = (document.getElementById('sidebar') as HTMLInputElement).checked;
    await chrome.runtime.sendMessage({
      type: 'SAVE_CONFIG',
      patch: { hubUrl, ownerToken, minDwellMs, enabled, sidebarEnabled },
    });
    setFeedback('设置已保存');
    await refresh();
  });

  document.getElementById('blockDomainBtn')?.addEventListener('click', async () => {
    if (!activeDomain) return;
    await chrome.runtime.sendMessage({
      type: 'BLOCK_DOMAIN',
      domain: activeDomain,
      unblock: isDomainUserBlocked,
    });
    setFeedback(isDomainUserBlocked ? `已恢复采集 ${activeDomain}` : `已屏蔽 ${activeDomain}`);
    await refresh();
  });

  document.getElementById('captureBtn')?.addEventListener('click', async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const noteInput = document.getElementById('pinNote') as HTMLInputElement;
    if (tab?.id !== undefined) {
      const res = await chrome.tabs
        .sendMessage(tab.id, { type: 'CAPTURE_NOW', note: noteInput.value.trim() })
        .catch(() => null);
      if (res?.ok) {
        noteInput.value = '';
        setFeedback(
          res.spooled
            ? `已加入离线队列 (${res.wordCount || 0} 字)`
            : `已收藏入库 · ${res.extractor || 'markdown'} (${res.wordCount || 0} 字)`,
        );
      } else {
        setFeedback('采集未触发（页面受屏蔽或需刷新后重试）');
      }
    }
    await refresh();
  });

  document.getElementById('flushBtn')?.addEventListener('click', async () => {
    const res = await chrome.runtime.sendMessage({ type: 'FLUSH_SPOOL' });
    setFeedback(`已补传 ${res?.sent || 0} 条，剩余 ${res?.remaining || 0} 条`);
    await refresh();
  });

  document.getElementById('openBtn')?.addEventListener('click', async () => {
    const status = await chrome.runtime.sendMessage({ type: 'GET_STATUS' });
    const target = String(status?.activeHubUrl || (document.getElementById('hubUrl') as HTMLInputElement).value.trim()).replace(/\/$/, '');
    await chrome.tabs.create({ url: target });
  });

  document.getElementById('pairVaultBtn')?.addEventListener('click', async () => {
    const res = await chrome.runtime.sendMessage({ type: 'VAULT_PAIR_START' });
    if (res?.ok && res?.alreadyPaired) {
      setFeedback('✓ 已完成自动填表绑定');
    } else if (res?.ok) {
      setFeedback('已打开 Raw Memory，请点击「确认授权自动填表」完成一次性绑定');
    } else {
      setFeedback(`发起授权失败：${res?.error || '未知错误'}`);
    }
    await refresh();
  });

  document.getElementById('pullFillBtn')?.addEventListener('click', async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab?.id === undefined) {
      setFeedback('未检测到可填充标签页');
      return;
    }
    const res = await chrome.runtime.sendMessage({
      type: 'VAULT_POLL_PENDING_FILL',
      tabId: tab.id,
    });
    if (res?.ok && res?.hasPending) {
      const filled = (res.filledFields || []).join(', ') || '无匹配输入框';
      setFeedback(`已自动安全填表（${res.boundOrigin}）：${filled}`);
    } else if (res?.ok) {
      setFeedback(`当前站点 (${res.boundOrigin || activeDomain}) 暂无待填 Vault 授权`);
    } else {
      setFeedback(`拉取失败：${res?.error || '未知错误'}`);
    }
  });

  document.getElementById('blindFillBtn')?.addEventListener('click', async () => {
    const tokenInput = document.getElementById('blindGrantToken') as HTMLInputElement;
    const grantToken = (tokenInput?.value || '').trim();
    if (!grantToken) {
      setFeedback('请先粘贴一次性 Vault 盲填令牌（vgr_...）');
      return;
    }
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab?.id === undefined) {
      setFeedback('未检测到可填充标签页');
      return;
    }
    const res = await chrome.runtime.sendMessage({
      type: 'VAULT_BLIND_FILL',
      grantToken,
      tabId: tab.id,
    });
    if (res?.ok) {
      tokenInput.value = '';
      const filled = (res.filledFields || []).join(', ') || '无匹配输入框';
      setFeedback(`已安全盲填（${res.boundOrigin}）：${filled}`);
    } else {
      setFeedback(`盲填被拒绝：${res?.error || '未知错误'}`);
    }
  });
});
