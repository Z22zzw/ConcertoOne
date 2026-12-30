"""VPS quota snapshots. Persist and expose only validated numeric fields."""
import fcntl
import json
import math
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlsplit

DATA_DIR = os.environ.get("CONSOLE_DATA_DIR", "/var/lib/concerto-console")
HISTORY_FILE = os.path.join(DATA_DIR, "quota-history.jsonl")
SECRET_FILE = os.environ.get("QUOTA_REPORT_SECRET_FILE", "/etc/concerto-console/quota-report.secret")
POLL_SECONDS = max(1, int(os.environ.get("QUOTA_POLL_SECONDS", "600")))
FIELDS = ("remaining_percent_5h", "remaining_percent_week")
ACCOUNTS = {"official_gpt": "官方 GPT", "cattoken": "cattoken 中转"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url, headers, body=None):
    if urlsplit(url).scheme != "https":
        raise ValueError("仅支持 HTTPS")
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.build_opener(NoRedirect).open(req, timeout=15) as response:
        return json.loads(response.read(1024 * 1024))


def read_secret():
    try:
        with open(SECRET_FILE, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def number(value, maximum=None):
    return (type(value) in (float, int) and 0 <= value <= 1e100
            and math.isfinite(value) and (maximum is None or value <= maximum))


def _snapshot(account, value=None, error=None, epoch=None):
    epoch = epoch if epoch is not None else int(time.time())
    official = account == "official_gpt"
    return dict(account=account, epoch=epoch, timestamp=datetime.fromtimestamp(epoch, timezone.utc).isoformat(),
                status="ok" if value is not None else "unknown", value=value, error=error,
                unit="%" if official else "USD", source="container" if official else "/v1/usage")


def _records():
    # Older pollers wrote entire billing responses and synthetic "waiting" rows.
    now = time.time()
    try:
        with open(HISTORY_FILE, encoding="utf-8") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                    account, epoch, value = obj["account"], obj["epoch"], obj.get("value")
                    if account not in ACCOUNTS or type(epoch) is not int or not 0 <= now - epoch <= 30 * 86400:
                        continue
                    if obj.get("status") != "ok":
                        if account == "official_gpt":
                            continue
                        error = obj.get("error")
                        if error not in ("未配置中转凭证", "余额字段未知", "查询失败", "鉴权失败", "接口不可用"):
                            error = "查询失败"
                        yield _snapshot(account, error=error, epoch=epoch)
                    elif account == "official_gpt" and isinstance(value, dict):
                        clean = {k: value[k] for k in FIELDS if number(value.get(k), 100)}
                        yield _snapshot(account, clean or None, epoch=epoch)
                    elif account == "cattoken":
                        yield _snapshot(account, value if number(value) else None, epoch=epoch)
                    else:
                        yield _snapshot(account, epoch=epoch)
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
    except FileNotFoundError:
        pass


def _append(record):
    os.makedirs(DATA_DIR, exist_ok=True)
    # The timer and API run in separate processes and share the same history.
    with open(HISTORY_FILE + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(HISTORY_FILE + ".tmp", "w", encoding="utf-8") as out:
            for row in list(_records())[-9999:] + [record]:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
        os.replace(HISTORY_FILE + ".tmp", HISTORY_FILE)
    return record


def report_official(data):
    if not data or set(data) - set(FIELDS) or not all(number(v, 100) for v in data.values()):
        raise ValueError("只接受 0 到 100 的五小时或周剩余百分比")
    return _append(_snapshot("official_gpt", data))


def remaining_usd(payload):
    if not isinstance(payload, dict) or payload.get("error") or payload.get("success") is False:
        return None
    for obj in (payload, payload.get("data")):
        if not isinstance(obj, dict) or str(obj.get("currency", payload.get("currency", "USD"))).upper() not in ("USD", "$"):
            continue
        raw = obj.get("remaining")
        if isinstance(raw, str):
            try:
                raw = float(raw.strip().removeprefix("$"))
            except ValueError:
                continue
        if number(raw):
            return round(raw, 4)
    return None


def cattoken_snapshot():
    key = os.environ.get("CATTOKEN_API_KEY", "").strip()
    if not key:
        return _snapshot("cattoken", error="未配置中转凭证")
    base = os.environ.get("CATTOKEN_BASE_URL", "https://www.cattoken.vip").rstrip("/").removesuffix("/v1")
    try:
        payload = request_json(base + "/v1/usage", {"Authorization": "Bearer " + key, "Accept": "application/json"})
        value = remaining_usd(payload)
        return _snapshot("cattoken", value, None if value is not None else "余额字段未知")
    except urllib.error.HTTPError as exc:
        error = "鉴权失败" if exc.code in (401, 403) else "接口不可用"
    except (OSError, ValueError):
        error = "查询失败"
    return _snapshot("cattoken", error=error)


def poll_once():
    return _append(cattoken_snapshot())


def get_quota(limit=60):
    try:
        limit = max(1, min(int(limit), 300))
    except (ValueError, TypeError):
        limit = 60
    records = list(_records())
    accounts = []
    for account, name in ACCOUNTS.items():
        item = next((r for r in reversed(records) if r["account"] == account), None)
        if item and time.time() - item["epoch"] > POLL_SECONDS * 2:
            item = dict(item, status="unknown", value=None, error="采样已过期")
        accounts.append({"account": account, "name": name, "current": item,
                         "status": item["status"] if item else "unknown"})
    return {"accounts": accounts, "history": records[-limit:], "poll_seconds": POLL_SECONDS}
