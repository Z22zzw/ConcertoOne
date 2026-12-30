#!/usr/bin/env python3
"""End-to-end HTTP + SSE tests for Concerto Ensemble agent API & Owner management API."""
import base64
import hashlib
import hmac
import importlib
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

_SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)


def _make_sso_cookie(secret_hex, user="owner"):
    raw = base64.urlsafe_b64encode(
        json.dumps(
            {"u": user, "exp": int(time.time()) + 3600, "iat": int(time.time()), "sid": "testsid01"},
            separators=(",", ":"),
        ).encode()
    ).decode().rstrip("=")
    sig = hmac.new(bytes.fromhex(secret_hex), raw.encode(), hashlib.sha256).hexdigest()
    return f"sso={raw}.{sig}"


class AgentApiIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = self.tmp.name
        self.sso_secret = secrets.token_hex(32)
        self.sso_cfg = os.path.join(self.data_dir, "sso_config.json")
        with open(self.sso_cfg, "w") as fh:
            json.dump({"secret": self.sso_secret, "salt": secrets.token_hex(16), "hash": "00"}, fh)

        self._orig_env = {k: os.environ.get(k) for k in ("CONSOLE_DATA_DIR", "CONSOLE_TASKS_FILE", "CONSOLE_EVENTS_DB", "CONSOLE_TASK_AUDIT_LOG", "SSO_SECRET_FILE", "CONCERTO_PUBLIC_URL")}
        os.environ["CONSOLE_DATA_DIR"] = self.data_dir
        os.environ["CONSOLE_TASKS_FILE"] = os.path.join(self.data_dir, "tasks.json")
        os.environ["CONSOLE_EVENTS_DB"] = os.path.join(self.data_dir, "events.db")
        os.environ["CONSOLE_TASK_AUDIT_LOG"] = os.path.join(self.data_dir, "audit.jsonl")
        os.environ["SSO_SECRET_FILE"] = self.sso_cfg
        os.environ["CONCERTO_PUBLIC_URL"] = "https://concerto.example.test"

        import api as api_mod
        self.api = importlib.reload(api_mod)
        self.api.DATA_DIR = self.data_dir
        self.api.TASKS_FILE = os.environ["CONSOLE_TASKS_FILE"]
        self.api.EVENTS_DB = os.environ["CONSOLE_EVENTS_DB"]
        self.api.TASK_AUDIT_LOG = os.environ["CONSOLE_TASK_AUDIT_LOG"]
        self.api.set_task_engine(None)

        self.server = self.api.create_server("127.0.0.1", 0, start_sampler=False)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.owner_cookie = _make_sso_cookie(self.sso_secret)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _req(self, method, path, body=None, headers=None, expect_json=True):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            if isinstance(body, (dict, list)):
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
            elif isinstance(body, bytes):
                data = body
            else:
                data = str(body).encode("utf-8")
        req = urllib.request.Request(f"{self.base}{path}", data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                raw = r.read()
                return r.status, (json.loads(raw.decode()) if expect_json else raw.decode("utf-8", errors="replace")), dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                parsed = json.loads(raw.decode()) if expect_json else raw.decode("utf-8", errors="replace")
            except Exception:
                parsed = raw.decode("utf-8", errors="replace")
            return e.code, parsed, dict(e.headers)

    def test_full_onboarding_dispatch_callback_cdp_and_sse(self):
        # 1. Auth guards: Owner APIs require SSO cookie; Agent APIs require Bearer token
        code, _, _ = self._req("GET", "/api/agents")
        self.assertEqual(code, 401)
        code, _, _ = self._req("GET", "/agent-api/tasks")
        self.assertEqual(code, 401)
        code, _, _ = self._req("GET", "/api/stream")
        self.assertEqual(code, 401)

        # 2. Owner creates invites for codex-cli and Muse
        w_hdr = {"Cookie": self.owner_cookie}
        code, inv_resp, _ = self._req(
            "POST",
            "/api/agents/invites",
            {"label": "VPS Executor", "preset_kind": "codex-cli", "ttl_hours": 24},
            headers=w_hdr,
        )
        self.assertEqual(code, 201)
        raw_invite = inv_resp["url"].rsplit("/join/", 1)[1]

        # 3. GET /join/<token> returns markdown with CONCERTO_PUBLIC_URL; invalid returns 410
        code, md, hdrs = self._req("GET", f"/join/{raw_invite}", expect_json=False)
        self.assertEqual(code, 200)
        self.assertIn("text/markdown", hdrs.get("Content-Type", ""))
        self.assertIn("https://concerto.example.test", md)
        self.assertIn(raw_invite, md)

        code_bad, _, _ = self._req("GET", "/join/nonexistent_token_xyz", expect_json=False)
        self.assertEqual(code_bad, 410)

        # 4. Agent registers -> pending; /me works, /inbox returns 403 PENDING_APPROVAL
        code, reg_resp, _ = self._req(
            "POST",
            "/agent-api/register",
            {"invite": raw_invite, "name": "codex-cli", "kind": "codex-cli", "capabilities": ["代码"]},
        )
        self.assertEqual(code, 201)
        codex_id = reg_resp["agent_id"]
        codex_tok = reg_resp["token"]
        c_hdr = {"Authorization": f"Bearer {codex_tok}"}

        code, me_resp, _ = self._req("GET", "/agent-api/me", headers=c_hdr)
        self.assertEqual(code, 200)
        self.assertEqual(me_resp["agent"]["status"], "pending")

        code, inbox_denied, _ = self._req("GET", "/agent-api/inbox?wait=0", headers=c_hdr)
        self.assertEqual(code, 403)
        self.assertEqual(inbox_denied.get("code"), "PENDING_APPROVAL")

        # 5. Owner approves codex-cli, and registers+approves Muse (cdp + persona)
        code, app_resp, _ = self._req(
            "POST",
            f"/api/agents/{codex_id}/approve",
            {"role": "执行", "avatar": "/"},
            headers=w_hdr,
        )
        self.assertEqual(code, 200)
        self.assertEqual(app_resp["agent"]["status"], "active")

        reg = self.api._get_registry()
        muse_inv = reg.create_invite(label="Muse", preset_kind="muse")
        muse_ag, _, _ = reg.register_agent(muse_inv["token"], "Muse", kind="muse")
        reg.approve_agent(
            muse_ag["id"],
            role="总调度",
            memory_mode="persona",
            persona="你是小白狐 Muse",
            wake_method="cdp",
        )

        # 6. Owner dispatches two tasks: one for codex-cli, one for Muse
        eng = self.api._get_task_engine()
        c1, _ = eng.dispatch_task({"id": "t-codex-1", "title": "修闪烁", "assignee": "待定"}, "owner")
        self.assertEqual(c1, 200)
        c2, _ = eng.dispatch_task({"id": "t-other-2", "title": "其他任务", "assignee": "Muse"}, "owner")
        self.assertEqual(c2, 200)

        code, asgn_resp, _ = self._req(
            "POST",
            "/api/tasks/t-codex-1/assign",
            {"agent_id": codex_id},
            headers=w_hdr,
        )
        self.assertEqual(code, 200)

        # codex-cli receives assign inbox
        code, inb, _ = self._req("GET", "/agent-api/inbox?wait=0", headers=c_hdr)
        self.assertEqual(code, 200)
        self.assertEqual(len(inb["items"]), 1)
        self.assertEqual(inb["items"][0]["kind"], "assign")

        # codex-cli cannot touch task assigned to Muse -> 403 NOT_ASSIGNEE
        code, deny_resp, _ = self._req(
            "POST",
            "/agent-api/tasks/t-other-2/claim",
            {"summary": "try steal"},
            headers=c_hdr,
        )
        self.assertEqual(code, 403)
        self.assertEqual(deny_resp.get("code"), "NOT_ASSIGNEE")

        # 7. codex-cli executes claim -> progress -> complete
        code, _r1, _ = self._req("POST", "/agent-api/tasks/t-codex-1/claim", {"summary": "开始修"}, headers=c_hdr)
        self.assertEqual(code, 200)
        code, _r2, _ = self._req("POST", "/agent-api/tasks/t-codex-1/progress", {"summary": "定位完根因"}, headers=c_hdr)
        self.assertEqual(code, 200)
        code, _r3, _ = self._req(
            "POST",
            "/agent-api/tasks/t-codex-1/complete",
            {"summary": "修复完成", "artifacts": ["src/App.jsx"]},
            headers=c_hdr,
        )
        self.assertEqual(code, 200)

        # Verify delivery awaiting Owner with submission.state == submitted
        snap = eng.read_tasks()
        t1 = [t for t in snap["tasks"] if t["id"] == "t-codex-1"][0]
        self.assertEqual(t1["status"], "已完成待验收")
        self.assertEqual(t1["submission"]["state"], "submitted")

        # Verify task channel has system messages
        code, ch_msgs, _ = self._req("GET", "/api/chat/messages?channel=task:t-codex-1", headers=w_hdr)
        self.assertEqual(code, 200)
        bodies = [m["body"] for m in ch_msgs["messages"]]
        self.assertTrue(any("已提交交付" in b for b in bodies))

        # A private Muse never receives automatic channel work.
        self.assertEqual(reg.pull_inbox(muse_ag["id"]), [])
        self.assertEqual(eng.pop_pending_commands(target="pc-bridge"), [])

        # 8. SSE /api/stream delivers event: chat within 3 seconds
        got_chat = threading.Event()

        def _sse_reader():
            req = urllib.request.Request(f"{self.base}/api/stream", headers=w_hdr)
            with urllib.request.urlopen(req, timeout=6) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line == "event: chat":
                        got_chat.set()
                        break

        t_sse = threading.Thread(target=_sse_reader, daemon=True)
        t_sse.start()
        time.sleep(0.25)
        code, _, _ = self._req("POST", "/api/chat/messages", {"channel": "lobby", "body": "hello SSE"}, headers=w_hdr)
        self.assertEqual(code, 201)
        self.assertTrue(got_chat.wait(timeout=3.0), "SSE did not emit event: chat within 3s")


if __name__ == "__main__":
    unittest.main()
