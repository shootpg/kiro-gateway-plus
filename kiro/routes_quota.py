# -*- coding: utf-8 -*-
"""
Kiro Quota / Usage Monitoring API & Web Dashboard.
Endpoints:
- GET /v1/kiro/usage  (API-key protected JSON, 30s cache, ?force=1 to bypass)
- GET /quota          (Zero-secret dark HTML dashboard using localStorage API key)
"""

import time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from loguru import logger

from kiro.routes_openai import verify_api_key

router = APIRouter()

_CACHE_TTL_SEC = 30.0
_usage_cache: Dict[str, Any] = {"ts": 0.0, "data": None}
_TZ_SH = timezone(timedelta(hours=8))


def _ts_to_date(ts: Optional[float]) -> Optional[str]:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=_TZ_SH).strftime("%Y-%m-%d")
    except Exception:
        return None


def _days_left(ts: Optional[float], now_ts: float) -> Optional[int]:
    if not ts:
        return None
    try:
        diff = float(ts) - now_ts
        return max(0, int((diff + 86399) // 86400))
    except Exception:
        return None


def _parse_usage_payload(raw: Dict[str, Any], account_id: str) -> Dict[str, Any]:
    now_ts = time.time()
    sub = raw.get("subscriptionInfo") or {}
    overage_cfg = raw.get("overageConfiguration") or {}
    breakdowns = raw.get("usageBreakdownList") or []
    credit_bd = None
    for bd in breakdowns:
        if isinstance(bd, dict) and bd.get("resourceType") == "CREDIT":
            credit_bd = bd
            break
    if credit_bd is None and breakdowns and isinstance(breakdowns[0], dict):
        credit_bd = breakdowns[0]
    credit_bd = credit_bd or {}

    plan_used = float(credit_bd.get("currentUsageWithPrecision") or credit_bd.get("currentUsage") or 0.0)
    plan_limit = float(credit_bd.get("usageLimitWithPrecision") or credit_bd.get("usageLimit") or 0.0)
    plan_remaining = max(0.0, round(plan_limit - plan_used, 2))
    plan_percent = round((plan_used / plan_limit * 100.0), 2) if plan_limit > 0 else 0.0

    next_reset_ts = credit_bd.get("nextDateReset") or raw.get("nextDateReset")

    bonuses_out: List[Dict[str, Any]] = []
    bonus_used_sum = 0.0
    bonus_limit_sum = 0.0
    for b in credit_bd.get("bonuses") or []:
        if not isinstance(b, dict):
            continue
        status = str(b.get("status") or "UNKNOWN").upper()
        b_used = float(b.get("currentUsage") or 0.0)
        b_limit = float(b.get("usageLimit") or 0.0)
        b_rem = max(0.0, round(b_limit - b_used, 2))
        b_pct = round((b_used / b_limit * 100.0), 2) if b_limit > 0 else 0.0
        exp_ts = b.get("expiresAt")
        if status == "ACTIVE":
            bonus_used_sum += b_used
            bonus_limit_sum += b_limit
        bonuses_out.append({
            "name": b.get("displayName") or b.get("description") or "Bonus",
            "status": status,
            "used": round(b_used, 2),
            "limit": round(b_limit, 2),
            "remaining": b_rem,
            "percent": b_pct,
            "expires_ts": exp_ts,
            "expires_date": _ts_to_date(exp_ts),
            "days_left": _days_left(exp_ts, now_ts),
        })

    total_used = round(plan_used + bonus_used_sum, 2)
    total_limit = round(plan_limit + bonus_limit_sum, 2)
    total_remaining = max(0.0, round(total_limit - total_used, 2))
    total_percent = round((total_used / total_limit * 100.0), 2) if total_limit > 0 else 0.0

    return {
        "account_id": account_id,
        "subscription_title": sub.get("subscriptionTitle") or "Kiro",
        "subscription_type": sub.get("type") or "",
        "overage_status": overage_cfg.get("overageStatus") or "DISABLED",
        "overage_used": round(float(credit_bd.get("currentOveragesWithPrecision") or 0.0), 2),
        "plan": {
            "used": round(plan_used, 2),
            "limit": round(plan_limit, 2),
            "remaining": plan_remaining,
            "percent": plan_percent,
        },
        "bonuses": bonuses_out,
        "bonus_total": {
            "used": round(bonus_used_sum, 2),
            "limit": round(bonus_limit_sum, 2),
            "remaining": max(0.0, round(bonus_limit_sum - bonus_used_sum, 2)),
        },
        "total": {
            "used": total_used,
            "limit": total_limit,
            "remaining": total_remaining,
            "percent": total_percent,
        },
        "next_reset_ts": next_reset_ts,
        "next_reset_date": _ts_to_date(next_reset_ts),
        "days_until_reset": _days_left(next_reset_ts, now_ts),
    }


async def _fetch_account_usage(request: Request, account_id: str, auth_manager: Any) -> Dict[str, Any]:
    http_client = request.app.state.http_client
    params = {
        "origin": "AI_EDITOR",
        "resourceType": "AGENTIC_REQUEST",
        "isEmailRequired": "true",
    }
    if getattr(auth_manager, "profile_arn", None):
        params["profileArn"] = auth_manager.profile_arn

    region = getattr(auth_manager, "region", None) or "us-east-1"
    url = f"https://q.{region}.amazonaws.com/getUsageLimits?{urlencode(params)}"

    last_err = None
    for attempt in range(2):
        token = await auth_manager.force_refresh() if attempt == 1 else await auth_manager.get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "User-Agent": "aws-sdk-js/1.0.0 KiroIDE-0.8.0",
            "Accept": "application/json",
        }
        resp = await http_client.get(url, headers=headers, timeout=15.0)
        if resp.status_code == 200:
            return _parse_usage_payload(resp.json(), account_id)
        last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
        if resp.status_code in (401, 403) and attempt == 0:
            logger.warning(f"Kiro usage query got {resp.status_code}, forcing token refresh...")
            continue
        break

    raise RuntimeError(last_err or "Unknown error querying Kiro usage")


@router.get("/v1/kiro/usage", dependencies=[Depends(verify_api_key)])
async def get_kiro_usage(
    request: Request,
    force: bool = Query(False, description="Bypass 30s server cache"),
):
    now_ts = time.time()
    if not force and _usage_cache["data"] is not None and (now_ts - _usage_cache["ts"]) < _CACHE_TTL_SEC:
        cached = dict(_usage_cache["data"])
        cached["cached"] = True
        cached["cache_age_sec"] = round(now_ts - _usage_cache["ts"], 1)
        return cached

    account_manager = getattr(request.app.state, "account_manager", None)
    if not account_manager or not getattr(account_manager, "_accounts", None):
        raise HTTPException(status_code=503, detail="No Kiro accounts available")

    accounts_out: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []

    for acc_id, acc in account_manager._accounts.items():
        try:
            if acc.auth_manager is None:
                await account_manager._initialize_account(acc_id)
            if acc.auth_manager is None:
                errors.append({"account_id": acc_id, "error": "Account not initialized"})
                continue
            item = await _fetch_account_usage(request, acc_id, acc.auth_manager)
            accounts_out.append(item)
        except Exception as e:
            logger.error(f"Failed to fetch Kiro usage for account {acc_id}: {e}")
            errors.append({"account_id": acc_id, "error": str(e)})

    if not accounts_out:
        raise HTTPException(status_code=502, detail={"message": "Failed to fetch Kiro usage", "errors": errors})

    primary = accounts_out[0]
    result = {
        "ok": True,
        "cached": False,
        "cache_age_sec": 0.0,
        "cache_ttl_sec": int(_CACHE_TTL_SEC),
        "fetched_at": datetime.now(tz=_TZ_SH).strftime("%Y-%m-%d %H:%M:%S"),
        "primary": primary,
        "accounts": accounts_out,
        "errors": errors,
    }
    _usage_cache["ts"] = now_ts
    _usage_cache["data"] = result
    return result


_QUOTA_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Kiro 额度监控看板</title>
<style>
  :root {
    --bg: #0d0e12;
    --card: #161820;
    --card-2: #1c1f2b;
    --border: #282c3d;
    --text: #eef0f6;
    --muted: #8b92a8;
    --accent: #8b5cf6;
    --accent-2: #a78bfa;
    --ok: #22c55e;
    --warn: #f59e0b;
    --danger: #ef4444;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    min-height: 100vh;
    padding: 20px 14px 40px;
  }
  .wrap { max-width: 780px; margin: 0 auto; }
  .topbar {
    display: flex; align-items: center; justify-content: space-between;
    gap: 12px; margin-bottom: 18px; flex-wrap: wrap;
  }
  .title-group { display: flex; align-items: center; gap: 10px; }
  .logo {
    width: 34px; height: 34px; border-radius: 10px;
    background: linear-gradient(135deg, #7c3aed, #a855f7);
    display: grid; place-items: center; font-weight: 700; font-size: 16px;
  }
  h1 { font-size: 19px; font-weight: 600; }
  .sub { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  button {
    background: var(--card-2); color: var(--text); border: 1px solid var(--border);
    padding: 7px 13px; border-radius: 9px; cursor: pointer; font-size: 13px;
    transition: all .15s;
  }
  button:hover { border-color: var(--accent); }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 500; }
  button.primary:hover { background: #7c3aed; }
  button:disabled { opacity: .55; cursor: not-allowed; }
  .card {
    background: var(--card); border: 1px solid var(--border);
    border-radius: 14px; padding: 18px 20px; margin-bottom: 14px;
  }
  .badge {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600;
    background: rgba(139,92,246,.16); color: var(--accent-2); border: 1px solid rgba(139,92,246,.35);
  }
  .row { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; flex-wrap: wrap; }
  .big-num { font-size: 32px; font-weight: 700; letter-spacing: -.5px; }
  .big-unit { font-size: 14px; color: var(--muted); margin-left: 4px; }
  .delta { font-size: 12px; color: var(--accent-2); margin-left: 8px; }
  .bar-track {
    width: 100%; height: 10px; background: #232738; border-radius: 999px;
    overflow: hidden; margin: 14px 0 8px;
  }
  .bar-fill {
    height: 100%; width: 0%; border-radius: 999px;
    background: linear-gradient(90deg, #7c3aed, #a855f7);
    transition: width .4s ease;
  }
  .bar-fill.warn { background: linear-gradient(90deg, #d97706, #f59e0b); }
  .bar-fill.danger { background: linear-gradient(90deg, #dc2626, #ef4444); }
  .grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
    gap: 10px; margin-top: 14px;
  }
  .stat {
    background: var(--card-2); border: 1px solid var(--border);
    border-radius: 10px; padding: 12px 14px;
  }
  .stat-k { font-size: 12px; color: var(--muted); }
  .stat-v { font-size: 20px; font-weight: 600; margin-top: 4px; }
  .bonus-item {
    background: var(--card-2); border: 1px solid var(--border);
    border-radius: 10px; padding: 13px 15px; margin-top: 10px;
  }
  .bonus-title { font-size: 14px; font-weight: 600; }
  .bonus-meta { font-size: 12px; color: var(--muted); }
  .auth-box { max-width: 420px; margin: 60px auto; text-align: center; }
  .auth-box input {
    width: 100%; padding: 11px 14px; margin: 14px 0 12px;
    border-radius: 10px; border: 1px solid var(--border);
    background: var(--card-2); color: var(--text); font-size: 14px; outline: none;
  }
  .auth-box input:focus { border-color: var(--accent); }
  .err { color: #fca5a5; background: rgba(239,68,68,.12); border: 1px solid rgba(239,68,68,.3); padding: 10px 12px; border-radius: 9px; font-size: 13px; margin-bottom: 12px; display: none; }
  .footer { text-align: center; font-size: 12px; color: var(--muted); margin-top: 16px; }
  .hidden { display: none !important; }
  label.toggle { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); cursor: pointer; }
</style>
</head>
<body>
<div class="wrap">
  <div id="authView" class="card auth-box hidden">
    <div class="logo" style="margin:0 auto 12px;">K</div>
    <h2>Kiro 额度监控看板</h2>
    <p class="sub" style="margin-top:6px;">请输入 Kiro-Gateway API Key（仅保存在本地浏览器）</p>
    <input id="keyInput" type="password" placeholder="sk-kg-..." autocomplete="off" />
    <div id="authErr" class="err"></div>
    <button class="primary" style="width:100%;padding:10px;" onclick="saveKey()">进入看板</button>
  </div>

  <div id="mainView" class="hidden">
    <div class="topbar">
      <div class="title-group">
        <div class="logo">K</div>
        <div>
          <h1>Kiro 额度监控</h1>
          <div id="updatedAt" class="sub">正在加载...</div>
        </div>
      </div>
      <div class="actions">
        <label class="toggle"><input type="checkbox" id="autoRefresh" checked onchange="toggleAuto()" /> 60秒自动刷新</label>
        <button id="refreshBtn" class="primary" onclick="loadUsage(true)">立即刷新</button>
        <button onclick="logout()">换 Key</button>
      </div>
    </div>

    <div id="mainErr" class="err"></div>

    <div class="card">
      <div class="row">
        <div>
          <span style="font-size:13px;color:var(--muted);">本月计划已用积分</span>
          <div style="margin-top:4px;">
            <span id="planUsed" class="big-num">--</span>
            <span id="planLimit" class="big-unit">/ --</span>
            <span id="planDelta" class="delta"></span>
          </div>
        </div>
        <div style="text-align:right;">
          <span id="planBadge" class="badge">--</span>
          <div id="resetInfo" class="sub" style="margin-top:6px;">重置日期：--</div>
        </div>
      </div>
      <div class="bar-track"><div id="planBar" class="bar-fill"></div></div>
      <div class="row" style="font-size:12px;color:var(--muted);">
        <span id="planPct">0%</span>
        <span id="planRem">计划剩余：--</span>
      </div>

      <div class="grid">
        <div class="stat">
          <div class="stat-k">总可用剩余积分</div>
          <div id="totalRem" class="stat-v" style="color:var(--ok);">--</div>
        </div>
        <div class="stat">
          <div class="stat-k">计划剩余积分</div>
          <div id="statPlanRem" class="stat-v">--</div>
        </div>
        <div class="stat">
          <div class="stat-k">奖励包剩余积分</div>
          <div id="statBonusRem" class="stat-v" style="color:var(--accent-2);">--</div>
        </div>
        <div class="stat">
          <div class="stat-k">超额计费状态</div>
          <div id="overageStat" class="stat-v" style="font-size:16px;margin-top:8px;">--</div>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="row" style="margin-bottom:4px;">
        <h2 style="font-size:15px;">奖励积分包</h2>
        <span id="bonusSummary" class="sub">--</span>
      </div>
      <div id="bonusList"></div>
    </div>

    <div class="footer">数据实时来自 Kiro 官方 getUsageLimits 接口 · 服务端 30 秒缓存保护</div>
  </div>
</div>

<script>
const KEY_STORAGE = 'kiro_quota_api_key';
const PREV_USED_STORAGE = 'kiro_quota_prev_used';
let timer = null;

function getKey() { return localStorage.getItem(KEY_STORAGE) || ''; }
function showErr(elId, msg) {
  const el = document.getElementById(elId);
  if (!msg) { el.style.display = 'none'; el.textContent = ''; }
  else { el.style.display = 'block'; el.textContent = msg; }
}
function fmt(n) { return Number(n || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 }); }

function saveKey() {
  const k = document.getElementById('keyInput').value.trim();
  if (!k) return showErr('authErr', '请输入 API Key');
  localStorage.setItem(KEY_STORAGE, k);
  showErr('authErr', '');
  init();
}
function logout() {
  localStorage.removeItem(KEY_STORAGE);
  if (timer) clearInterval(timer);
  document.getElementById('mainView').classList.add('hidden');
  document.getElementById('authView').classList.remove('hidden');
  document.getElementById('keyInput').value = '';
}
function toggleAuto() {
  if (timer) clearInterval(timer);
  if (document.getElementById('autoRefresh').checked) {
    timer = setInterval(() => loadUsage(false), 60000);
  }
}

async function loadUsage(force) {
  const btn = document.getElementById('refreshBtn');
  btn.disabled = true;
  btn.textContent = '刷新中...';
  showErr('mainErr', '');
  try {
    const base = window.location.pathname.startsWith('/kg/') ? '/kg' : '';
    const url = `${base}/v1/kiro/usage${force ? '?force=1' : ''}`;
    const res = await fetch(url, { headers: { 'Authorization': 'Bearer ' + getKey() } });
    if (res.status === 401) {
      localStorage.removeItem(KEY_STORAGE);
      document.getElementById('mainView').classList.add('hidden');
      document.getElementById('authView').classList.remove('hidden');
      showErr('authErr', 'API Key 无效，请重新输入');
      return;
    }
    if (!res.ok) throw new Error('请求失败 HTTP ' + res.status);
    const data = await res.json();
    render(data);
  } catch (e) {
    showErr('mainErr', '获取额度失败：' + e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '立即刷新';
  }
}

function render(data) {
  const p = data.primary;
  document.getElementById('updatedAt').textContent =
    `更新时间：${data.fetched_at}${data.cached ? `（缓存 ${data.cache_age_sec}s）` : '（实时）'}`;
  document.getElementById('planBadge').textContent = p.subscription_title || 'Kiro';
  document.getElementById('resetInfo').textContent =
    p.next_reset_date ? `重置日期：${p.next_reset_date}（还有 ${p.days_until_reset} 天）` : '重置日期：--';

  const prev = parseFloat(localStorage.getItem(PREV_USED_STORAGE) || 'NaN');
  const cur = p.plan.used;
  const deltaEl = document.getElementById('planDelta');
  if (!isNaN(prev) && cur > prev) {
    deltaEl.textContent = `+${(cur - prev).toFixed(2)} 新增`;
  } else {
    deltaEl.textContent = '';
  }
  localStorage.setItem(PREV_USED_STORAGE, String(cur));

  document.getElementById('planUsed').textContent = fmt(p.plan.used);
  document.getElementById('planLimit').textContent = `/ ${fmt(p.plan.limit)}`;
  document.getElementById('planPct').textContent = `已使用 ${p.plan.percent}%`;
  document.getElementById('planRem').textContent = `计划剩余：${fmt(p.plan.remaining)}`;

  const bar = document.getElementById('planBar');
  bar.style.width = Math.min(100, p.plan.percent) + '%';
  bar.className = 'bar-fill' + (p.plan.percent >= 90 ? ' danger' : p.plan.percent >= 70 ? ' warn' : '');

  document.getElementById('totalRem').textContent = fmt(p.total.remaining);
  document.getElementById('statPlanRem').textContent = fmt(p.plan.remaining);
  document.getElementById('statBonusRem').textContent = fmt(p.bonus_total.remaining);
  document.getElementById('overageStat').textContent =
    p.overage_status === 'DISABLED' ? '已关闭（不会扣超额费）' : `${p.overage_status}（已超 ${fmt(p.overage_used)}）`;

  const list = document.getElementById('bonusList');
  const bonuses = p.bonuses || [];
  document.getElementById('bonusSummary').textContent =
    bonuses.length ? `共 ${bonuses.length} 个奖励包 · 剩余 ${fmt(p.bonus_total.remaining)}` : '暂无奖励包';
  if (!bonuses.length) {
    list.innerHTML = '<div class="sub" style="padding:10px 0;">当前没有激活的奖励积分包</div>';
    return;
  }
  list.innerHTML = bonuses.map(b => {
    const cls = b.percent >= 90 ? ' danger' : b.percent >= 70 ? ' warn' : '';
    const exp = b.expires_date ? `到期 ${b.expires_date}（剩余 ${b.days_left} 天）` : '';
    return `
      <div class="bonus-item">
        <div class="row">
          <div class="bonus-title">${b.name}</div>
          <div class="bonus-meta">${fmt(b.used)} / ${fmt(b.limit)}（${b.percent}%）</div>
        </div>
        <div class="bar-track" style="height:6px;margin:8px 0 6px;">
          <div class="bar-fill${cls}" style="width:${Math.min(100, b.percent)}%"></div>
        </div>
        <div class="row bonus-meta">
          <span>状态：${b.status} · 剩余 ${fmt(b.remaining)}</span>
          <span>${exp}</span>
        </div>
      </div>`;
  }).join('');
}

function init() {
  const k = getKey();
  if (!k) {
    document.getElementById('authView').classList.remove('hidden');
    document.getElementById('mainView').classList.add('hidden');
    return;
  }
  document.getElementById('authView').classList.add('hidden');
  document.getElementById('mainView').classList.remove('hidden');
  loadUsage(false);
  toggleAuto();
}

document.getElementById('keyInput').addEventListener('keydown', e => { if (e.key === 'Enter') saveKey(); });
init();
</script>
</body>
</html>
"""


@router.get("/quota", response_class=HTMLResponse)
async def quota_dashboard():
    return HTMLResponse(content=_QUOTA_HTML)
