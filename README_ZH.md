<div align="center">

# ⚡ Kiro Gateway Plus

**面向 Claude Code / Claude Desktop 深度优化的 Kiro API 网关 — 全系 4.6–5.5 原生 Effort、真·Prompt Caching、二进制 EventStream、原生 PDF 文档与实时额度监控全家桶**

[🇬🇧 English](README.md) • 🇨🇳 简体中文

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)](https://fastapi.tiangolo.com/)
[![Upstream](https://img.shields.io/badge/Based%20on-jwadow%2Fkiro--gateway-purple.svg)](https://github.com/jwadow/kiro-gateway)

*基于 [`jwadow/kiro-gateway`](https://github.com/jwadow/kiro-gateway)（AGPL-3.0）深度二次开发，专注还原最接近 Claude 官方的原生体验，**零提示词注入污染**。*

</div>

---

## ✨ 相对原版 `kiro-gateway` 的核心增强

| 能力维度 | 原版 `kiro-gateway` | **Kiro Gateway Plus** |
|---|---|---|
| **Prompt Caching（Anthropic + OpenAI 双路由）** | 未打 `cachePoint`，每轮随机 `conversationId`，缓存为 0 | 完整映射 Bedrock **`cachePoint`**（`tools` + `history` + `currentMessage`，严守 4 断点上限）+ **会话级稳定 `conversationId`** + Bedrock 5 分钟滑动 TTL 追踪，多轮实测真实 Kiro 积分消耗直降 **~70%** |
| **AWS EventStream 流解码** | 文本正则扫 JSON（正文出现 `{"content":` 等字面量易误吞） | **真·二进制 AWS EventStream 帧解码器**（CRC32 校验 + 严格按 `:event-type` 分发 + 同 `toolUseId` 分片无缝拼接） |
| **Extended Thinking 与思考档位** | 仅老版 `<thinking_mode>` 假标签注入 | **`4.6 / 4.7 / 4.8 / 5 / 5.5` 全系原生 `output_config.effort`** + 原生 `reasoningContentEvent` 流式思考折叠框 |
| **思考加密签名与密文块** | 始终编造占位 `sig_...` | **原样透传 AWS 真实加密 `signature_delta`**（`CAQS...`）+ **`redacted_thinking`** 兼容 |
| **原生 PDF / 文档多模态** | 降级为 `[Attached document]` 占位符 | 原生接入 Kiro **`UserInputMessage.documents`**（支持 `PDF / MD / TXT / CSV / DOC / XLS`），自动清洗中文/特殊字符文件名并去重 |
| **MCP 与工具协议细节** | >64 字符 MCP 工具名报 400；忽略 `is_error` 与 `tool_choice` | **>64 字符 MCP 工具名双向无损缩短/还原**、`tool_result.is_error` → `"status": "error"`、**`tool_choice`**（`none` / `any` / `tool`）、清理末尾单字符 `"{"` prefill |
| **流式稳定性与上下文窗口** | 无心跳保活；固定 200K 上下文 | **15s SSE `ping` 保活**、空响应自动重试、不可重试 `403` 快速熔断、准确区分 **1M / 200K** 上下文模型、与 Desktop OAuth 一致的 `KiroIDE 3.5.0` 桌面端请求头 |
| **零提示词污染** | 无注入 | **不注入任何洗脑/身份覆盖提示词**，完整保留 Claude Code 与 Claude Desktop 原生人格 |
| **实时额度监控全家桶** | 无 | 内置 `GET /v1/kiro/usage` 脱敏接口 + 暗色网页看板 `GET /quota` + [`extras/`](extras/README.md) 配套 **VS Code 状态栏插件 / Claude Code `statusLine` / CC Switch 提取脚本** |

---

## 🚀 5 分钟快速部署（Docker Compose）

### 1. 克隆并准备配置
```bash
git clone https://github.com/shootpg/kiro-gateway-plus.git
cd kiro-gateway-plus
cp .env.example .env
mkdir -p creds debug_logs
```

编辑 `.env`，至少填写以下关键项：
```env
PROXY_API_KEY=请换成高强度随机密钥
KIRO_CREDS_FILE=/app/creds/kiro-auth-token.json
KIRO_API_REGION=us-east-1
```

### 2. 放入 Kiro 凭证
将登录 Kiro 后生成的凭证文件（通常位于 `~/.aws/sso/cache/kiro-auth-token.json`）放入项目的 `./creds/kiro-auth-token.json`。

### 3. 构建并启动
```bash
docker compose up -d --build
```

检查健康状态：
```bash
curl http://127.0.0.1:8000/health
```

> **公网部署建议**：`docker-compose.yml` 默认仅监听 `127.0.0.1:8000`。若需公网访问，请在前面挂 **Caddy** 或 **Nginx** 开启 HTTPS（SSE 流式反代记得关闭缓冲，如 Caddy 加 `flush_interval -1`）。

---

## 🔌 客户端接入

### Claude Code / Claude Desktop / CC Switch
在 `~/.claude/settings.json`（或 CC Switch 供应商配置）填入：
```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:8000",
    "ANTHROPIC_AUTH_TOKEN": "你的 PROXY_API_KEY"
  }
}
```
- 同时兼容 `/v1/messages`、`/v1/messages/count_tokens` 和 OpenAI 格式 `/v1/chat/completions`。
- 支持 `claude-opus-5-5`、`claude-sonnet-5-5`、`claude-opus-4-8`、`claude-opus-4-7`、`claude-opus-4-6`、`claude-sonnet-4-6`、`claude-sonnet-4-5`、`claude-haiku-4-5` 等模型名自动规范化。

---

## 📊 实时额度看板与配套插件

启动后，浏览器直接访问 **`http://127.0.0.1:8000/quota`**，输入你的 `PROXY_API_KEY`（仅保存在浏览器本地 `localStorage`）即可查看本月计划积分、重置倒计时与奖励积分包余额。

[`extras/`](extras/README.md) 目录内置了 3 套零敏感信息配套工具：
- **VS Code 底部状态栏监控插件**：[`extras/vscode-quota-extension/`](extras/vscode-quota-extension/)
- **Claude Code CLI 状态栏与 `/kiro-quota` 命令**：[`extras/claude-code-statusline/`](extras/claude-code-statusline/)
- **CC Switch 额度查询提取器脚本**：[`extras/cc-switch/kiro-usage-query.js`](extras/cc-switch/kiro-usage-query.js)

---

## 📜 致谢、开源协议与免责声明

- **上游致谢**：本项目基于 [@Jwadow](https://github.com/jwadow) 开发的 [`jwadow/kiro-gateway`](https://github.com/jwadow/kiro-gateway) 二次开发，原版多语言文档完整保留在 [`docs/`](docs/) 目录中。
- **开源协议**：遵循 **GNU Affero General Public License v3.0（[AGPL-3.0](LICENSE)）**，完整保留原作者版权声明。
- **免责声明**：本项目仅供个人学习与技术研究使用，与 AWS、Kiro、Anthropic 无任何官方关联。通过第三方网关调用 Kiro 凭证可能违反相关服务条款并存在账号受限风险，请自行评估并承担风险；切勿在未配置强密钥与 HTTPS 的情况下将端口暴露至公网。
