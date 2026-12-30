#!/usr/bin/env python3
"""Run only inside the Codex container. The console receives percentages only."""
import argparse
import json
import os
import sys
import urllib.error
from pathlib import Path

from quota import FIELDS, number, read_secret, request_json


def percentages(payload):
    result = {}
    limits = payload.get("rate_limit") or {}
    for window in (limits.get("primary_window"), limits.get("secondary_window")):
        if not isinstance(window, dict):
            continue
        field = {18000: FIELDS[0], 604800: FIELDS[1]}.get(window.get("limit_window_seconds"))
        used = window.get("used_percent")
        if field and number(used, 100):
            result[field] = round(100 - used, 2)
    if not result:
        raise ValueError("未识别额度窗口")
    return result


def collect():
    with (Path.home() / ".codex/auth.json").open(encoding="utf-8") as fh:
        tokens = json.load(fh)["tokens"]
    headers = {"Authorization": "Bearer " + tokens["access_token"], "Accept": "application/json"}
    if tokens.get("account_id"):
        headers["ChatGPT-Account-Id"] = tokens["account_id"]
    return percentages(request_json("https://chatgpt.com/backend-api/wham/usage", headers))


def send(data):
    base = os.environ.get("CONCERTO_PUBLIC_URL", "").rstrip("/")
    secret = read_secret()
    if not base or not secret:
        raise ValueError("缺少上报设置")
    reply = request_json(base + "/api/quota/report",
                         {"X-Quota-Secret": secret, "Content-Type": "application/json"},
                         json.dumps(data).encode())
    if reply.get("record", {}).get("value") != data:
        raise ValueError("未收到确认")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="只查询，不上报")
    args = parser.parse_args()
    try:
        result = collect()
        if args.check:
            print(json.dumps(result))
        else:
            send(result)
    except urllib.error.HTTPError as exc:
        sys.exit(f"额度请求失败 HTTP {exc.code}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        sys.exit("额度查询或上报失败，检查本地凭证、额度窗口和上报配置 (" + type(exc).__name__ + ")")
