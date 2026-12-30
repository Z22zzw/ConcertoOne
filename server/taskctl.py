#!/usr/bin/env python3
"""Zero-dependency CLI for Muse to manage Concerto tasks via TaskEngine API.

Replaces raw SSH edits to /var/lib/concerto-console/tasks.json.
Never prints token contents.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)


def _read_token(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError as exc:
        raise RuntimeError(f"无法读取 token 文件 {path}: {exc}") from exc


def _api_request(base_url, method, path, token_file, body=None):
    token = _read_token(token_file)
    if not token:
        raise RuntimeError(f"token 文件为空: {token_file}")
    url = base_url.rstrip("/") + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"X-Muse-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else {}
        except Exception:
            payload = {"error": raw}
        return exc.code, payload


def _split_csv(val):
    if not val:
        return []
    return [p.strip() for p in val.split(",") if p.strip()]


def _new_event_id(prefix):
    return f"{prefix}_{int(time.time())}_{uuid.uuid4().hex[:8]}"


def _emit(code, payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if 200 <= code < 300 else 1


def build_parser():
    p = argparse.ArgumentParser(description="Concerto task control CLI (Muse)")
    p.add_argument(
        "--base-url",
        default=os.environ.get("CONSOLE_API_URL", "http://127.0.0.1:18110"),
        help="Concerto API base URL (default: http://127.0.0.1:18110)",
    )
    p.add_argument(
        "--token-file",
        default=os.environ.get("CONSOLE_MUSE_TOKEN_FILE", "/etc/concerto-console/muse.token"),
        help="Muse token file path",
    )
    p.add_argument(
        "--data-dir",
        default=os.environ.get("CONSOLE_DATA_DIR", "/var/lib/concerto-console"),
        help="Data directory (used by rollback)",
    )

    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dispatch", help="Create or update a dispatched task")
    d.add_argument("--id", required=True)
    d.add_argument("--title", required=True)
    d.add_argument("--assignee", required=True)
    d.add_argument("--channel", default="")
    d.add_argument("--model-tier", default="")
    d.add_argument("--reason", default="")
    d.add_argument("--acceptance", action="append", default=[])
    d.add_argument("--tools", default="")
    d.add_argument("--summary", default="")
    d.add_argument("--status", default="已派单")
    d.add_argument("--session-id", default="")
    d.add_argument("--hidden", action="store_true")
    d.add_argument("--sla-sec", type=int, default=None)
    d.add_argument("--max-retries", type=int, default=None)
    d.add_argument("--no-artifact-required", action="store_true")

    mv = sub.add_parser("muse-verify", help="Mark task as Muse-reviewed (已完成待验收)")
    mv.add_argument("--id", required=True)
    mv.add_argument("--checked", default="")
    mv.add_argument("--unchecked", default="")
    mv.add_argument("--note", default="")
    mv.add_argument("--evidence-url", default="")
    mv.add_argument("--evidence-label", default="")
    mv.add_argument("--summary", default="")
    mv.add_argument("--event-id", default="")

    rj = sub.add_parser("reject", help="Reject task back to executor")
    rj.add_argument("--id", required=True)
    rj.add_argument("--note", default="")
    rj.add_argument("--tags", default="")
    rj.add_argument("--requeue", action="store_true")
    rj.add_argument("--event-id", default="")

    ub = sub.add_parser("unblock", help="Clear blocker and return task to 运行中")
    ub.add_argument("--id", required=True)
    ub.add_argument("--note", default="")
    ub.add_argument("--event-id", default="")

    rv = sub.add_parser("reveal", help="Reveal a hidden task")
    rv.add_argument("--id", required=True)
    rv.add_argument("--event-id", default="")

    ev = sub.add_parser("events", help="List or claim events from consumer queue")
    ev.add_argument("--status", default="pending", choices=["pending", "acked", "all"])
    ev.add_argument("--limit", type=int, default=50)
    ev.add_argument("--claim", action="store_true")
    ev.add_argument("--consumer", default="muse-main")
    ev.add_argument("--lease", type=int, default=180)

    ak = sub.add_parser("ack", help="Acknowledge consumed event IDs")
    ak.add_argument("event_ids", nargs="+")

    sub.add_parser("list", help="List visible tasks from /api/tasks")

    rb = sub.add_parser("rollback", help="List or restore tasks.json backups")
    rb_group = rb.add_mutually_exclusive_group(required=True)
    rb_group.add_argument("--list", action="store_true")
    rb_group.add_argument("--file", dest="backup_file")

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "rollback":
            from task_engine import TaskEngine

            eng = TaskEngine(data_dir=args.data_dir)
            if args.list:
                print(json.dumps({"ok": True, "backups": eng.list_backups()}, ensure_ascii=False, indent=2))
                return 0
            code, payload = eng.rollback_backup(args.backup_file)
            return _emit(code, payload)

        if args.cmd == "list":
            # GET /api/tasks works locally without needing muse token
            url = args.base_url.rstrip("/") + "/api/tasks"
            with urllib.request.urlopen(url, timeout=15) as resp:
                raw = resp.read().decode("utf-8")
                return _emit(resp.status, json.loads(raw) if raw else {})

        if args.cmd == "dispatch":
            body = {
                "id": args.id,
                "title": args.title,
                "assignee": args.assignee,
                "channel": args.channel,
                "model_tier": args.model_tier,
                "dispatch_reason": args.reason,
                "acceptance_criteria": args.acceptance,
                "tools": _split_csv(args.tools),
                "summary": args.summary,
                "status": args.status,
                "hidden": args.hidden,
            }
            if args.session_id:
                body["sessionId"] = args.session_id
            if args.sla_sec is not None:
                body["sla_sec"] = args.sla_sec
            if args.max_retries is not None:
                body["max_retries"] = args.max_retries
            if args.no_artifact_required:
                body["no_artifact_required"] = True
            code, payload = _api_request(args.base_url, "POST", "/api/tasks", args.token_file, body)
            return _emit(code, payload)

        if args.cmd == "muse-verify":
            body = {
                "eventId": args.event_id or _new_event_id("mv"),
                "eventType": "task.muse_verified",
                "taskId": args.id,
                "checked": _split_csv(args.checked),
                "unchecked": _split_csv(args.unchecked),
                "note": args.note,
                "source": "taskctl",
            }
            if args.evidence_url:
                body["evidence_url"] = args.evidence_url
            if args.evidence_label:
                body["evidence_label"] = args.evidence_label
            if args.summary:
                body["summary"] = args.summary
            code, payload = _api_request(args.base_url, "POST", "/api/events", args.token_file, body)
            return _emit(code, payload)

        if args.cmd == "reject":
            body = {
                "eventId": args.event_id or _new_event_id("rej"),
                "eventType": "task.rejected",
                "taskId": args.id,
                "note": args.note,
                "reason_tags": _split_csv(args.tags),
                "requeue": args.requeue,
                "source": "taskctl",
            }
            code, payload = _api_request(args.base_url, "POST", "/api/events", args.token_file, body)
            return _emit(code, payload)

        if args.cmd == "unblock":
            body = {
                "eventId": args.event_id or _new_event_id("unb"),
                "eventType": "task.unblocked",
                "taskId": args.id,
                "note": args.note,
                "source": "taskctl",
            }
            code, payload = _api_request(args.base_url, "POST", "/api/events", args.token_file, body)
            return _emit(code, payload)

        if args.cmd == "reveal":
            body = {
                "eventId": args.event_id or _new_event_id("rev"),
                "eventType": "task.revealed",
                "taskId": args.id,
                "source": "taskctl",
            }
            code, payload = _api_request(args.base_url, "POST", "/api/events", args.token_file, body)
            return _emit(code, payload)

        if args.cmd == "events":
            qs = {"status": args.status, "limit": str(args.limit)}
            if args.claim:
                qs["claim"] = "true"
                qs["consumer"] = args.consumer
                qs["lease_sec"] = str(args.lease)
            path = "/api/events?" + urllib.parse.urlencode(qs)
            code, payload = _api_request(args.base_url, "GET", path, args.token_file)
            return _emit(code, payload)

        if args.cmd == "ack":
            code, payload = _api_request(
                args.base_url, "POST", "/api/events/ack", args.token_file, {"eventIds": args.event_ids}
            )
            return _emit(code, payload)

    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
