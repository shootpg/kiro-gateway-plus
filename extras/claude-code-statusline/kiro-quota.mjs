#!/usr/bin/env node
// Kiro Quota Monitor for Claude Code statusLine & /kiro-quota slash command
// Zero external dependencies (requires Node.js 18+)

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const CACHE_FILE = path.join(os.tmpdir(), 'kiro-quota-cache.json');
const CACHE_TTL_MS = 45_000;
const FETCH_TIMEOUT_MS = 3500;
const DEFAULT_KIRO_BASE = (process.env.KIRO_GATEWAY_URL || 'http://localhost:8000').replace(/\/+$/, '');

function normalizeBaseUrl(raw) {
  return String(raw || '').trim().replace(/\/+$/, '').replace(/\/v1$/, '');
}

function loadSettingsEnv() {
  try {
    const p = path.join(os.homedir(), '.claude', 'settings.json');
    const obj = JSON.parse(fs.readFileSync(p, 'utf8'));
    return obj && typeof obj.env === 'object' ? obj.env : {};
  } catch {
    return {};
  }
}

function getEndpointConfig(forceDefault) {
  const fileEnv = loadSettingsEnv();
  const baseUrl = normalizeBaseUrl(
    process.env.KIRO_GATEWAY_URL || process.env.ANTHROPIC_BASE_URL || fileEnv.ANTHROPIC_BASE_URL || ''
  );
  const token = (
    process.env.KIRO_GATEWAY_KEY || process.env.ANTHROPIC_AUTH_TOKEN || fileEnv.ANTHROPIC_AUTH_TOKEN || ''
  ).trim();

  // Active automatically whenever Claude Code points to a custom gateway (non-official api.anthropic.com)
  const isCustomGateway = Boolean(baseUrl && token && !/api\.anthropic\.com/i.test(baseUrl));
  if (isCustomGateway) {
    return { active: true, baseUrl, token };
  }
  if (forceDefault && token) {
    return { active: true, baseUrl: baseUrl || DEFAULT_KIRO_BASE, token };
  }
  return { active: false, baseUrl, token };
}

function readCache() {
  try {
    const raw = JSON.parse(fs.readFileSync(CACHE_FILE, 'utf8'));
    if (raw && typeof raw.ts === 'number' && raw.data) return raw;
  } catch {}
  return null;
}

function writeCache(data) {
  try {
    fs.writeFileSync(CACHE_FILE, JSON.stringify({ ts: Date.now(), data }), 'utf8');
  } catch {}
}

async function fetchUsage(baseUrl, token, force = false) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), force ? 10_000 : FETCH_TIMEOUT_MS);
  try {
    const url = `${baseUrl}/v1/kiro/usage${force ? '?force=1' : ''}`;
    const res = await fetch(url, {
      headers: { Authorization: `Bearer ${token}`, Accept: 'application/json' },
      signal: ctrl.signal,
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    writeCache(data);
    return data;
  } finally {
    clearTimeout(timer);
  }
}

function readStdin(timeoutMs = 120) {
  return new Promise((resolve) => {
    if (process.stdin.isTTY) return resolve('');
    let chunks = '';
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      process.stdin.pause();
      resolve(chunks);
    };
    const timer = setTimeout(finish, timeoutMs);
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (c) => { chunks += c; });
    process.stdin.on('end', finish);
    process.stdin.on('error', finish);
  });
}

function fmt(n) {
  return Number(n || 0).toLocaleString('en-US', { maximumFractionDigits: 2 });
}

function progressBar(pct, width = 20) {
  const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
  const filled = Math.round((clamped / 100) * width);
  return '█'.repeat(filled) + '░'.repeat(width - filled);
}

async function runFull() {
  const cfg = getEndpointConfig(true);
  if (!cfg.active || !cfg.token) {
    console.log('⚠️ Kiro Gateway config not found. Set ANTHROPIC_BASE_URL & ANTHROPIC_AUTH_TOKEN in ~/.claude/settings.json (or KIRO_GATEWAY_URL / KIRO_GATEWAY_KEY env vars).');
    return;
  }
  try {
    const data = await fetchUsage(cfg.baseUrl, cfg.token, true);
    const p = data.primary;
    const lines = [];
    lines.push(`### Kiro Live Quota (${p.subscription_title})`);
    lines.push('');
    lines.push(`- **Plan Credits**: \`${fmt(p.plan.used)} / ${fmt(p.plan.limit)}\` (**${p.plan.percent}%** used, **${fmt(p.plan.remaining)}** remaining)`);
    lines.push(`- **Progress**: \`[${progressBar(p.plan.percent)}]\` ${p.plan.percent}%`);
    if (p.next_reset_date) {
      lines.push(`- **Next Reset**: \`${p.next_reset_date}\` (**${p.days_until_reset}** days left)`);
    }
    lines.push(`- **Total Remaining**: **${fmt(p.total.remaining)}** (Plan ${fmt(p.plan.remaining)} + Bonus ${fmt(p.bonus_total.remaining)})`);
    lines.push(`- **Overage**: ${p.overage_status}`);
    if (Array.isArray(p.bonuses) && p.bonuses.length > 0) {
      lines.push('');
      lines.push('**Bonus Credits:**');
      for (const b of p.bonuses) {
        const exp = b.expires_date ? `, expires \`${b.expires_date}\` (${b.days_left}d left)` : '';
        lines.push(`- **${b.name}**: \`${fmt(b.used)} / ${fmt(b.limit)}\` (remaining **${fmt(b.remaining)}**, ${b.status}${exp})`);
      }
    }
    lines.push('');
    lines.push(`> Updated: ${data.fetched_at} · Dashboard: ${cfg.baseUrl}/quota`);
    console.log(lines.join('\n'));
  } catch (err) {
    console.log(`⚠️ Failed to query Kiro quota: ${err.message} (${cfg.baseUrl}/v1/kiro/usage)`);
  }
}

async function runStatusLine() {
  const stdinRaw = await readStdin();
  let ctx = {};
  try {
    if (stdinRaw.trim()) ctx = JSON.parse(stdinRaw);
  } catch {}

  const parts = [];
  const modelName = ctx?.model?.display_name || ctx?.model?.id || '';
  if (modelName) {
    parts.push(`\x1b[36m${modelName}\x1b[0m`);
  }
  const usedPct = ctx?.context_window?.used_percentage;
  if (typeof usedPct === 'number' && !Number.isNaN(usedPct)) {
    const cColor = usedPct >= 80 ? '\x1b[31m' : usedPct >= 60 ? '\x1b[33m' : '\x1b[32m';
    parts.push(`Ctx ${cColor}${Math.round(usedPct)}%\x1b[0m`);
  }

  const cfg = getEndpointConfig(false);
  if (cfg.active) {
    let usage = null;
    const cached = readCache();
    if (cached && (Date.now() - cached.ts) < CACHE_TTL_MS) {
      usage = cached.data;
    } else {
      try {
        usage = await fetchUsage(cfg.baseUrl, cfg.token, false);
      } catch {
        usage = cached?.data || null;
      }
    }

    if (usage?.primary) {
      const p = usage.primary;
      const pct = p.plan.percent;
      const kColor = pct >= 90 ? '\x1b[31m' : pct >= 70 ? '\x1b[33m' : '\x1b[35m';
      let seg = `${kColor}Kiro ${fmt(p.plan.used)}/${fmt(p.plan.limit)} (${pct}%)\x1b[0m`;
      if (p.bonus_total?.remaining > 0) {
        seg += ` · +${fmt(p.bonus_total.remaining)}`;
      }
      if (typeof p.days_until_reset === 'number') {
        seg += ` · ${p.days_until_reset}d`;
      }
      parts.push(seg);
    } else {
      parts.push('\x1b[90mKiro offline\x1b[0m');
    }
  }

  console.log(parts.length ? parts.join(' | ') : 'Kiro Ready');
}

const args = new Set(process.argv.slice(2));
if (args.has('--full') || args.has('--refresh') || args.has('-f')) {
  await runFull();
} else {
  await runStatusLine();
}
