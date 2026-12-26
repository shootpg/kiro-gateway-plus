<div align="center">

# ⚡ Kiro Gateway Plus

**Enhanced Anthropic & OpenAI API Gateway for Kiro — Native 4.6–5.5 Effort, Real Prompt Caching, Binary EventStream, PDF Documents & Live Quota Suite**

🇬🇧 English • [🇨🇳 简体中文](README_ZH.md)

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)](https://fastapi.tiangolo.com/)
[![Upstream](https://img.shields.io/badge/Based%20on-jwadow%2Fkiro--gateway-purple.svg)](https://github.com/jwadow/kiro-gateway)

*Built on top of [`jwadow/kiro-gateway`](https://github.com/jwadow/kiro-gateway) (AGPL-3.0) with deep protocol upgrades focused on delivering a clean, native Claude Code & Claude Desktop experience with zero prompt injection.*

</div>

---

## ✨ What's New vs Upstream `kiro-gateway`

| Capability | Upstream `kiro-gateway` | **Kiro Gateway Plus** |
|---|---|---|
| **Prompt Caching (Anthropic & OpenAI)** | Not wired (`cache_read = 0`, random `conversationId`) | **Full Bedrock `cachePoint`** (`tools` + `history` + `currentMessage`, 4-checkpoint budget) + **stable `conversationId`** + 5-min Bedrock TTL tracker (`cache_read_input_tokens` / `cached_tokens`), cutting real multi-turn Kiro credit burn by **~70%** |
| **AWS EventStream Decoding** | Text regex JSON scanning (vulnerable when replies contain `{"content":` etc.) | **True CRC32-verified binary AWS EventStream frame decoder** dispatching strictly by `:event-type` header + `toolUseEvent` chunk stitching |
| **Extended Thinking & Effort** | Legacy `<thinking_mode>` tag injection | **Native `output_config.effort`** for `claude-opus-5.5`, `claude-sonnet-5.5`, `5`, `4.8`, `4.7`, `4.6` + native `reasoningContentEvent` streaming |
| **Thinking Cryptographic Signatures** | Always synthetic placeholder `sig_...` | **Passes through real upstream AWS `signature_delta`** (`CAQS...`) + **`redacted_thinking`** block support |
| **Native PDF & Document Input** | Replaced with `[Attached document]` placeholder | **Native Kiro `UserInputMessage.documents`** (`PDF / MD / TXT / CSV / DOC / XLS`) with Bedrock-safe name sanitization & deduplication |
| **MCP & Tool Protocol Fidelity** | >64-char MCP names fail 400; `is_error` & `tool_choice` ignored | **Bidirectional lossless >64-char tool name shortening**, `tool_result.is_error` → `"status": "error"`, **`tool_choice`** (`none` / `any` / `tool`), trailing `"{"` prefill cleanup |
| **Streaming Stability & Context Windows** | No keepalive ping; fixed 200K assumption | **15s SSE `ping` keepalive**, automatic empty-response retry, non-retryable `403` circuit-breaker, accurate **1M / 200K** context window map, consistent `KiroIDE 3.5.0` desktop headers |
| **Zero Prompt Pollution** | Clean | **Zero injected persona/override prompts** — preserves native Claude Code & Claude Desktop behavior |
| **Live Kiro Quota Suite** | None | Built-in `GET /v1/kiro/usage` + dark web dashboard `GET /quota` + **VS Code Status Bar extension**, **Claude Code CLI `statusLine`**, and **CC Switch extractor** in [`extras/`](extras/README.md) |

---

## 🚀 Quick Start (Docker Compose)

### 1. Clone & Configure
```bash
git clone https://github.com/shootpg/kiro-gateway-plus.git
cd kiro-gateway-plus
cp .env.example .env
mkdir -p creds debug_logs
```

Edit `.env` and set at least:
```env
PROXY_API_KEY=your-strong-random-api-key
KIRO_CREDS_FILE=/app/creds/kiro-auth-token.json
KIRO_API_REGION=us-east-1
```

### 2. Add Your Kiro Credentials
Place your Kiro OAuth credential file (`kiro-auth-token.json`, typically from `~/.aws/sso/cache/kiro-auth-token.json`) inside `./creds/kiro-auth-token.json`.

### 3. Build & Start
```bash
docker compose up -d --build
```

Verify health:
```bash
curl http://127.0.0.1:8000/health
```

> **Production Tip**: `docker-compose.yml` binds strictly to `127.0.0.1:8000`. Put it behind **Caddy** or **Nginx** with TLS (and `flush_interval -1` for SSE streaming) when exposing over a domain.

---

## 🔌 Client Setup

### Claude Code / Claude Desktop (`~/.claude/settings.json` or CC Switch)
```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:8000",
    "ANTHROPIC_AUTH_TOKEN": "your-strong-random-api-key"
  }
}
```
- Supports `/v1/messages`, `/v1/messages/count_tokens`, and `/v1/chat/completions`.
- Works seamlessly with `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-opus-4-8`, `claude-opus-4-7`, `claude-opus-4-6`, `claude-sonnet-4-6`, `claude-sonnet-4-5`, `claude-haiku-4-5`, etc.

---

## 📊 Live Quota Dashboard & Companion Plugins

Once running, open **`http://127.0.0.1:8000/quota`** in your browser and enter your `PROXY_API_KEY` (stored only in browser `localStorage`) to monitor real-time plan credits, reset countdown, and bonus credit packs.

For IDE & CLI integration, see [`extras/README.md`](extras/README.md):
- **VS Code Status Bar Extension**: [`extras/vscode-quota-extension/`](extras/vscode-quota-extension/)
- **Claude Code CLI `statusLine` + `/kiro-quota`**: [`extras/claude-code-statusline/`](extras/claude-code-statusline/)
- **CC Switch Usage Query Extractor**: [`extras/cc-switch/kiro-usage-query.js`](extras/cc-switch/kiro-usage-query.js)

---

## 📜 Credits, License & Disclaimer

- **Upstream Attribution**: Modified from [`jwadow/kiro-gateway`](https://github.com/jwadow/kiro-gateway) by [@Jwadow](https://github.com/jwadow). Original upstream documentation is preserved under [`docs/`](docs/).
- **License**: Distributed under the **GNU Affero General Public License v3.0 ([AGPL-3.0](LICENSE))**, preserving all original copyright notices.
- **Disclaimer**: This project is an independent, unofficial tool for personal research and educational use only. It is not affiliated with, endorsed by, or sponsored by Amazon Web Services, Kiro, or Anthropic. Using third-party gateways with Kiro credentials may violate Kiro's Terms of Service and could result in account restrictions. Use at your own risk, protect your `PROXY_API_KEY`, and never expose the service publicly without strong authentication and TLS.
