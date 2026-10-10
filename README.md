# kerit-renew

Kerit Cloud（https://billing.kerit.cloud）免费 Discord Bot 每日 heartbeat 自动续期。

## 环境变量

在仓库 `Settings → Secrets and variables → Actions` 中添加以下 Secrets：

| Secret 名称 | 是否必填 | 说明 |
|---|---|---|
| `KERIT_EMAIL` | 二选一 | Kerit 账号邮箱（无 `AUTH_STATE` 时必填） |
| `KERIT_PASSWORD` | 二选一 | Kerit 账号密码（无 `AUTH_STATE` 时必填） |
| `AUTH_STATE` | 二选一 | 登录态 storageState 纯 JSON（推荐，免账密登录） |
| `HC_ACCESSIBILITY` | ❌可选 | hCaptcha 无障碍 cookie（跳过视觉/拖拽题，定期刷新） |
| `NODE_LINK` | ❌可选 | 代理节点地址，例如：vless:// vmess:// trojan:// hysteria2:// anytls://（不配置则直连） |
| `TG_BOT_TOKEN` | ❌可选 | Telegram Bot Token |
| `TG_CHAT_ID` | ❌可选 | Telegram Chat ID |
| `GH_TOKEN` | ❌可选 | GitHub Personal Access Token，用于回写登录态 |

`HC_ACCESSIBILITY` 的获取：访问 `https://dashboard.hcaptcha.com/welcome_accessibility`，点击"设置 Cookie"，从浏览器 Cookie 中复制 `hc_accessibility` 的值。

## 免责声明

**⚠️ 免责声明**：本脚本仅供学习交流使用，使用者需遵守 [Kerit Cloud](https://billing.kerit.cloud) 的服务条款。因使用本脚本造成的任何问题，作者不承担任何责任。
