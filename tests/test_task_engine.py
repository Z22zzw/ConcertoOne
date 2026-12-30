#!/usr/bin/env python3
"""Isolated automated tests for Concerto P0 TaskEngine, API routes, and taskctl."""
import base64
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_DIR = os.path.join(REPO_ROOT, "server")
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import api  # noqa: E402
from task_engine import TaskEngine  # noqa: E402


def _make_sso_cookie(secret_hex, user="owner", ttl=3600):
    payload = json.dumps({"u": user, "exp": int(time.time()) + ttl, "sid": "test-sid-1"}).encode("utf-8")
    raw = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    sig = hmac.new(bytes.fromhex(secret_hex), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"sso={raw}.{sig}"


class TaskEngineIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="concerto-p0-test-")
        self.data_dir = os.path.join(self.tmp, "data")
        self.share_dir = os.path.join(self.tmp, "share")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.share_dir, exist_ok=True)

        self.tasks_file = os.path.join(self.data_dir, "tasks.json")
        self.events_db = os.path.join(self.data_dir, "events.db")
        self.audit_log = os.path.join(self.data_dir, "task-events.jsonl")
        self.localagent_file = os.path.join(self.data_dir, "localagent-local.json")
        self.worker_token = "wrk_" + "a" * 32
        self.muse_token = "mus_" + "b" * 32
        self.worker_token_file = os.path.join(self.tmp, "worker.token")
        self.muse_token_file = os.path.join(self.tmp, "muse.token")
        with open(self.worker_token_file, "w", encoding="utf-8") as fh:
            fh.write(self.worker_token)
        with open(self.muse_token_file, "w", encoding="utf-8") as fh:
            fh.write(self.muse_token)

        self.sso_secret_hex = "cd" * 32
        self.sso_config_file = os.path.join(self.tmp, "sso.json")
        with open(self.sso_config_file, "w", encoding="utf-8") as fh:
            json.dump({"secret": self.sso_secret_hex}, fh)

        self.prev_env = {
            k: os.environ.get(k)
            for k in ("SSO_SECRET_FILE", "CONSOLE_DATA_DIR", "CONSOLE_MUSE_TOKEN_FILE", "CONSOLE_WORKER_TOKEN_FILE")
        }
        os.environ["SSO_SECRET_FILE"] = self.sso_config_file
        os.environ["CONSOLE_DATA_DIR"] = self.data_dir
        os.environ["CONSOLE_MUSE_TOKEN_FILE"] = self.muse_token_file
        os.environ["CONSOLE_WORKER_TOKEN_FILE"] = self.worker_token_file

        self.prev_api_attrs = (
            api.DATA_DIR,
            api.TASKS_FILE,
            api.EVENTS_DB,
            api.TASK_AUDIT_LOG,
            api.LOCALAGENT_FILE,
            api.LOCALAGENT_HEARTBEAT_TOKEN_FILE,
            api.MUSE_TOKEN_FILE,
            api.SHARE_ROOT,
        )
        api.DATA_DIR = self.data_dir
        api.TASKS_FILE = self.tasks_file
        api.EVENTS_DB = self.events_db
        api.TASK_AUDIT_LOG = self.audit_log
        api.LOCALAGENT_FILE = self.localagent_file
        api.LOCALAGENT_HEARTBEAT_TOKEN_FILE = self.worker_token_file
        api.MUSE_TOKEN_FILE = self.muse_token_file
        api.SHARE_ROOT = self.share_dir
        api.set_task_engine(None)

        self.server = api.create_server("127.0.0.1", 0, start_sampler=False)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.owner_cookie = _make_sso_cookie(self.sso_secret_hex)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        (
            api.DATA_DIR,
            api.TASKS_FILE,
            api.EVENTS_DB,
            api.TASK_AUDIT_LOG,
            api.LOCALAGENT_FILE,
            api.LOCALAGENT_HEARTBEAT_TOKEN_FILE,
            api.MUSE_TOKEN_FILE,
            api.SHARE_ROOT,
        ) = self.prev_api_attrs
        api.set_task_engine(None)
        for k, v in self.prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method, path, body=None, headers=None):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            return exc.code, json.loads(raw) if raw else {}

    def _worker_hdr(self):
        return {"X-Worker-Token": self.worker_token}

    def _localagent_hdr(self):
        return {"X-LocalAgent-Token": self.worker_token}

    def _muse_hdr(self):
        return {"X-Muse-Token": self.muse_token}

    def _sso_hdr(self):
        return {"Cookie": self.owner_cookie}

    def _read_audit(self):
        if not os.path.exists(self.audit_log):
            return []
        with open(self.audit_log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def _dispatch(self, tid="t1", **extra):
        body = {
            "id": tid,
            "title": f"Task {tid}",
            "assignee": "Codex Sol",
            "channel": "codex-vps",
            "model_tier": "sol-medium",
            "dispatch_reason": "test dispatch",
            "acceptance_criteria": ["tests pass"],
            "tools": ["python3"],
        }
        body.update(extra)
        code, res = self._req("POST", "/api/tasks", body, self._muse_hdr())
        self.assertEqual(code, 200, res)
        return res

    # ---------------- Tests ----------------

    def test_three_tier_write_locks(self):
        self._dispatch("t1")

        # Unauthenticated direct Owner controls -> 401
        for action in ("verify", "approve", "pause"):
            code, _ = self._req("POST", f"/api/tasks/t1/{action}", {})
            self.assertEqual(code, 401, action)

        # Worker & Muse attempting task.verified via event API -> 403 FORBIDDEN_VERIFIER
        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "e_w_ver", "eventType": "task.verified", "taskId": "t1"},
            self._worker_hdr(),
        )
        self.assertEqual(code, 403)
        self.assertEqual(res.get("code"), "FORBIDDEN_VERIFIER")

        code, res = self._req(
            "POST",
            "/api/localagent/event",
            {"eventId": "e_m_ver", "eventType": "task.verified", "taskId": "t1"},
            self._muse_hdr(),
        )
        self.assertEqual(code, 403)
        self.assertEqual(res.get("code"), "FORBIDDEN_VERIFIER")

        # Security alert queued and audit logged
        code, evs = self._req("GET", "/api/events?status=pending", headers=self._muse_hdr())
        self.assertEqual(code, 200)
        self.assertTrue(any(e["eventType"] == "security.alert" for e in evs["events"]))
        audit = self._read_audit()
        self.assertTrue(any(a["outcome"] == "security_violation" for a in audit))

        # Worker attempting privileged Muse events -> 403 FORBIDDEN_ACTOR
        for etype in ("task.muse_verified", "task.dispatched", "task.revealed"):
            code, res = self._req(
                "POST",
                "/api/events",
                {"eventId": f"e_priv_{etype}", "eventType": etype, "taskId": "t1"},
                self._worker_hdr(),
            )
            self.assertEqual(code, 403, etype)
            self.assertEqual(res.get("code"), "FORBIDDEN_ACTOR")

        # Token-only POST to SSO-only verify endpoint -> 403 FORBIDDEN_VERIFIER
        for hdr in (self._worker_hdr(), self._muse_hdr()):
            code, res = self._req("POST", "/api/tasks/t1/verify", {"action": "verify"}, hdr)
            self.assertEqual(code, 403)
            self.assertEqual(res.get("code"), "FORBIDDEN_VERIFIER")

        # Worker cannot dispatch -> 403
        code, res = self._req(
            "POST", "/api/tasks", {"id": "t2", "title": "x", "assignee": "LocalAgent"}, self._worker_hdr()
        )
        self.assertEqual(code, 403)

    def test_option_a_full_flow_and_legacy_completed_alias(self):
        self._dispatch("t1")

        # accepted -> 已接单
        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "e1", "eventType": "task.accepted", "taskId": "t1"},
            self._worker_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["taskStatus"], "已接单")

        # started -> 运行中 + working
        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "e2", "eventType": "task.started", "taskId": "t1", "summary": "started work"},
            self._worker_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["taskStatus"], "运行中")

        # submitted without evidence -> 422 MISSING_EVIDENCE
        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "e_noart", "eventType": "task.submitted", "taskId": "t1", "summary": "done?"},
            self._worker_hdr(),
        )
        self.assertEqual(code, 422)
        self.assertEqual(res.get("code"), "MISSING_EVIDENCE")

        # Legacy alias task.completed with artifacts -> awaiting Owner
        code, res = self._req(
            "POST",
            "/api/localagent/event",
            {
                "eventId": "e3",
                "eventType": "task.completed",
                "taskId": "t1",
                "summary": "built output",
                "artifacts": ["dist/index.html", "https://example.com/report"],
            },
            self._localagent_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["taskStatus"], "已完成待验收")

        code, snap = self._req("GET", "/api/tasks")
        self.assertEqual(code, 200)
        self.assertEqual(snap["counts"]["muse_review"], 1)
        self.assertEqual(snap["counts"]["running"], 0)
        self.assertEqual(snap["counts"]["review"], 1)
        self.assertEqual(snap["counts"]["done"], 0)
        task = snap["tasks"][0]
        self.assertEqual(task["status"], "已完成待验收")
        self.assertEqual(task["submission"]["state"], "submitted")
        self.assertEqual(task["muse_review"]["state"], "pending")
        self.assertEqual(task["submission"]["artifacts"], ["dist/index.html", "https://example.com/report"])

        # Muse verifies -> 已完成待验收, still unverified by Owner
        code, res = self._req(
            "POST",
            "/api/events",
            {
                "eventId": "e4",
                "eventType": "task.muse_verified",
                "taskId": "t1",
                "checked": ["dist built", "tests green"],
                "unchecked": ["visual mobile layout"],
                "note": "checked core artifact",
            },
            self._muse_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["taskStatus"], "已完成待验收")

        code, snap = self._req("GET", "/api/tasks")
        self.assertEqual(snap["counts"]["review"], 1)
        self.assertEqual(snap["counts"]["done"], 0)
        t = snap["tasks"][0]
        self.assertEqual(t["verification"]["state"], "unverified")
        self.assertEqual(t["muse_review"]["checked"], ["dist built", "tests green"])
        self.assertEqual(t["muse_review"]["unchecked"], ["visual mobile layout"])

        # Owner SSO verify -> 已完成已验
        code, res = self._req(
            "POST",
            "/api/tasks/t1/verify",
            {"action": "verify", "note": "looks good", "expected_revision": t["revision"]},
            self._sso_hdr(),
        )
        self.assertEqual(code, 200, res)
        self.assertEqual(res["task"]["status"], "已完成已验")
        self.assertEqual(res["task"]["verification"]["state"], "passed")

        code, snap = self._req("GET", "/api/tasks")
        self.assertEqual(snap["counts"]["done"], 1)

        # Already verified task ignores worker events (immutability)
        for etype, eid in (("task.submitted", "e_after1"), ("task.error", "e_after2"), ("task.waiting_approval", "e_after3")):
            code, res = self._req(
                "POST",
                "/api/events",
                {"eventId": eid, "eventType": etype, "taskId": "t1", "artifacts": ["x.txt"]},
                self._worker_hdr(),
            )
            self.assertEqual(code, 200)
            self.assertFalse(res["taskUpdated"])
            self.assertEqual(res["reason"], "already_verified")
            self.assertEqual(res["taskStatus"], "已完成已验")

    def test_sacp_negative_terminal_precedence_and_no_regression(self):
        # Order 1: submitted (attempt 1) then error (attempt 1) -> 卡点
        self._dispatch("t_ord1")
        self._req("POST", "/api/events", {"eventId": "o1_s", "eventType": "task.started", "taskId": "t_ord1"}, self._worker_hdr())
        self._req(
            "POST",
            "/api/events",
            {"eventId": "o1_sub", "eventType": "task.submitted", "taskId": "t_ord1", "attempt": 1, "artifacts": ["a.bin"]},
            self._worker_hdr(),
        )
        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "o1_err", "eventType": "task.error", "taskId": "t_ord1", "attempt": 1, "summary": "post-check failed"},
            self._worker_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["taskStatus"], "卡点")
        _, snap = self._req("GET", "/api/tasks")
        t1 = [x for x in snap["tasks"] if x["id"] == "t_ord1"][0]
        self.assertEqual(t1["submission"]["state"], "rejected")
        self.assertEqual(t1["artifacts"], ["a.bin"])

        # Order 2: error (attempt 1) then delayed submitted (attempt 1) -> negative wins!
        self._dispatch("t_ord2")
        self._req("POST", "/api/events", {"eventId": "o2_s", "eventType": "task.started", "taskId": "t_ord2"}, self._worker_hdr())
        self._req(
            "POST",
            "/api/events",
            {"eventId": "o2_err", "eventType": "task.error", "taskId": "t_ord2", "attempt": 1, "summary": "boom"},
            self._worker_hdr(),
        )
        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "o2_sub", "eventType": "task.submitted", "taskId": "t_ord2", "attempt": 1, "artifacts": ["b.bin"]},
            self._worker_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertFalse(res["taskUpdated"])
        self.assertEqual(res["reason"], "negative_terminal_precedence")
        self.assertEqual(res["taskStatus"], "卡点")

        # New attempt via task.started increments attempt to 2 and allows new submit
        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "o2_restart", "eventType": "task.started", "taskId": "t_ord2"},
            self._worker_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["attempt"], 2)
        self.assertEqual(res["taskStatus"], "运行中")

        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "o2_sub2", "eventType": "task.submitted", "taskId": "t_ord2", "attempt": 2, "artifacts": ["b2.bin"]},
            self._worker_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertTrue(res["taskUpdated"])
        self.assertEqual(res["taskStatus"], "已完成待验收")

        # Late task.accepted while 运行中 does not regress
        code, res = self._req(
            "POST",
            "/api/events",
            {"eventId": "o2_late_acc", "eventType": "task.accepted", "taskId": "t_ord2"},
            self._worker_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertFalse(res["taskUpdated"])
        self.assertEqual(res["reason"], "no_regression")

    def test_obsidian_reject_reopen_pause_and_approval(self):
        # Reject & Reopen
        self._dispatch("t_obs")
        self._req("POST", "/api/events", {"eventId": "ob_sub", "eventType": "task.submitted", "taskId": "t_obs", "no_artifact_reason": "cfg"}, self._worker_hdr())
        self._req("POST", "/api/events", {"eventId": "ob_mv", "eventType": "task.muse_verified", "taskId": "t_obs", "checked": ["a"]}, self._muse_hdr())

        code, res = self._req(
            "POST",
            "/api/tasks/t_obs/verify",
            {"action": "reject", "reason_tags": ["未对齐原意"], "note": "keep group A"},
            self._sso_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["task"]["status"], "已接单")
        self.assertEqual(res["task"]["attempt"], 2)
        self.assertEqual(len(res["task"]["rejections"]), 1)
        self.assertEqual(res["task"]["rejections"][0]["reason_tags"], ["未对齐原意"])

        # Resubmit -> muse_verify -> verify -> reopen
        self._req("POST", "/api/events", {"eventId": "ob_sub2", "eventType": "task.submitted", "taskId": "t_obs", "attempt": 2, "artifacts": ["v2.wav"]}, self._worker_hdr())
        self._req("POST", "/api/events", {"eventId": "ob_mv2", "eventType": "task.muse_verified", "taskId": "t_obs", "checked": ["v2"]}, self._muse_hdr())
        code, res = self._req("POST", "/api/tasks/t_obs/verify", {"action": "verify", "note": "ok v2"}, self._sso_hdr())
        self.assertEqual(res["task"]["status"], "已完成已验")

        code, res = self._req("POST", "/api/tasks/t_obs/verify", {"action": "reopen", "note": "changed mind"}, self._sso_hdr())
        self.assertEqual(code, 200)
        self.assertEqual(res["task"]["status"], "已接单")
        self.assertEqual(res["task"]["attempt"], 3)
        self.assertEqual(res["task"]["verification"]["state"], "reopened")
        self.assertGreaterEqual(len(res["task"]["verification"]["history"]), 2)

        # Pause -> heartbeat pending_commands -> ack -> worker paused -> resume
        code, res = self._req("POST", "/api/tasks/t_obs/pause", {"action": "pause", "reason": "hold on"}, self._sso_hdr())
        self.assertEqual(code, 200)
        self.assertEqual(res["task"]["pause_state"], "pause_requested")

        code, hb = self._req("POST", "/api/localagent/heartbeat", {"bridge_ok": True}, self._localagent_hdr())
        self.assertEqual(code, 200)
        self.assertEqual(len(hb["pending_commands"]), 1)
        cmd = hb["pending_commands"][0]
        self.assertEqual(cmd["cmdType"], "task.pause")

        code, hb2 = self._req(
            "POST",
            "/api/localagent/heartbeat",
            {"bridge_ok": True, "ack_command_ids": [cmd["cmdId"]]},
            self._localagent_hdr(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(hb2["pending_commands"], [])

        code, res = self._req("POST", "/api/events", {"eventId": "ob_paused", "eventType": "task.paused", "taskId": "t_obs"}, self._worker_hdr())
        self.assertEqual(code, 200)
        self.assertEqual(res["taskStatus"], "卡点")

        code, res = self._req("POST", "/api/tasks/t_obs/pause", {"action": "resume"}, self._sso_hdr())
        self.assertEqual(code, 200)
        self.assertEqual(res["task"]["pause_state"], "none")
        self.assertEqual(res["task"]["status"], "已接单")

        # Structured approval: approve & danger-reject
        self._req(
            "POST",
            "/api/events",
            {
                "eventId": "ob_apr1",
                "eventType": "task.waiting_approval",
                "taskId": "t_obs",
                "summary": "need ok",
                "approval": {
                    "prompt_id": "p1",
                    "title": "Reload nginx",
                    "question": "Proceed?",
                    "command": "curl https://user:secretpass@example.com -H 'Authorization: Bearer mytok123'",
                    "options": [
                        {"id": "approve", "label": "批准", "style": "primary"},
                        {"id": "reject", "label": "拒绝", "style": "danger"},
                    ],
                },
            },
            self._worker_hdr(),
        )
        _, snap = self._req("GET", "/api/tasks")
        t = snap["tasks"][0]
        self.assertEqual(snap["counts"]["waiting_approval"], 1)
        cmd_text = t["blocker"]["approval"]["command"]
        self.assertNotIn("secretpass", cmd_text)
        self.assertNotIn("mytok123", cmd_text)

        # Wrong prompt_id -> 409
        code, res = self._req("POST", "/api/tasks/t_obs/approve", {"prompt_id": "wrong", "option_id": "approve"}, self._sso_hdr())
        self.assertEqual(code, 409)

        # Valid approve -> 运行中 + command in heartbeat outbox
        code, res = self._req("POST", "/api/tasks/t_obs/approve", {"prompt_id": "p1", "option_id": "approve"}, self._sso_hdr())
        self.assertEqual(code, 200)
        self.assertEqual(res["task"]["status"], "已接单")
        # Retrying identical approval after blocker cleared -> idempotent 200
        code, idem = self._req("POST", "/api/tasks/t_obs/approve", {"prompt_id": "p1", "option_id": "approve"}, self._sso_hdr())
        self.assertEqual(code, 200)
        self.assertTrue(idem.get("idempotent"))
        # Retrying same prompt with different option -> 409 ALREADY_RESOLVED
        code, conf = self._req("POST", "/api/tasks/t_obs/approve", {"prompt_id": "p1", "option_id": "reject"}, self._sso_hdr())
        self.assertEqual(code, 409)
        self.assertEqual(conf.get("code"), "ALREADY_RESOLVED")
        _, hb3 = self._req("POST", "/api/localagent/heartbeat", {"bridge_ok": True}, self._localagent_hdr())
        self.assertTrue(any(c["cmdType"] == "approval.resolved" and c["payload"]["approved"] is True for c in hb3["pending_commands"]))

        # Danger/reject option keeps 卡点
        self._req(
            "POST",
            "/api/events",
            {
                "eventId": "ob_apr2",
                "eventType": "task.waiting_approval",
                "taskId": "t_obs",
                "approval": {
                    "prompt_id": "p2",
                    "question": "Drop cache?",
                    "options": [
                        {"id": "approve", "label": "批准", "style": "primary"},
                        {"id": "reject", "label": "拒绝", "style": "danger"},
                    ],
                },
            },
            self._worker_hdr(),
        )
        code, res = self._req("POST", "/api/tasks/t_obs/approve", {"prompt_id": "p2", "option_id": "reject"}, self._sso_hdr())
        self.assertEqual(code, 200)
        self.assertEqual(res["task"]["status"], "卡点")
        self.assertIn("已拒绝审批", res["task"]["summary"])

    def test_dedupe_lease_since_rev_hidden_redaction_external_edit_corrupt(self):
        self._dispatch("t_vis")
        self._dispatch("t_hid", hidden=True)

        # Hidden never leaks in GET /api/tasks or counts
        code, snap = self._req("GET", "/api/tasks")
        self.assertEqual(code, 200)
        self.assertEqual(snap["total"], 1)
        self.assertEqual([t["id"] for t in snap["tasks"]], ["t_vis"])

        rev = snap["revision"]
        code, same = self._req("GET", f"/api/tasks?since_rev={rev}")
        self.assertEqual(code, 200)
        self.assertTrue(same["unchanged"])

        # Optimistic lock conflict
        code, res = self._req("POST", "/api/tasks/t_vis/pause", {"action": "pause", "expected_revision": 999}, self._sso_hdr())
        self.assertEqual(code, 409)
        self.assertEqual(res["code"], "REVISION_CONFLICT")

        # Worker event on hidden task + secret redaction
        ev_body = {
            "eventId": "dup_1",
            "eventType": "task.progress",
            "taskId": "t_hid",
            "summary": "token Bearer abcdef123 sk-1234567890abcd ghp_1234567890abcd",
        }
        code, res = self._req("POST", "/api/events", ev_body, self._worker_hdr())
        self.assertEqual(code, 200)
        self.assertTrue(res["taskUpdated"])

        # Duplicate exact payload -> 200 duplicate:true
        code, res = self._req("POST", "/api/events", ev_body, self._worker_hdr())
        self.assertEqual(code, 200)
        self.assertTrue(res["duplicate"])

        # Duplicate ID different payload -> 409 EVENT_ID_CONFLICT
        code, res = self._req("POST", "/api/events", dict(ev_body, summary="changed!"), self._worker_hdr())
        self.assertEqual(code, 409)
        self.assertEqual(res["code"], "EVENT_ID_CONFLICT")

        # Hidden still hidden after update
        _, snap2 = self._req("GET", "/api/tasks")
        self.assertEqual(snap2["total"], 1)

        # Claim/lease: muse-a claims, muse-b gets 0
        code, c1 = self._req("GET", "/api/events?status=pending&claim=true&consumer=muse-a&lease_sec=60", headers=self._muse_hdr())
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(c1["events"]), 1)
        hid_ev = [e for e in c1["events"] if e["eventId"] == "dup_1"][0]
        self.assertTrue(hid_ev["hidden"])
        self.assertNotIn("abcdef123", hid_ev["summary"])
        self.assertNotIn("sk-1234567890abcd", hid_ev["summary"])
        self.assertNotIn("ghp_1234567890abcd", hid_ev["summary"])

        code, c2 = self._req("GET", "/api/events?status=pending&claim=true&consumer=muse-b&lease_sec=60", headers=self._muse_hdr())
        self.assertEqual(len(c2["events"]), 0)

        code, ak = self._req("POST", "/api/events/ack", {"eventIds": ["dup_1"]}, self._muse_hdr())
        self.assertEqual(code, 200)
        self.assertEqual(ak["acked"], 1)

        # Reveal hidden task
        code, res = self._req("POST", "/api/events", {"eventId": "rev_1", "eventType": "task.revealed", "taskId": "t_hid"}, self._muse_hdr())
        self.assertEqual(code, 200)
        _, snap3 = self._req("GET", "/api/tasks")
        self.assertEqual(snap3["total"], 2)

        # Lock-external manual edit detection & backup
        with open(self.tasks_file, encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["tasks"][0]["summary"] = "manual-edit-preserved"
        with open(self.tasks_file, "w", encoding="utf-8") as fh:
            json.dump(raw, fh, ensure_ascii=False)
        self._req("POST", "/api/events", {"eventId": "after_ext", "eventType": "task.started", "taskId": "t_hid"}, self._worker_hdr())
        backups = os.listdir(os.path.join(self.data_dir, "backups"))
        self.assertTrue(any(".ext." in b for b in backups), backups)
        self.assertTrue(any(a["outcome"] == "external_edit_detected" for a in self._read_audit()))
        _, snap4 = self._req("GET", "/api/tasks")
        t_vis = [x for x in snap4["tasks"] if x["id"] == "t_vis"][0]
        self.assertEqual(t_vis["summary"], "manual-edit-preserved")

        # Corrupted tasks.json -> GET 200 warning, POST 503 STORAGE_CORRUPTED
        with open(self.tasks_file, "w", encoding="utf-8") as fh:
            fh.write("{corrupted")
        code, bad_read = self._req("GET", "/api/tasks")
        self.assertEqual(code, 200)
        self.assertIn("warning", bad_read)
        code, bad_write = self._req("POST", "/api/events", {"eventId": "bad_w", "eventType": "task.started", "taskId": "t_vis"}, self._worker_hdr())
        self.assertEqual(code, 503)
        self.assertEqual(bad_write["code"], "STORAGE_CORRUPTED")

    def test_taskctl_cli_smoke(self):
        taskctl = os.path.join(SERVER_DIR, "taskctl.py")
        base_args = [sys.executable, taskctl, "--base-url", self.base, "--token-file", self.muse_token_file, "--data-dir", self.data_dir]

        p = subprocess.run(
            base_args + ["dispatch", "--id", "cli-1", "--title", "CLI Task", "--assignee", "LocalAgent", "--tools", "dsh,git"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)

        self._req(
            "POST",
            "/api/events",
            {"eventId": "cli_sub", "eventType": "task.submitted", "taskId": "cli-1", "artifacts": ["out.mp4"]},
            self._worker_hdr(),
        )

        p = subprocess.run(base_args + ["events", "--claim", "--consumer", "muse-cli"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        evs = json.loads(p.stdout)["events"]
        self.assertTrue(any(e["eventId"] == "cli_sub" for e in evs))

        p = subprocess.run(base_args + ["ack", "cli_sub"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)

        p = subprocess.run(
            base_args + ["muse-verify", "--id", "cli-1", "--checked", "out.mp4", "--unchecked", "audio"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(json.loads(p.stdout)["taskStatus"], "已完成待验收")

        p = subprocess.run(base_args + ["list"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(json.loads(p.stdout)["total"], 1)

    def test_expected_revision_validation_and_urlencoded_task_id(self):
        self._dispatch("foo:bar")

        # Malformed expected_revision -> 400 (not 500)
        code, res = self._req(
            "POST",
            "/api/tasks/foo%3Abar/verify",
            {"action": "verify", "expected_revision": "abc"},
            self._sso_hdr(),
        )
        self.assertEqual(code, 400, res)

        # URL-encoded colon task ID on /pause -> 200
        code, res = self._req(
            "POST",
            "/api/tasks/foo%3Abar/pause",
            {"action": "pause", "expected_revision": 1},
            self._sso_hdr(),
        )
        self.assertEqual(code, 200, res)
        self.assertEqual(res["task"]["id"], "foo:bar")
        self.assertEqual(res["task"]["pause_state"], "pause_requested")


if __name__ == "__main__":
    unittest.main()
