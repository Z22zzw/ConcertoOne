#!/usr/bin/env python3
"""Unit tests for Concerto Ensemble Registry, EventBus, and EnsembleOrchestrator."""
import os
import sys
import tempfile
import time
import unittest

_SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)

from bus import EventBus
from ensemble import EnsembleOrchestrator
from registry import ALL_SCOPES, Registry
from task_engine import TaskEngine


class RegistryAndOrchestratorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = self.tmp.name
        self.tasks_file = os.path.join(self.data_dir, "tasks.json")
        self.events_db = os.path.join(self.data_dir, "events.db")
        self.audit_log = os.path.join(self.data_dir, "audit.jsonl")
        self.reg = Registry(self.data_dir)
        self.eng = TaskEngine(
            data_dir=self.data_dir,
            tasks_file=self.tasks_file,
            events_db=self.events_db,
            audit_log=self.audit_log,
        )
        self.bus = EventBus()
        self.orch = EnsembleOrchestrator(self.reg, self.eng, self.bus, public_url="https://example.test")

    def tearDown(self):
        self.tmp.cleanup()

    def test_invite_once_expire_and_revoke(self):
        # Single-use invite
        inv = self.reg.create_invite(label="codex", preset_kind="codex-cli", ttl_hours=24)
        peek, err = self.reg.peek_invite(inv["token"])
        self.assertIsNone(err)
        self.assertEqual(peek["state"], "active")

        ag, raw_tok, rerr = self.reg.register_agent(inv["token"], "codex-cli", kind="codex-cli")
        self.assertIsNone(rerr)
        self.assertEqual(ag["status"], "pending")
        self.assertTrue(raw_tok.startswith("cct_"))

        # Second registration with same invite must fail with 410
        _, _, rerr2 = self.reg.register_agent(inv["token"], "another", kind="generic")
        self.assertIsNotNone(rerr2)
        self.assertEqual(rerr2[0], 410)
        self.assertEqual(rerr2[1], "INVITE_USED")

        # Revoke test
        inv2 = self.reg.create_invite(label="to-revoke")
        self.assertTrue(self.reg.revoke_invite(inv2["token_id"]))
        _, err_rev = self.reg.peek_invite(inv2["token"])
        self.assertEqual(err_rev, "INVITE_REVOKED")

        # Expired invite test (force expires_at in the past)
        inv3 = self.reg.create_invite(label="expired")
        with self.reg._connect() as conn:
            conn.execute("UPDATE invites SET expires_at = ? WHERE token_id = ?", (int(time.time()) - 5, inv3["token_id"]))
        _, err_exp = self.reg.peek_invite(inv3["token"])
        self.assertEqual(err_exp, "INVITE_EXPIRED")

    def test_pending_approve_rotate_disable_and_scopes(self):
        inv = self.reg.create_invite(label="bot")
        ag, tok1, err = self.reg.register_agent(inv["token"], "AlphaBot", kind="codex-cli")
        self.assertIsNone(err)

        # Pending can authenticate (for /me) but has status=pending and empty scopes
        authed = self.reg.auth_agent(tok1)
        self.assertEqual(authed["status"], "pending")
        self.assertEqual(authed["scopes"], [])

        # Approve grants default ALL_SCOPES (never verify/approve)
        approved, aerr = self.reg.approve_agent(ag["id"], role="执行", avatar="/")
        self.assertIsNone(aerr)
        self.assertEqual(approved["status"], "active")
        self.assertEqual(set(approved["scopes"]), set(ALL_SCOPES))
        self.assertNotIn("tasks:verify", approved["scopes"])

        # Rotate token invalidates old token immediately
        _, tok2, rerr = self.reg.rotate_token(ag["id"])
        self.assertIsNone(rerr)
        self.assertIsNone(self.reg.auth_agent(tok1))
        self.assertIsNotNone(self.reg.auth_agent(tok2))

        # Disable blocks authentication
        self.reg.disable_agent(ag["id"])
        self.assertIsNone(self.reg.auth_agent(tok2))

    def test_mentions_hop_limit_inbox_and_rate_limit(self):
        inv1 = self.reg.create_invite()
        a1, _, _ = self.reg.register_agent(inv1["token"], "Muse", kind="muse")
        self.reg.approve_agent(a1["id"], memory_mode="persona", persona="我是小白狐 Muse")

        inv2 = self.reg.create_invite()
        a2, _, _ = self.reg.register_agent(inv2["token"], "Codex", kind="codex-cli")
        self.reg.approve_agent(a2["id"], memory_mode="project")
        self.reg.set_setting("project_brief", "Concerto 全局架构说明")

        # Owner mentions @Codex -> Codex inbox gets prompt with project_brief
        msg, woken, err = self.orch.handle_new_message(
            "lobby", "owner", "owner", "Owner", "请 @Codex 看一下当前架构", hop=0
        )
        self.assertIsNone(err)
        self.assertEqual(len(woken), 1)
        self.assertEqual(woken[0]["name"], "Codex")

        items = self.reg.pull_inbox(a2["id"])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["hop"], 1)
        self.assertIn("Concerto 全局架构说明", items[0]["prompt"])
        self.assertEqual(self.reg.ack_inbox(a2["id"], [items[0]["id"]]), 1)
        self.assertEqual(self.reg.pull_inbox(a2["id"]), [])

        # Agent mentions do not launch another round
        _, woken_over, _ = self.orch.handle_new_message(
            "lobby", "agent", a2["id"], "Codex", "@Muse 继续转发", hop=3
        )
        self.assertEqual(woken_over, [])
        self.assertEqual(self.reg.pull_inbox(a1["id"]), [])
        msgs = self.reg.list_messages("lobby")
        self.assertEqual(msgs[-1]["author_name"], "Codex")

        # Agent chat rate limit: 30 allowed per 10min, 31st rejected
        for _ in range(30):
            ok, _ = self.orch.check_chat_rate(a2["id"])
            self.assertTrue(ok)
        ok31, retry = self.orch.check_chat_rate(a2["id"])
        self.assertFalse(ok31)
        self.assertGreaterEqual(retry, 1)


if __name__ == "__main__":
    unittest.main()
