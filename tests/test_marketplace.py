#!/usr/bin/env python3
"""Unit and HTTP/SSE tests for Marketplace Pixel Office backend."""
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
            {"u": user, "exp": int(time.time()) + 3600, "iat": int(time.time()), "sid": "chsid01"},
            separators=(",", ":"),
        ).encode()
    ).decode().rstrip("=")
    sig = hmac.new(bytes.fromhex(secret_hex), raw.encode(), hashlib.sha256).hexdigest()
    return f"sso={raw}.{sig}"


class MarketplaceApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = self.tmp.name
        self.sso_secret = secrets.token_hex(32)
        self.sso_cfg = os.path.join(self.data_dir, "sso_config.json")
        with open(self.sso_cfg, "w") as fh:
            json.dump({"secret": self.sso_secret, "salt": secrets.token_hex(16), "hash": "00"}, fh)

        self._orig_env = {
            k: os.environ.get(k)
            for k in (
                "CONSOLE_DATA_DIR",
                "CONSOLE_TASKS_FILE",
                "CONSOLE_EVENTS_DB",
                "CONSOLE_TASK_AUDIT_LOG",
                "SSO_SECRET_FILE",
                "CONCERTO_PUBLIC_URL",
            )
        }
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

    def _req(self, method, path, body=None, headers=None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(f"{self.base}{path}", data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def test_marketplace_seed_orders_bot_events_red_alert_and_sse(self):
        # Auth guard
        code, _ = self._req("GET", "/api/marketplace")
        self.assertEqual(code, 401)

        w_hdr = {"Cookie": self.owner_cookie}
        code, snap = self._req("GET", "/api/marketplace", headers=w_hdr)
        self.assertEqual(code, 200)
        self.assertAlmostEqual(snap["summary"]["escrow_usd"], 0.0, places=2)
        self.assertEqual(snap["summary"]["submitted_count"], 0)
        self.assertIn("sales", snap["stations"])
        self.assertIn("tech_worker", snap["stations"])
        self.assertIn("tech_astra", snap["stations"])

        # Register + approve a bot to call /agent-api/marketplace/event
        reg = self.api._get_registry()
        inv = reg.create_invite(label="sales-bot", preset_kind="codex-cli")
        ag, raw_tok, _ = reg.register_agent(inv["token"], "sales-bot", kind="codex-cli")
        reg.approve_agent(ag["id"], role="销售")
        b_hdr = {"Authorization": f"Bearer {raw_tok}"}

        # Bot pushes new order -> coding
        code, resp = self._req(
            "POST",
            "/agent-api/marketplace/event",
            {
                "event": "order_upsert",
                "order_id": "23001",
                "title": "Marketplace #23001 FastAPI 交付",
                "amount_usd": 120.0,
                "stage": "coding",
                "dept": "tech",
                "assignee_role": "tech_worker",
                "summary": "Worker猫娘接单猛写中",
            },
            headers=b_hdr,
        )
        self.assertEqual(code, 200)
        self.assertAlmostEqual(resp["summary"]["escrow_usd"], 120.0, places=2)

        # SSE delivers event: marketplace when bot fires a Red Alert
        got_ch = threading.Event()

        def _sse_reader():
            req = urllib.request.Request(f"{self.base}/api/stream", headers=w_hdr)
            with urllib.request.urlopen(req, timeout=6) as r:
                for raw_line in r:
                    if raw_line.decode("utf-8", errors="replace").strip() == "event: marketplace":
                        got_ch.set()
                        break

        t = threading.Thread(target=_sse_reader, daemon=True)
        t.start()
        time.sleep(0.25)

        code, al_resp = self._req(
            "POST",
            "/agent-api/marketplace/event",
            {
                "event": "red_alert",
                "kind": "quota_exceeded",
                "station_id": "sales",
                "title": "中转站账号额度打穿",
                "message": "429 Rate Limit，请 Owner 来处理",
            },
            headers=b_hdr,
        )
        self.assertEqual(code, 201)
        self.assertTrue(got_ch.wait(timeout=3.0), "SSE did not emit event: marketplace")
        alert_id = al_resp["alert"]["id"]

        # Owner acks red alert and marks #23001 as paid
        code, ack_resp = self._req("POST", f"/api/marketplace/alerts/{alert_id}/ack", {}, headers=w_hdr)
        self.assertEqual(code, 200)
        self.assertEqual(ack_resp["summary"]["alert_count"], 0)

        code, paid_resp = self._req(
            "POST",
            "/api/marketplace/orders/23001/stage",
            {"stage": "paid", "dept": "closing"},
            headers=w_hdr,
        )
        self.assertEqual(code, 200)
        self.assertAlmostEqual(paid_resp["summary"]["paid_usd"], 120.0, places=2)


if __name__ == "__main__":
    unittest.main()
