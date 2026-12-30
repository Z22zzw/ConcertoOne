#!/usr/bin/env python3
"""Unit and API tests for HK NAT read-only /proc/net/dev traffic monitoring."""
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
from unittest import mock

_SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)


def _make_sso_cookie(secret_hex, user="owner"):
    raw = base64.urlsafe_b64encode(
        json.dumps(
            {"u": user, "exp": int(time.time()) + 3600, "iat": int(time.time()), "sid": "natsid001"},
            separators=(",", ":"),
        ).encode()
    ).decode().rstrip("=")
    sig = hmac.new(bytes.fromhex(secret_hex), raw.encode(), hashlib.sha256).hexdigest()
    return f"sso={raw}.{sig}"


def _sample_text(rx, tx, boot_id="boot-aaa-111", uptime="18626.30 18626.30"):
    return (
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed\n"
        "    lo:   94970     436    0    0    0     0          0         0    94970     436    0    0    0     0       0          0\n"
        f"  eth0:{rx} 3767229    0    0    0     0          0         0 {tx} 4076143    0    0    0     0       0          0\n"
        "---BOOT---\n"
        f"{boot_id}\n"
        "---UP---\n"
        f"{uptime}\n"
    )


class NatTrafficApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = self.tmp.name
        self.sso_secret = secrets.token_hex(32)
        self.sso_cfg = os.path.join(self.data_dir, "sso_config.json")
        with open(self.sso_cfg, "w", encoding="utf-8") as fh:
            json.dump({"secret": self.sso_secret, "salt": secrets.token_hex(16), "hash": "00"}, fh)

        self.nat_env = os.path.join(self.data_dir, "concerto-nat.env")
        with open(self.nat_env, "w", encoding="utf-8") as fh:
            fh.write(
                "NAT_SSH_HOST=192.0.2.10\n"
                "NAT_SSH_PORT=2222\n"
                "NAT_SSH_USER=root\n"
                "NAT_TRAFFIC_IFACE=eth0\n"
                "NAT_TRAFFIC_QUOTA_BYTES=233000000000\n"
                "NAT_TRAFFIC_EXPIRES_AT=2027-01-28\n"
                "NAT_TRAFFIC_LABEL=香港 NAT 测试\n"
                "NAT_TRAFFIC_PLAN=50M / 233G\n"
            )
        self.state_file = os.path.join(self.data_dir, "nat-traffic-state.json")

        self._env_keys = (
            "CONSOLE_DATA_DIR",
            "SSO_SECRET_FILE",
            "NAT_ENV_FILE",
            "NAT_TRAFFIC_STATE_FILE",
            "NAT_TRAFFIC_CACHE_TTL_SEC",
            "NAT_TRAFFIC_FORCE_MIN_INTERVAL_SEC",
            "NAT_SSH_HOST",
            "NAT_SSH_PORT",
        )
        self._orig_env = {k: os.environ.get(k) for k in self._env_keys}
        os.environ["CONSOLE_DATA_DIR"] = self.data_dir
        os.environ["SSO_SECRET_FILE"] = self.sso_cfg
        os.environ["NAT_ENV_FILE"] = self.nat_env
        os.environ["NAT_TRAFFIC_STATE_FILE"] = self.state_file
        os.environ["NAT_TRAFFIC_CACHE_TTL_SEC"] = "60"
        os.environ["NAT_TRAFFIC_FORCE_MIN_INTERVAL_SEC"] = "0"
        os.environ.pop("NAT_SSH_HOST", None)
        os.environ.pop("NAT_SSH_PORT", None)

        import api as api_mod
        self.api = importlib.reload(api_mod)

        self.srv = self.api.create_server("127.0.0.1", 0, start_sampler=False)
        self.port = self.srv.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _get(self, path, with_cookie=True):
        headers = {}
        if with_cookie:
            headers["Cookie"] = _make_sso_cookie(self.sso_secret)
        req = urllib.request.Request(self.base_url + path, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_parse_proc_net_dev_no_space(self):
        sample, err = self.api._parse_nat_probe_output(_sample_text(2636795249, 2658451229, "uuid-1"), "eth0")
        self.assertIsNone(err)
        self.assertEqual(sample["rx_bytes"], 2636795249)
        self.assertEqual(sample["tx_bytes"], 2658451229)
        self.assertEqual(sample["boot_id"], "uuid-1")
        self.assertAlmostEqual(sample["uptime_s"], 18626.3, places=1)

        bad, bad_err = self.api._parse_nat_probe_output(_sample_text(1, 2), "ens3")
        self.assertIsNone(bad)
        self.assertIn("ens3", bad_err)

    def test_reboot_safe_accumulation_and_rates(self):
        cfg = self.api._read_nat_config()
        # 1) Initial sample
        s1 = self.api._apply_nat_sample(None, {"iface": "eth0", "rx_bytes": 1000, "tx_bytes": 2000, "boot_id": "b1", "uptime_s": 100.0}, cfg, now_ts=1000.0)
        self.assertEqual(s1["acc_rx_bytes"], 0)
        self.assertEqual(s1["acc_tx_bytes"], 0)
        self.assertEqual(s1["last_raw_rx"], 1000)
        self.assertEqual(s1["last_raw_tx"], 2000)
        self.assertIsNone(s1["rx_bps"])

        # 2) Normal increment (+500 rx, +1000 tx over 10s)
        s2 = self.api._apply_nat_sample(s1, {"iface": "eth0", "rx_bytes": 1500, "tx_bytes": 3000, "boot_id": "b1", "uptime_s": 110.0}, cfg, now_ts=1010.0)
        self.assertEqual(s2["acc_rx_bytes"], 0)
        self.assertEqual(s2["rx_bps"], 50.0)
        self.assertEqual(s2["tx_bps"], 100.0)
        self.assertEqual(s2["reboot_count"], 0)

        # 3) Reboot detected by boot_id change (counters reset to 100 / 200)
        s3 = self.api._apply_nat_sample(s2, {"iface": "eth0", "rx_bytes": 100, "tx_bytes": 200, "boot_id": "b2", "uptime_s": 12.0}, cfg, now_ts=1025.0)
        self.assertEqual(s3["acc_rx_bytes"], 1500)
        self.assertEqual(s3["acc_tx_bytes"], 3000)
        self.assertEqual(s3["last_raw_rx"], 100)
        self.assertEqual(s3["last_raw_tx"], 200)
        self.assertEqual(s3["reboot_count"], 1)
        self.assertIsNone(s3["rx_bps"])
        self.assertIsNone(s3["tx_bps"])

        resp = self.api._build_nat_traffic_response(cfg, s3, online=True, now_ts=1025.0)
        self.assertEqual(resp["rx_bytes"], 1600)
        self.assertEqual(resp["tx_bytes"], 3200)
        self.assertEqual(resp["used_bytes"], 4800)
        self.assertEqual(resp["remaining_bytes"], 233_000_000_000 - 4800)

        # 4) Counter drop with same boot_id also rolls safely
        s4 = self.api._apply_nat_sample(s3, {"iface": "eth0", "rx_bytes": 50, "tx_bytes": 60, "boot_id": "b2", "uptime_s": 20.0}, cfg, now_ts=1035.0)
        self.assertEqual(s4["acc_rx_bytes"], 1600)
        self.assertEqual(s4["acc_tx_bytes"], 3200)
        self.assertEqual(s4["reboot_count"], 2)

    def test_sso_gate_and_graceful_degradation(self):
        # Unauthenticated must return 401
        code, body = self._get("/api/nat/traffic", with_cookie=False)
        self.assertEqual(code, 401)
        self.assertIn("error", body)

        # Live sample succeeds via mocked SSH
        with mock.patch.object(
            self.api,
            "_fetch_nat_proc_counters",
            return_value=({"iface": "eth0", "rx_bytes": 2_600_000_000, "tx_bytes": 2_700_000_000, "boot_id": "b1", "uptime_s": 18000.0}, None),
        ):
            code, data = self._get("/api/nat/traffic?refresh=1")
            self.assertEqual(code, 200)
            self.assertTrue(data["online"])
            self.assertTrue(data["configured"])
            self.assertFalse(data["stale"])
            self.assertEqual(data["used_bytes"], 5_300_000_000)
            self.assertEqual(data["remaining_bytes"], 227_700_000_000)
            self.assertEqual(data["expires_at"], "2027-01-28")
            self.assertAlmostEqual(data["used_pct"], round(5_300_000_000 / 233_000_000_000 * 100, 2), places=2)
            # No sensitive host info leaked
            self.assertNotIn("192.0.2.10", json.dumps(data))

        # State persisted on disk
        self.assertTrue(os.path.isfile(self.state_file))

        # SSH outage degrades gracefully and preserves last persisted bytes
        with mock.patch.object(
            self.api,
            "_fetch_nat_proc_counters",
            return_value=(None, "SSH 连接超时"),
        ):
            code, data = self._get("/api/nat/traffic?refresh=1")
            self.assertEqual(code, 200)
            self.assertFalse(data["online"])
            self.assertTrue(data["stale"])
            self.assertEqual(data["error"], "SSH 连接超时")
            self.assertEqual(data["used_bytes"], 5_300_000_000)
            self.assertEqual(data["remaining_bytes"], 227_700_000_000)

    def test_unconfigured_env_graceful(self):
        os.unlink(self.nat_env)
        code, data = self._get("/api/nat/traffic?refresh=1")
        self.assertEqual(code, 200)
        self.assertFalse(data["configured"])
        self.assertFalse(data["online"])
        self.assertEqual(data["error"], "未配置 NAT 监控主机")


if __name__ == "__main__":
    unittest.main()
