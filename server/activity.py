"""Runtime reports are separate from membership, inbox delivery and verification."""
import json
import os
import time

from task_engine import ACTIVITY_TTL, redact_text


def is_muse(agent):
    return (agent.get("kind", "").casefold() == "muse"
            or agent["name"].strip().casefold() in ("muse", "小白狐", "muse 小白狐"))


def can_chat(agent):
    return (agent["status"] == "active" and not is_muse(agent)
            and "chat:read" in agent["scopes"])


def one_line(value):
    return " ".join(redact_text(value or "").split())[:220]


def save_report(registry, agent, state, summary, blocker=""):
    report = {"state": state, "summary": one_line(summary), "at": int(time.time()),
              "blocker": one_line(blocker or summary) if state == "blocked" else ""}
    registry.set_setting("activity:" + agent["id"], json.dumps(report))
    return report


def activity_for(agent, tasks, report):
    now = time.time()
    rows = []
    for task in tasks:
        if task["assignee"].casefold() != agent["name"].casefold():
            continue
        state = {"卡点": "blocked", "运行中": "running", "已完成待验收": "done",
                 "已完成已验": "done", "已接单": "idle"}.get(task["status"], "unknown")
        at = task["runtime_updated_at"]
        if task["status"] in ("已派单", "待派") or not isinstance(at, (float, int)):
            continue
        if state == "idle" and task["runtime_state"] != "idle":
            state = "unknown"
        blocker = (task.get("blocker") or {}).get("message")
        rows.append(dict(state=state, at=at, task_id=task["id"], title=task["title"],
                         summary=one_line(task["summary"] or task["title"]),
                         blocker=one_line(blocker or task["summary"] or task["title"]) if state == "blocked" else ""))
    if report:
        rows.insert(0, report)
    rows.sort(key=lambda x: x["at"], reverse=True)
    blocks = [x for x in rows if x["state"] == "blocked" and (x.get("task_id") or 0 <= now - x["at"] <= ACTIVITY_TTL)]
    running = [x for x in rows if x["state"] == "running" and 0 <= now - x["at"] <= ACTIVITY_TTL]
    latest = rows[0] if rows else {}
    chosen = (blocks or running or [latest])[0]
    result = dict(chosen, running=sum(1 for x in running if x.get("task_id")), blocked=len(blocks),
                  last_at=latest.get("at"), last_activity=latest.get("summary"))
    if not chosen or agent["status"] != "active" or (
            not blocks and not 0 <= now - chosen["at"] <= ACTIVITY_TTL):
        result.update(state="unknown", summary="最近回报已过期" if latest else "暂无执行回报", blocker="")
    return result


def watcher_id(registry):
    target = registry.get_setting("watcher", os.environ.get("CONCERTO_WATCHER", "VPS 老Executor"))
    agent = registry.resolve_agent(target) if target else None
    return agent["id"] if agent and can_chat(agent) else ""


def roster(registry, tasks):
    triggers = registry.latest_triggers()
    messages = registry.recent_messages()
    members = registry.list_agents()
    for agent in members:
        report = json.loads(registry.get_setting("activity:" + agent["id"], "null"))
        agent["activity"] = activity_for(agent, tasks, report)
        # A chat reply is recent activity, never a new runtime signal.
        activity = agent["activity"]
        message = messages.get(agent["id"])
        if message and message["created_at"] > (activity.get("last_at") or 0):
            activity.update(last_at=message["created_at"], last_activity=one_line(message["body"]))
        agent["trigger"] = triggers.get(agent["id"])
        agent["can_chat"] = can_chat(agent)
        agent["private"] = is_muse(agent)
    return {"agents": members, "watcher": watcher_id(registry), "activity_ttl": ACTIVITY_TTL}
