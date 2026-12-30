#!/usr/bin/env python3
"""云LocalAgent IM 适配器骨架 — 把各社交媒体消息转发给本机 bot 接口。

架构：IM 平台 -> 适配器（本文件，各平台一个类）-> POST 127.0.0.1:18111/api/bot/chat
-> 云LocalAgent回复 -> 适配器发回平台。bot 本体与平台解耦，加平台只加适配器。

凭据一律走环境变量 / 服务器 root-only env 文件，绝不进聊天、绝不进仓库。
无凭据时适配器只报告 disabled，不报错、不注册账号。

推荐路线（能偷就偷）：多平台统一用开源 AstrBot（AGPL-3.0，QQ/OneBot、
Telegram、Discord、企业微信、飞书、钉钉、Slack 等适配器现成），把 AstrBot
的 LLM 后端指到本机 bot 接口或让它做渠道层；单平台则用下面原生骨架。
详见同目录 IM.md 清单。
"""
import json
import os
import urllib.request

BOT_URL = os.environ.get("LOCALAGENT_BOT_URL", "http://127.0.0.1:18111/api/bot/chat")


def ask_bot(text, sender="im"):
    req = urllib.request.Request(
        BOT_URL,
        data=json.dumps({"message": text}).encode(),
        headers={"Content-Type": "application/json", "X-Real-IP": f"im-{sender}"},
    )
    with urllib.request.urlopen(req, timeout=130) as r:
        return json.loads(r.read())["reply"]


class TelegramAdapter:
    """需 Owner：@BotFather 建 bot 拿 token，填服务器 env TELEGRAM_BOT_TOKEN。
    长轮询 getUpdates，无需公网回调，最易先通。"""

    name = "telegram"

    def __init__(self):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "")

    def status(self):
        return "ready" if self.token else "disabled: 缺 TELEGRAM_BOT_TOKEN（BotFather 创建）"

    def run(self):  # pragma: no cover - 需 token 才运行
        offset = 0
        while True:
            url = f"https://api.telegram.org/bot{self.token}/getUpdates?timeout=50&offset={offset}"
            with urllib.request.urlopen(url, timeout=60) as r:
                updates = json.loads(r.read()).get("result", [])
            for u in updates:
                offset = u["update_id"] + 1
                msg = u.get("message") or {}
                text, chat_id = msg.get("text"), (msg.get("chat") or {}).get("id")
                if text and chat_id:
                    reply = ask_bot(text, f"tg-{chat_id}")
                    req = urllib.request.Request(
                        f"https://api.telegram.org/bot{self.token}/sendMessage",
                        data=json.dumps({"chat_id": chat_id, "text": reply}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    urllib.request.urlopen(req, timeout=30).read()


class OneBotQQAdapter:
    """需 Owner：一个专用 QQ 小号（勿用主号）+ NapCat/Lagrange 部署 OneBot 11
    实现，WebSocket/HTTP 上报地址填 env ONEBOT_HTTP_URL。腾讯无个人 bot 官方
    通道，此为社区协议，有风控风险。"""

    name = "qq-onebot"

    def __init__(self):
        self.base = os.environ.get("ONEBOT_HTTP_URL", "")

    def status(self):
        return "ready" if self.base else "disabled: 缺 QQ 小号 + NapCat/Lagrange OneBot 实现"


class DiscordAdapter:
    """需 Owner：Discord Developer Portal 建应用拿 Bot token，
    填 env DISCORD_BOT_TOKEN，并把 bot 邀进自己的服务器。Gateway 长连接，
    建议直接用 AstrBot 的 Discord 适配器，骨架此处只占位。"""

    name = "discord"

    def __init__(self):
        self.token = os.environ.get("DISCORD_BOT_TOKEN", "")

    def status(self):
        return "ready" if self.token else "disabled: 缺 DISCORD_BOT_TOKEN（Developer Portal 创建）"


class WeChatAdapter:
    """微信个人号无官方 bot 通道；社区协议（WeChatFerry 等）风控高，不推荐主号。
    合规路线：企业微信应用 / 微信公众号，需 Owner 企业微信或公众号主体 +
    AppID/Secret，走 AstrBot 对应适配器。"""

    name = "wechat"

    def status(self):
        return "disabled: 个人微信无官方通道；需企业微信/公众号主体凭证（不建议个人协议挂主号）"


ADAPTERS = [TelegramAdapter(), OneBotQQAdapter(), DiscordAdapter(), WeChatAdapter()]

if __name__ == "__main__":
    for a in ADAPTERS:
        print(f"{a.name}: {a.status()}")
