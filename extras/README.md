# Companion Quota Tools (`extras/`)

All three companion tools query the built-in `GET /v1/kiro/usage` endpoint exposed by **kiro-gateway-plus** (protected by your `PROXY_API_KEY`, with all PII stripped server-side).

---

## 1. VS Code Status Bar Extension (`extras/vscode-quota-extension/`)

Displays live Kiro plan credits, usage percentage, bonus pack remaining credits, and an interactive hover card right in VS Code's bottom-right status bar.

### Build & Install
```bash
cd extras/vscode-quota-extension
npx @vscode/vsce package
code --install-extension kiro-quota-monitor-1.0.0.vsix
```
Then reload VS Code (`Ctrl+Shift+P` → `Developer: Reload Window`).

### Configuration
- **Zero-config**: Automatically reads `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` from `~/.claude/settings.json` (and caches them in VS Code `SecretStorage` so the indicator keeps working even if you temporarily switch back to official Claude).
- **Manual override**: Open VS Code Settings → search `kiroQuota` → set `kiroQuota.baseUrl` and `kiroQuota.apiKey`.

---

## 2. Claude Code CLI StatusLine & `/kiro-quota` (`extras/claude-code-statusline/`)

Zero-dependency Node.js (18+) script with 45-second local caching.

### Setup
1. Copy `kiro-quota.mjs` to `~/.claude/scripts/kiro-quota.mjs`.
2. Copy `kiro-quota.md` to `~/.claude/commands/kiro-quota.md` (on Windows, replace `~/.claude/scripts/kiro-quota.mjs` inside `kiro-quota.md` with your full forward-slash path such as `C:/Users/<YOU>/.claude/scripts/kiro-quota.mjs`).
3. Add `statusLine` to `~/.claude/settings.json`:
   ```json
   {
     "statusLine": {
       "type": "command",
       "command": "node ~/.claude/scripts/kiro-quota.mjs"
     }
   }
   ```
4. Test directly in terminal:
   ```bash
   node ~/.claude/scripts/kiro-quota.mjs --full
   ```

---

## 3. CC Switch Usage Query (`extras/cc-switch/kiro-usage-query.js`)

In **CC Switch** → Provider Card → `⋯` → **Configure Usage Query (配置用量查询)**:
1. Enable Usage Query and select **Custom (自定义)**.
2. Leave `API Key` and `Base URL` blank (auto-reuses the provider's settings).
3. Paste the contents of `extras/cc-switch/kiro-usage-query.js` into the Extractor editor.
4. Click **Test Script** → **Save**.
