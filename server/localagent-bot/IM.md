# 云LocalAgent IM 接入清单（2026-12-26）

架构：IM 平台 → 适配器 → 本机 bot 接口 `127.0.0.1:18111/api/bot/chat` → 云LocalAgent回复。
bot 本体已常驻，记忆与人设一份，各平台共用。凭据走服务器 env 文件（root-only），不进聊天不进仓库。

## 推荐路线：AstrBot 做渠道层（能偷就偷）

开源 AstrBot（AGPL-3.0）现成适配 QQ/OneBot、Telegram、Discord、企业微信、微信公众号、
飞书、钉钉、Slack 等十几个平台，带 WebUI 与插件市场。多平台一起上时部署它做渠道层，
LLM 后端指到云LocalAgent bot 接口即可，不自己捏各平台协议。

## 各平台可行清单

| 平台 | 方式 | Owner 需提供 | 难度/风险 |
|---|---|---|---|
| Telegram | Bot API 长轮询（骨架已写 `im_adapters.py`） | @BotFather 建 bot 的 token | 低，最易先通 |
| Discord | Bot API + Gateway（建议 AstrBot 适配器） | Developer Portal 应用 Bot token + 邀进自己服务器 | 低 |
| QQ | OneBot 11（NapCat/Lagrange 桥接） | 专用 QQ 小号（勿主号）+ OneBot 实现部署 | 中，社区协议有风控 |
| 微信个人号 | 无官方通道，社区协议风控高 | 不推荐挂主号 | 高，不建议 |
| 企业微信/公众号 | 官方应用 API（AstrBot 适配器） | 企业微信或公众号主体 + AppID/Secret | 中，合规 |
| 飞书/钉钉/Slack | 官方开放平台应用 | 对应平台应用凭证 | 中 |

## 今晚已搭骨架

- `im_adapters.py`：Telegram 长轮询适配器完整可跑（填 token 即通），QQ/Discord/微信占位报状态。
- 无凭据时全部 disabled，不注册账号、不报错。

## 卡点（等 Owner）

1. 先通哪个平台？建议 Telegram（token 一填就通）或 Discord。
2. token 通过安全通道填服务器 env，不在聊天里发。
3. QQ 若要上，先备专用小号，接受社区协议风控。
