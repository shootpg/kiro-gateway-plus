const vscode = require('vscode');
const fs = require('fs');
const os = require('os');
const path = require('path');

const DEFAULT_BASE_URL = 'http://localhost:8000';
const SECRET_KEY_NAME = 'kiroQuota.cachedApiKey';
const SECRET_URL_NAME = 'kiroQuota.cachedBaseUrl';

function normalizeBaseUrl(raw) {
  return String(raw || '').trim().replace(/\/+$/, '').replace(/\/v1$/, '');
}

function readClaudeSettingsEnv() {
  try {
    const p = path.join(os.homedir(), '.claude', 'settings.json');
    const obj = JSON.parse(fs.readFileSync(p, 'utf8'));
    return obj && typeof obj.env === 'object' ? obj.env : {};
  } catch {
    return {};
  }
}

async function resolveCredentials(context) {
  const cfg = vscode.workspace.getConfiguration('kiroQuota');
  const cfgUrl = normalizeBaseUrl(cfg.get('baseUrl'));
  const cfgKey = (cfg.get('apiKey') || '').trim();
  if (cfgKey) {
    return { baseUrl: cfgUrl || DEFAULT_BASE_URL, apiKey: cfgKey };
  }

  const env = readClaudeSettingsEnv();
  const envUrl = normalizeBaseUrl(env.ANTHROPIC_BASE_URL);
  const envKey = (env.ANTHROPIC_AUTH_TOKEN || '').trim();
  // Auto-detect any custom self-hosted gateway URL (excluding official api.anthropic.com)
  const isCustomGateway = Boolean(envUrl && envKey && !/api\.anthropic\.com/i.test(envUrl));

  if (isCustomGateway) {
    await context.secrets.store(SECRET_KEY_NAME, envKey);
    await context.secrets.store(SECRET_URL_NAME, envUrl);
    return { baseUrl: cfgUrl || envUrl, apiKey: envKey };
  }

  const savedKey = await context.secrets.get(SECRET_KEY_NAME);
  const savedUrl = await context.secrets.get(SECRET_URL_NAME);
  if (savedKey) {
    return { baseUrl: cfgUrl || normalizeBaseUrl(savedUrl) || DEFAULT_BASE_URL, apiKey: savedKey };
  }

  return { baseUrl: cfgUrl || DEFAULT_BASE_URL, apiKey: '' };
}

function fmt(n) {
  return Number(n || 0).toLocaleString('en-US', { maximumFractionDigits: 2 });
}

function fmtCompact(n) {
  const v = Number(n || 0);
  if (v >= 1000) {
    const k = v / 1000;
    return Number.isInteger(k) ? `${k}k` : `${k.toFixed(1)}k`;
  }
  return fmt(v);
}

function progressBar(pct, width = 16) {
  const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
  const filled = Math.round((clamped / 100) * width);
  return '█'.repeat(filled) + '░'.repeat(width - filled);
}

function activate(context) {
  const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  statusBar.command = 'kiroQuota.refresh';
  statusBar.text = '$(sync~spin) Kiro Quota...';
  statusBar.tooltip = 'Click to refresh Kiro credits';
  statusBar.show();

  let lastBaseUrl = DEFAULT_BASE_URL;
  let timer = null;
  let inFlight = false;

  async function refresh(force = false) {
    if (inFlight) return;
    inFlight = true;
    if (force) {
      statusBar.text = '$(sync~spin) Kiro Refreshing...';
    }
    try {
      const creds = await resolveCredentials(context);
      lastBaseUrl = creds.baseUrl || DEFAULT_BASE_URL;
      if (!creds.apiKey) {
        statusBar.text = '$(warning) Kiro Key Missing';
        statusBar.backgroundColor = undefined;
        statusBar.tooltip = 'Configure kiroQuota.baseUrl / kiroQuota.apiKey in VS Code Settings, or set ANTHROPIC_BASE_URL & ANTHROPIC_AUTH_TOKEN in ~/.claude/settings.json';
        return;
      }

      const ctrl = new AbortController();
      const timeout = setTimeout(() => ctrl.abort(), 10000);
      let data;
      try {
        const res = await fetch(`${lastBaseUrl}/v1/kiro/usage${force ? '?force=1' : ''}`, {
          headers: { Authorization: `Bearer ${creds.apiKey}`, Accept: 'application/json' },
          signal: ctrl.signal,
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        data = await res.json();
      } finally {
        clearTimeout(timeout);
      }

      const p = data.primary;
      const pct = Number(p.plan.percent || 0);
      const bonusRem = Number(p.bonus_total?.remaining || 0);

      let text = `$(sparkle) Kiro ${fmt(p.plan.used)}/${fmt(p.plan.limit)} (${pct.toFixed(1)}%)`;
      if (bonusRem > 0) {
        text += ` · +${fmtCompact(bonusRem)}`;
      }
      statusBar.text = text;

      if (pct >= 90) {
        statusBar.backgroundColor = new vscode.ThemeColor('statusBarItem.errorBackground');
      } else if (pct >= 70) {
        statusBar.backgroundColor = new vscode.ThemeColor('statusBarItem.warningBackground');
      } else {
        statusBar.backgroundColor = undefined;
      }

      const md = new vscode.MarkdownString('', true);
      md.isTrusted = true;
      md.supportThemeIcons = true;
      md.appendMarkdown(`**${p.subscription_title || 'Kiro Pro'} Live Quota**\n\n`);
      md.appendMarkdown(`- **Plan**: \`${fmt(p.plan.used)} / ${fmt(p.plan.limit)}\` (**${pct}%** used, **${fmt(p.plan.remaining)}** left)\n`);
      md.appendMarkdown(`- **Progress**: \`[${progressBar(pct)}]\` ${pct}%\n`);
      if (p.next_reset_date) {
        md.appendMarkdown(`- **Resets**: \`${p.next_reset_date}\` (**${p.days_until_reset}d** left)\n`);
      }
      md.appendMarkdown(`- **Total Remaining**: **${fmt(p.total.remaining)}** credits\n`);
      if (Array.isArray(p.bonuses) && p.bonuses.length > 0) {
        md.appendMarkdown(`\n**Bonus Packs**\n`);
        for (const b of p.bonuses) {
          const exp = b.expires_date ? ` (${b.days_left}d left, expires ${b.expires_date})` : '';
          md.appendMarkdown(`- ${b.name}: \`${fmt(b.used)} / ${fmt(b.limit)}\`${exp}\n`);
        }
      }
      md.appendMarkdown(`\n---\n`);
      md.appendMarkdown(`Updated: ${data.fetched_at}  |  [$(refresh) Refresh](command:kiroQuota.refresh)  |  [$(globe) Dashboard](command:kiroQuota.openDashboard)`);
      statusBar.tooltip = md;
    } catch (err) {
      statusBar.text = '$(error) Kiro Quota Error';
      statusBar.backgroundColor = undefined;
      statusBar.tooltip = `Query failed: ${err.message || err}\nClick to retry`;
    } finally {
      inFlight = false;
    }
  }

  function schedule() {
    if (timer) clearInterval(timer);
    const cfg = vscode.workspace.getConfiguration('kiroQuota');
    const sec = Math.max(30, Number(cfg.get('refreshIntervalSec') || 60));
    timer = setInterval(() => refresh(false), sec * 1000);
  }

  context.subscriptions.push(
    statusBar,
    vscode.commands.registerCommand('kiroQuota.refresh', () => refresh(true)),
    vscode.commands.registerCommand('kiroQuota.openDashboard', () => {
      vscode.env.openExternal(vscode.Uri.parse(`${lastBaseUrl}/quota`));
    }),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration('kiroQuota')) {
        schedule();
        refresh(false);
      }
    }),
    { dispose: () => { if (timer) clearInterval(timer); } }
  );

  refresh(false);
  schedule();
}

function deactivate() {}

module.exports = { activate, deactivate };
