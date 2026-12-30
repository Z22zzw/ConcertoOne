#!/usr/bin/env python3
"""Concerto Ensemble orchestration: @mentions, prompt assembly, wake dispatch, rate limiting."""
import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timedelta, timezone

from registry import validate_wake_url
from activity import can_chat, is_muse, one_line, watcher_id

_CST = timezone(timedelta(hours=8))
_MAX_PROMPT_CHARS = 12_000
_WEBHOOK_TIMEOUT_SEC = 90
_WEBHOOK_MAX_BYTES = 1_048_576


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code, "redirects disabled for webhook wake", headers, fp
        )


_WEBHOOK_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def _fmt_ts(ts):
    try:
        return datetime.fromtimestamp(int(ts), tz=_CST).strftime("%H:%M:%S")
    except Exception:
        return ""


class _SlidingWindowLimiter:
    def __init__(self, limit, window_sec):
        self.limit = int(limit)
        self.window_sec = int(window_sec)
        self._lock = threading.Lock()
        self._buckets = {}

    def allow(self, key):
        now = time.time()
        cutoff = now - self.window_sec
        with self._lock:
            q = self._buckets.setdefault(str(key), deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.limit:
                retry_after = max(1, int(q[0] + self.window_sec - now))
                return False, retry_after
            q.append(now)
            return True, 0


class EnsembleOrchestrator:
    def __init__(self, registry, engine, bus, public_url="https://console.example.com:8443"):
        self.registry = registry
        self.engine = engine
        self.bus = bus
        self.public_url = (public_url or "https://console.example.com:8443").rstrip("/")
        self._register_limiter = _SlidingWindowLimiter(limit=10, window_sec=300)
        self._chat_limiter = _SlidingWindowLimiter(limit=30, window_sec=600)

    def check_register_rate(self, ip):
        return self._register_limiter.allow(ip or "unknown")

    def check_chat_rate(self, agent_id):
        return self._chat_limiter.allow(agent_id)

    @staticmethod
    def parse_mentions(text, active_agents):
        if not text or "@" not in text:
            return []
        if re.search(r"(?<![A-Za-z0-9_])@all(?![A-Za-z0-9_])", text, re.IGNORECASE):
            return list(active_agents)
        matched = []
        seen = set()
        # Longest name first so prefix names don't shadow longer names
        ordered = sorted(active_agents, key=lambda a: len(a.get("name") or ""), reverse=True)
        for ag in ordered:
            nm = (ag.get("name") or "").strip()
            if not nm or ag["id"] in seen:
                continue
            pat = r"(?<![A-Za-z0-9_])@" + re.escape(nm) + r"(?![A-Za-z0-9_])"
            if re.search(pat, text, re.IGNORECASE):
                text = re.sub(pat, " ", text, flags=re.IGNORECASE)
                seen.add(ag["id"])
                matched.append(ag)
        return matched

    def _find_task_summary(self, task_id):
        if not task_id:
            return None
        try:
            snap = self.engine.read_tasks()
            for t in snap.get("tasks") or []:
                if str(t.get("id")) == str(task_id):
                    return t
        except Exception:
            pass
        return None

    def build_prompt(self, agent, kind, channel, trigger_text="", task_id=None):
        parts = [
            f"你是 Concerto 合奏成员「{agent['name']}」"
            + (f"（角色：{agent['role']}）" if agent.get("role") else "")
            + f"。当前频道：{channel}。"
        ]

        mm = agent.get("memory_mode") or "none"
        if mm == "persona" and agent.get("persona"):
            parts.append(f"[角色人设]\n{agent['persona']}")
        elif mm == "project":
            brief = (self.registry.get_setting("project_brief", "") or "").strip()
            if brief:
                parts.append(f"[项目全局 Brief]\n{brief}")

        if task_id and "tasks:read" in agent["scopes"]:
            t = self._find_task_summary(task_id)
            if t:
                criteria = t.get("acceptance_criteria") or []
                crit_txt = "\n".join(f"- {c}" for c in criteria) if criteria else "（未单独列出，按交付证据核验）"
                parts.append(
                    "[关联任务]\n"
                    f"- ID: {t.get('id')}\n"
                    f"- 标题: {t.get('title')}\n"
                    f"- 状态: {t.get('status')}（执行者：{t.get('assignee') or '未指派'}）\n"
                    f"- 摘要: {t.get('summary') or '暂无'}\n"
                    f"- 验收要点:\n{crit_txt}"
                )

        recent = self.registry.list_messages(channel=channel, limit=20) if can_chat(agent) else []
        if recent:
            lines = [
                f"[{_fmt_ts(m['created_at'])}] {m['author_name']}: {m['body']}"
                for m in recent
            ]
            parts.append("[频道最近对话]\n" + "\n".join(lines)[-2400:])

        if trigger_text:
            parts.append(f"[本次触发 ({kind})]\n{trigger_text}")

        if kind == "assign":
            parts.append(
                "[行动指引]\n"
                "请执行以上指派任务，产出真实可验证结果，完成后在频道汇报交付摘要并附证据（文件路径/PR/命令输出）。"
                "注意：切勿自称「已完成已验」，最终验收权仅属于 Owner。"
            )
        elif kind == "review":
            parts.append(
                "[行动指引]\n"
                "执行者已提交交付，请按验收要点核查真实产物与缺口，在频道直接回复复核结论（已核项、未核项、是否建议 Owner 验收或退回）。"
            )
        else:
            parts.append(
                "[行动指引]\n"
                "请回复你的判断、缺口和建议的下一条指令。由 Owner 决定是否继续派单。"
            )

        full = "\n\n".join(parts)
        if len(full) > _MAX_PROMPT_CHARS:
            full = full[:2400] + "\n…(历史已截断)\n" + full[-9500:]
        return full

    def _wake_webhook_worker(self, agent, item):
        url, err = validate_wake_url(agent.get("wake_url") or "")
        if err or not url:
            return
        payload = json.dumps(
            {
                "id": str(item["id"]),
                "agent": agent["name"],
                "prompt": item["prompt"],
                "kind": item["kind"],
                "channel": item["channel"],
                "task_id": item.get("task_id"),
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        try:
            with _WEBHOOK_OPENER.open(req, timeout=_WEBHOOK_TIMEOUT_SEC) as resp:
                raw = resp.read(_WEBHOOK_MAX_BYTES + 1)
                if len(raw) > _WEBHOOK_MAX_BYTES:
                    return
                data = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        except Exception:
            return
        reply = data.get("reply") if isinstance(data, dict) else None
        if (isinstance(reply, str) and reply.strip()) or (isinstance(data, dict) and data.get("ack") is True):
            self.registry.ack_inbox(agent["id"], [item["id"]])
            self.bus.publish("agents")
        if isinstance(reply, str) and reply.strip() and "chat:post" in agent["scopes"] and not is_muse(agent):
            self.handle_new_message(
                channel=item["channel"],
                author_kind="agent",
                author_id=agent["id"],
                author_name=agent["name"],
                body=reply.strip(),
                hop=item.get("hop", 0),
                task_id=item.get("task_id"),
            )

    def wake(self, agent, inbox_item):
        method = agent.get("wake_method") or "poll"
        if method == "webhook":
            t = threading.Thread(
                target=self._wake_webhook_worker,
                args=(agent, inbox_item),
                daemon=True,
            )
            t.start()
        elif method == "cdp":
            self.engine.enqueue_command(
                "wake_agent",
                inbox_item.get("task_id"),
                None,
                {
                    "agent": agent["name"],
                    "text": (inbox_item.get("prompt") or "")[:4000],
                    "inbox_id": inbox_item["id"],
                    "channel": inbox_item["channel"],
                },
                target="pc-bridge",
            )
            self.registry.post_message(
                channel=inbox_item["channel"],
                author_kind="system",
                author_id="system",
                author_name="系统",
                body=f"已排队 CDP 唤醒 {agent['name']}（待 PC 桥接通过 /api/localagent/heartbeat 领取执行）",
                task_id=inbox_item.get("task_id"),
                meta={"wake_method": "cdp", "agent_id": agent["id"], "inbox_id": inbox_item["id"]},
            )
        self.bus.publish("inbox")
        self.bus.publish("agents")
        self.bus.publish("chat")

    def handle_new_message(
        self,
        channel,
        author_kind,
        author_id,
        author_name,
        body,
        hop=0,
        task_id=None,
        attachments=None,
    ):
        if author_kind == "agent":
            author = self.registry.get_agent(author_id)
            if not author or is_muse(author) or author["status"] != "active" or "chat:post" not in author["scopes"]:
                return None, [], (403, "PRIVATE_AGENT", "此成员不可在频道发言")
        # Only Owner can spend another member's quota. Agent mentions are suggestions.
        active_agents = [a for a in self.registry.list_agents() if can_chat(a)] if author_kind == "owner" else []
        targets = self.parse_mentions(body, active_agents)
        mention_names = [a["name"] for a in targets]

        msg, err = self.registry.post_message(
            channel=channel,
            author_kind=author_kind,
            author_id=author_id,
            author_name=author_name,
            body=body,
            mentions=mention_names,
            task_id=task_id,
            meta={"hop": hop, "attachments": attachments or []},
        )
        if err:
            return None, [], err
        self.bus.publish("chat")

        woken = []
        links = "".join(f"\n附件（需 chat:read） {self.public_url}/agent-api/media/{a['id']}" for a in (attachments or []))
        for ag in targets:
            prompt = self.build_prompt(
                ag,
                kind="mention",
                channel=msg["channel"],
                trigger_text=f"{author_name} 提及了你：{msg['body']}{links}",
                task_id=msg["task_id"],
            )
            item = self.registry.enqueue_inbox(
                agent_id=ag["id"],
                kind="mention",
                channel=msg["channel"],
                prompt=prompt,
                task_id=msg["task_id"],
                message_id=msg["id"],
                hop=hop + 1,
            )
            self.wake(ag, item)
            woken.append({"agent_id": ag["id"], "name": ag["name"], "inbox_id": item["id"]})

        return msg, woken, None

    def assign_task_to_agent(self, task_id, agent, title_override=None, extra=None):
        if is_muse(agent) or "tasks:read" not in agent["scopes"]:
            return 403, {"error": "此成员不可接收频道派单"}
        existing = self._find_task_summary(task_id)
        title = (title_override or (existing.get("title") if existing else "") or "").strip()
        if not title:
            return 404, {"error": f"任务 {task_id} 不存在，且未提供 title"}

        dispatch_body = {
            "id": task_id,
            "title": title,
            "assignee": agent["name"],
            "channel": f"task:{task_id}",
        }
        if isinstance(extra, dict):
            for k in ("summary", "acceptance_criteria", "dispatch_reason", "model_tier", "status"):
                if k in extra and extra[k] is not None:
                    dispatch_body[k] = extra[k]

        code, resp = self.engine.dispatch_task(dispatch_body, "owner")
        if code != 200:
            return code, resp

        ch = f"task:{task_id}"
        msg, _ = self.registry.post_message(
            channel=ch,
            author_kind="system",
            author_id="system",
            author_name="系统",
            body=f"Owner 将任务「{title}」指派给 {agent['name']}",
            mentions=[agent["name"]],
            task_id=task_id,
            meta={"event": "task.assigned", "agent_id": agent["id"]},
        )
        prompt = self.build_prompt(
            agent,
            kind="assign",
            channel=ch,
            trigger_text=f"你被指派执行任务 {task_id}：{title}",
            task_id=task_id,
        )
        item = self.registry.enqueue_inbox(
            agent_id=agent["id"],
            kind="assign",
            channel=ch,
            prompt=prompt,
            task_id=task_id,
            message_id=msg["id"] if msg else None,
            hop=0,
        )
        self.wake(agent, item)
        self.bus.publish("tasks")
        self.bus.publish("chat")
        resp["inbox_id"] = item["id"]
        resp["channel"] = ch
        return 200, resp

    def notify_watcher(self, source, text, task_id=None, message_id=None):
        target = watcher_id(self.registry)
        if not target or source.get("id") == target:
            return None
        agent = self.registry.get_agent(target)
        if not agent or not can_chat(agent) or agent["name"].casefold() == source["name"].casefold():
            return None
        channel = f"task:{task_id}" if task_id else "lobby"
        prompt = one_line(text) + "\n请用一句话向 Owner 汇报进展、卡点或交付缺口，可建议下一条指令。不要派单或验收。"
        item = self.registry.enqueue_inbox(target, "callback", channel, prompt, task_id=task_id, message_id=message_id)
        self.wake(agent, item)
        return {"inbox_id": item["id"], "method": agent["wake_method"], "name": agent["name"]}

    def on_task_event(self, agent, task_id, etype, summary=""):
        labels = {"task.accepted": "已接单", "task.progress": "更新进度", "task.started": "开始执行",
                  "task.idle": "空闲", "task.submitted": "已提交交付，待验收", "task.waiting_approval": "等待审批",
                  "task.paused": "已暂停", "task.blocked": "遇到卡点", "task.error": "执行失败", "task.stalled": "执行停滞"}
        self.bus.publish("tasks")
        if etype not in labels or is_muse(agent):
            return None
        text = one_line(f"{agent['name']} · {task_id} · {labels[etype]} {summary}")
        msg, _ = self.registry.post_message(
            channel=f"task:{task_id}", author_kind="system", author_id="system",
            author_name="系统", body=text, task_id=task_id,
            meta={"event": etype, "agent_id": agent.get("id")})
        self.bus.publish("chat")
        if etype in ("task.submitted", "task.blocked", "task.error", "task.stalled", "task.waiting_approval"):
            return self.notify_watcher(agent, text, task_id, msg["id"] if msg else None)
        return None
