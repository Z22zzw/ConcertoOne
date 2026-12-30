"""Local integration tests. No external endpoints or real credentials."""
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import test_agent_api
import quota
import quota_reporter
from task_engine import TaskEngine, ACTIVITY_TTL


class TestSnapshots(unittest.TestCase):
    def test_running_delivery_signature_and_unknown_are_disjoint(self):
        now = int(time.time())
        rows = [
            dict(status="running"),
            dict(status="running", runtime_state="working", runtime_updated_at=now-ACTIVITY_TTL-1),
            dict(status="running", runtime_state="working", runtime_updated_at=now),
            dict(status="running", runtime_state="done", submission={"state": "submitted"}),
            dict(status="done"),
            dict(status="verified"),
            dict(status="已完成已验", verification={"by": "owner", "state": "passed"}),
            dict(status="unrecognized"),
            dict(),
            dict(status="blocked"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            engine = TaskEngine(data_dir=tmp)
            src = Path(engine.tasks_file)
            src.write_text(json.dumps([dict(row, title=str(i)) for i, row in enumerate(rows)]))
            raw = src.read_bytes()
            snap = engine.read_tasks(since_rev=0)
            self.assertEqual(src.read_bytes(), raw)
            self.assertEqual(snap["counts"]["review"], 3)
            self.assertEqual(snap["counts"]["running"], 1)
            self.assertEqual(snap["counts"]["done"], 1)
            self.assertEqual(snap["counts"]["unknown"], 4)
            self.assertTrue(all(t["status"] == "已完成待验收" for t in snap["tasks"][:3]))
            self.assertEqual(snap["tasks"][0]["muse_review"]["state"], "none")
            self.assertIsNone(snap["tasks"][2]["verification"]["by"])

    def test_window_matching_and_quota_redaction(self):
        payload = {"rate_limit": {
            "primary_window": {"limit_window_seconds": 604800, "used_percent": 100},
            "secondary_window": {"limit_window_seconds": 18000, "used_percent": 0}}}
        pct = quota_reporter.percentages(payload)
        self.assertEqual(pct, {"remaining_percent_5h": 100, "remaining_percent_week": 0})
        for value in [False, 120, float("nan"), -1, "60"]:
            with self.assertRaises(ValueError):
                quota.report_official({"remaining_percent_week": value})
        self.assertEqual(quota.remaining_usd({"data": {"remaining": "$0.00"}}), 0)
        self.assertIsNone(quota.remaining_usd({"remaining": 42, "currency": "CNY"}))
        self.assertIsNone(quota.remaining_usd({"balance": 42}))
        self.assertIsNone(quota.remaining_usd({"success": False, "remaining": 2}))

    def test_reporter_sends_only_percentages(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / ".codex"
            folder.mkdir()
            token = secrets.token_hex(20)
            (folder / "auth.json").write_text(json.dumps({"tokens": {"access_token": token}}))
            result = {"remaining_percent_week": 81}
            with patch.object(Path, "home", return_value=Path(tmp)), patch.dict(
                    os.environ, {"CONCERTO_PUBLIC_URL": "https://example.invalid"}), patch.object(
                    quota_reporter, "read_secret", return_value=secrets.token_hex(20)), patch.object(
                    quota_reporter, "request_json", side_effect=[
                        {"rate_limit": {"primary_window": {"used_percent": 19, "limit_window_seconds": 604800}}},
                        {"record": {"value": result}}]) as http:
                quota_reporter.send(quota_reporter.collect())
                self.assertEqual(json.loads(http.call_args.args[2]), result)
                self.assertFalse(token in str(http.call_args.args))


class TestRebuildHTTP(unittest.TestCase):
    setUp = test_agent_api.AgentApiIntegrationTest.setUp
    tearDown = test_agent_api.AgentApiIntegrationTest.tearDown
    _req = test_agent_api.AgentApiIntegrationTest._req

    def member(self, name, **options):
        reg = self.api._get_registry()
        ag, token, err = reg.register_agent(reg.create_invite()["token"], name)
        self.assertIsNone(err)
        agent, err = reg.approve_agent(ag["id"], **options)
        self.assertIsNone(err)
        return agent, {"Authorization": "Bearer " + token}

    def post(self, path, data, headers=None):
        code, body, _ = self._req("POST", path, data, headers or {"Cookie": self.owner_cookie})
        return code, body

    def test_callback_delivery_webhook_and_no_automatic_followups(self):
        calls, done = [], threading.Event()

        class Hook(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"reply": "@all 请 Owner 查看"}).encode())
                done.set()

            def log_message(self, *args):
                pass

        hook = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
        self.addCleanup(hook.server_close)
        self.addCleanup(hook.shutdown)
        threading.Thread(target=hook.serve_forever, daemon=True).start()
        watcher, _ = self.member("VPS 老Executor", wake_method="webhook",
                                 wake_url=f"http://127.0.0.1:{hook.server_port}/")
        other, other_headers = self.member("other")
        actor, headers = self.member("agent")
        self.assertEqual(self.post("/api/agents/watcher", {"agent_id": watcher["id"]})[0], 200)
        path = "/agent-api/status"
        code, resp = self.post("/api/tasks/t/assign", {"title": "check", "agent_id": actor["id"]})
        self.assertEqual(code, 200)
        self.assertEqual(self.post(path, {"task_id": "t", "status": "running", "summary": "work"}, other_headers)[0], 403)
        payload = {"task_id": "t", "status": "running", "summary": "work"}
        self.assertEqual(self.post(path, payload, headers)[1]["taskStatus"], "运行中")
        submission = dict(payload, status="done", event_id="once", summary="ready")
        self.assertEqual(self.post(path, submission, headers)[0], 422)
        submission.update(artifacts=["a.txt"])
        self.assertEqual(self.post(path, submission, headers)[1]["taskStatus"], "已完成待验收")
        self.assertTrue(self.post(path, submission, headers)[1]["duplicate"])
        self.assertTrue(done.wait(3))
        self.assertEqual(len(calls), 1)
        self.assertIn("ready", calls[0]["prompt"])
        self.assertEqual(calls[0]["kind"], "callback")
        self.assertFalse(self.post(path, payload, headers)[1]["taskUpdated"])
        reg = self.api._get_registry()
        for _ in range(50):
            if reg.list_messages("task:t")[-1]["author_kind"] == "agent":
                break
            time.sleep(.02)
        self.assertEqual(reg.list_messages("task:t")[-1]["author_kind"], "agent")
        self.assertFalse(reg.pull_inbox(other["id"]))
        code, data, _ = self._req("GET", "/api/triggers", headers={"Cookie": self.owner_cookie})
        self.assertEqual(code, 200)
        self.assertTrue(data["triggers"][watcher["id"]]["acked_at"])
        self.assertEqual(self.post("/api/tasks/t/verify", {"action": "verify"}, headers)[0], 401)
        self.assertEqual(self.post("/api/tasks/t/verify", {"action": "verify"})[1]["task"]["status"], "已完成已验")

    def test_group_media_scopes_and_private_muse(self):
        muse, muse_headers = self.member("Muse")
        agent, headers = self.member("player")
        _, limited = self.member("limited", scopes=["tasks:read"])
        self.assertEqual(self.post("/agent-api/status", {"status": "idle", "summary": "free"}, limited)[0], 403)
        self.assertEqual(self.post("/agent-api/messages", {"body": "hello"}, muse_headers)[0], 403)
        self.assertEqual(self.post("/api/agents/watcher", {"agent_id": muse["id"]})[0], 400)
        self.assertEqual(self.post("/agent-api/status", {"status": "blocked", "summary": "stop", "blocker": "waiting"}, headers)[0], 200)
        _, roster, _ = self._req("GET", "/api/agents", headers={"Cookie": self.owner_cookie})
        entry = next(a for a in roster["agents"] if a["id"] == agent["id"])
        self.assertEqual(entry["activity"]["blocker"], "waiting")
        raw = (Path(__file__).parents[1] / "public" / "favicon.png").read_bytes()

        def upload(data, cookie):
            req = urllib.request.Request(self.base + "/api/chat/media", data, {"Cookie": cookie})
            with urllib.request.urlopen(req) as res:
                return json.load(res)

        for data, cookie, status in [(raw, "", 401), (b"<html>", self.owner_cookie, 400)]:
            with self.assertRaises(urllib.error.HTTPError) as err:
                upload(data, cookie)
            self.assertEqual(err.exception.code, status)
        media = upload(raw, self.owner_cookie)
        self.assertEqual(self.post("/api/chat/messages", {"body": "a", "attachments": ["../tasks.json"]})[0], 400)
        code, body = self.post("/api/chat/messages", {"body": "@all", "attachments": [media["id"]]})
        self.assertEqual(code, 201)
        self.assertEqual([a["name"] for a in body["woken"]], ["player"])
        self.assertEqual(body["message"]["meta"]["attachments"], [media])
        url = self.base + "/agent-api/media/" + media["id"]
        with urllib.request.urlopen(urllib.request.Request(url, headers=dict(headers, Range="bytes=0-7"))) as res:
            self.assertEqual(res.status, 206)
            self.assertEqual(res.read(), raw[:8])
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(urllib.request.Request(url, headers=limited))
        self.assertEqual(err.exception.code, 403)

    def test_quota_auth_history_limit_poll_and_expiry(self):
        secret = secrets.token_hex(24)
        secret_path = Path(self.data_dir) / "quota-test"
        secret_path.write_text(secret)
        with patch.multiple(quota, DATA_DIR=self.data_dir, HISTORY_FILE=self.data_dir + "/history",
                            SECRET_FILE=str(secret_path)):
            path = "/api/quota/report"
            pct = {"remaining_percent_week": 0}
            headers = {"X-Quota-Secret": secret}
            self.assertEqual(self.post(path, pct)[0], 401)
            self.assertEqual(self.post(path, dict(pct, raw="invalid"), headers)[0], 400)
            self.assertEqual(self.post(path, pct, headers)[0], 201)
            with patch.dict(os.environ, {"CATTOKEN_API_KEY": secret}), patch.object(
                    quota, "request_json", return_value={"remaining": 2.5, "private": secret}) as http:
                quota.poll_once()
                self.assertTrue(http.call_args.args[0].endswith("/v1/usage"))
            code, data, _ = self._req("GET", "/api/quota?limit=no", headers={"Cookie": self.owner_cookie})
            self.assertEqual(code, 200)
            official, relay = data["accounts"]
            self.assertEqual(official["current"]["value"], pct)
            self.assertEqual(relay["current"]["value"], 2.5)
            self.assertFalse(secret in Path(quota.HISTORY_FILE).read_text())
            self.assertEqual(self._req("GET", "/api/quota")[0], 401)
            with patch.object(quota.time, "time", return_value=time.time() + 3 * quota.POLL_SECONDS):
                self.assertTrue(all(a["status"] == "unknown" for a in quota.get_quota()["accounts"]))
