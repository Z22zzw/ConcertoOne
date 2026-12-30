#!/usr/bin/env python3
"""Concerto Ensemble local management CLI (for root/maintainer on the VPS)."""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)

from registry import ALL_SCOPES, Registry

_CST = timezone(timedelta(hours=8))


def _fmt_ts(ts):
    if not ts:
        return "—"
    return datetime.fromtimestamp(int(ts), tz=_CST).strftime("%Y-%m-%d %H:%M CST")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Concerto Ensemble management CLI")
    ap.add_argument(
        "--data-dir",
        default=os.environ.get("CONSOLE_DATA_DIR", "/var/lib/concerto-console"),
    )
    ap.add_argument(
        "--public-url",
        default=os.environ.get("CONCERTO_PUBLIC_URL", "https://console.example.com:8443"),
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_inv = sub.add_parser("invite", help="Create a one-time onboarding invite link")
    p_inv.add_argument("--label", default="", help="Human label, e.g. 'VPS Executor'")
    p_inv.add_argument("--kind", default="generic", help="Preset kind: codex-cli|antigravity-cli|muse|generic")
    p_inv.add_argument("--ttl", type=float, default=24.0, help="TTL in hours (default 24)")
    p_inv.add_argument("--json", action="store_true")

    sub.add_parser("invites", help="List recent invites")

    p_rev = sub.add_parser("revoke-invite", help="Revoke an unused invite by token_id")
    p_rev.add_argument("token_id")

    p_ag = sub.add_parser("agents", help="List registered agents")
    p_ag.add_argument("--json", action="store_true")

    p_app = sub.add_parser("approve", help="Approve a pending agent and set profile")
    p_app.add_argument("ident", help="Agent id or name")
    p_app.add_argument("--avatar", default=None)
    p_app.add_argument("--role", default=None)
    p_app.add_argument("--capabilities", default=None, help="Comma-separated tags")
    p_app.add_argument("--scopes", default=None, help="Comma-separated scopes (default: all non-verify scopes)")
    p_app.add_argument("--memory", dest="memory_mode", choices=["none", "persona", "project"], default=None)
    p_app.add_argument("--persona", default=None)
    p_app.add_argument("--wake", dest="wake_method", choices=["poll", "webhook", "cdp"], default=None)
    p_app.add_argument("--wake-url", default=None)

    p_dis = sub.add_parser("disable", help="Disable an agent")
    p_dis.add_argument("ident", help="Agent id or name")

    p_br = sub.add_parser("brief", help="Get or set project_brief")
    br_sub = p_br.add_subparsers(dest="brief_cmd", required=True)
    br_sub.add_parser("get")
    p_bset = br_sub.add_parser("set")
    p_bset.add_argument("--file", default=None)
    p_bset.add_argument("--text", default=None)

    args = ap.parse_args(argv)
    reg = Registry(args.data_dir)
    base = args.public_url.rstrip("/")

    if args.cmd == "invite":
        inv = reg.create_invite(label=args.label, preset_kind=args.kind, ttl_hours=args.ttl)
        url = f"{base}/join/{inv['token']}"
        paste_text = f"请阅读并严格按说明接入 Concerto 合奏：{url}"
        out = {
            "token_id": inv["token_id"],
            "url": url,
            "paste_text": paste_text,
            "preset_kind": inv["preset_kind"],
            "label": inv["label"],
            "expires_at": inv["expires_at"],
            "expires_at_cst": _fmt_ts(inv["expires_at"]),
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"邀请 ID   : {out['token_id']}")
            print(f"预设类型  : {out['preset_kind']} ({out['label'] or '无备注'})")
            print(f"有效期至  : {out['expires_at_cst']}")
            print(f"邀请链接  : {out['url']}")
            print(f"发给 Agent: {out['paste_text']}")
        return 0

    if args.cmd == "invites":
        for inv in reg.list_invites():
            print(
                f"{inv['token_id']}  [{inv['state']:<7}]  {inv['preset_kind']:<16}  "
                f"label={inv['label'] or '-':<14}  exp={_fmt_ts(inv['expires_at'])}  used_by={inv['used_by'] or '-'}"
            )
        return 0

    if args.cmd == "revoke-invite":
        ok = reg.revoke_invite(args.token_id)
        print("revoked" if ok else "not found or already used")
        return 0 if ok else 1

    if args.cmd == "agents":
        items = reg.list_agents()
        if args.json:
            print(json.dumps(items, ensure_ascii=False, indent=2))
        else:
            if not items:
                print("（暂无已注册成员）")
            for a in items:
                print(
                    f"{a['id']}  [{a['status']:<8}]  {a['name']:<16}  kind={a['kind']:<15}  "
                    f"role={a['role'] or '-':<8}  mem={a['memory_mode']:<7}  wake={a['wake_method']}"
                )
        return 0

    if args.cmd == "approve":
        ag = reg.resolve_agent(args.ident)
        if not ag:
            print(f"error: agent '{args.ident}' not found", file=sys.stderr)
            return 1
        overrides = {}
        if args.avatar is not None:
            overrides["avatar"] = args.avatar
        if args.role is not None:
            overrides["role"] = args.role
        if args.capabilities is not None:
            overrides["capabilities"] = [x.strip() for x in args.capabilities.split(",") if x.strip()]
        if args.scopes is not None:
            overrides["scopes"] = [x.strip() for x in args.scopes.split(",") if x.strip()]
        else:
            overrides["scopes"] = ag.get("scopes") or list(ALL_SCOPES)
        if args.memory_mode is not None:
            overrides["memory_mode"] = args.memory_mode
        if args.persona is not None:
            overrides["persona"] = args.persona
        if args.wake_method is not None:
            overrides["wake_method"] = args.wake_method
        if args.wake_url is not None:
            overrides["wake_url"] = args.wake_url
        updated, err = reg.approve_agent(ag["id"], **overrides)
        if err:
            print(f"error: {err[2]}", file=sys.stderr)
            return 1
        print(json.dumps(updated, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "disable":
        ag = reg.resolve_agent(args.ident)
        if not ag:
            print(f"error: agent '{args.ident}' not found", file=sys.stderr)
            return 1
        updated, err = reg.disable_agent(ag["id"])
        if err:
            print(f"error: {err[2]}", file=sys.stderr)
            return 1
        print(f"disabled {updated['name']} ({updated['id']})")
        return 0

    if args.cmd == "brief":
        if args.brief_cmd == "get":
            print(reg.get_setting("project_brief", ""))
            return 0
        if args.file:
            with open(args.file, "r", encoding="utf-8") as fh:
                content = fh.read()
        elif args.text is not None:
            content = args.text
        else:
            content = sys.stdin.read()
        reg.set_setting("project_brief", content[:20000])
        print(f"project_brief updated ({len(content[:20000])} chars)")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
