# bot-hosting-renew

bot-hosting.net Free 档自动续期。免费档 256MB/1 deployment，**每 4 天手动续期一次**（到期前 3 天窗口开启，逾期 3 天宽限后全删）；到期 2026-12-26 10:43 北京。

## 流程（renew.py）

1. **GitHub 登录**（无浏览器，requests）：`github.com/login` 密码 → 2FA authenticator（TOTP 由 secret 生成）→ 回 bot-hosting.net OAuth 拿 `session_token` cookie。
2. 读 `/dash/billings` SSR 里的 `freeRenewalOpensAt` / `freeRenewalDueAt`；**没到窗口就静默退出**（不推 TG）。
3. 窗口内：SeleniumBase UC（xvfb 有头）+ **住宅出口**自渲染 Turnstile widget 取票（sitekey `0x4AAAAAADQmbqPdInKayDXc`，`ts_token.py`）。
4. `POST /api/billing/renew-free {"turnstileToken": ...}` + session cookie。
5. 成功后重读 billings 确认 due 变了才发 TG；`RENEW_TOO_EARLY` 静默；其余失败推 TG。

## 触发

- **主腿**：cron-job.org 每 6 小时 POST 一次 GitHub API `workflow_dispatch`（GA 原生 schedule 对 btpp03 基本不 fire，仅作备用）。
- `workflow_dispatch` 输入 `force=1`：忽略时间窗跑一遍（预期 `RENEW_TOO_EARLY`，用于验证整链，不推 TG）。

## Secrets

| 名称 | 内容 |
|---|---|
| `GH_PASSWORD` `GH_TOTP` | GitHub 登录密码 / authenticator TOTP 密钥（vault handle `vault_cae3e992c2d2`） |
| `GH_EMAIL` | `btpp03@gmail.com` |
| `SUBS_URL` | 家宽出口订阅链接（10 条 vless，sing-box → socks 10801..10810） |
| `TG_BOT_TOKEN` `TG_CHAT_ID` | `@btppnode_bot` → `644320820`（无话题 DM）；只在真成功/失败时推 |

## 已知坑

- `POST /api/billing/renew-free` **只认 dashboard session cookie**，`bhk_` API key 返回 401；公开 API（79 端点）没有续期端点。
- Turnstile **机房 IP 拿不到票**（点击后 token 恒空），必须走住宅出口（`PROXY`）；票一次性、约 5 分钟过期。
- 服务端错误码：`RENEW_TOO_EARLY`（409，正常）、`RENEW_AUTOMATED`（拒绝自动续期，出现就转人工点）、`Bot check failed`（403，换出口重试）。
- GitHub 2FA 表单 POST 到 `/sessions/two-factor`（不是 `/sessions/two-factor/app`；`app` 只是展示页）。
- 浏览器 session 在 `/dash/billings` 与 API 之间不需要绑 UA；带 `Origin`/`Referer` 即可。

## 相关

- 账号登记：`btpp03/agent-accounts` → ACCOUNTS-ALL.md（二号：沙箱/PaaS 段 Bot-Hosting.net 行），本机 `/root/bot-hosting/CREDS.txt`
- 本机调试现场：`/root/bot-hosting/`（session cookie、ts token、gh_login_test.py）
