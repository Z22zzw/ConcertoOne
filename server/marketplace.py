#!/usr/bin/env python3
"""Marketplace automated department state engine for Concerto Pixel Office.

Stdlib-only, single-writer, atomic JSON persistence ($CONSOLE_DATA_DIR/marketplace.json).
Tracks Sales / Tech / Closing / Muse stations, Marketplace orders, escrow/paid totals,
and Red Alerts (quota hit, cookie expired, repeated failure) that summon Owner.
"""
import json
import math
import os
import secrets
import tempfile
import threading
import time

from task_engine import ACTIVITY_TTL

VALID_DEPTS = ("sales", "tech", "closing", "muse")
VALID_STAGES = ("bidding", "coding", "reviewing", "submitted", "paid", "alert")
VALID_STATION_STATUSES = ("unknown", "running", "done", "blocked", "idle", "bidding", "coding", "reviewing", "shipping", "watching", "standby", "alert")
VALID_ALERT_KINDS = ("quota_exceeded", "cookie_expired", "delivery_failed", "dispute", "custom")


def _now_ts():
    return int(time.time())


def _default_seed():
    roles = {
        "sales": ("sales", "Q版降智LeadAgent"), "tech_worker": ("tech", "Worker猫娘"),
        "tech_astra": ("tech", "Astra 大LeadAgent"), "intern": ("sales", "实习生苯LeadAgent"),
        "closing": ("closing", "成交打包台"), "muse": ("muse", "Muse 小白狐"),
    }
    return {"schema_version": 2, "updated_at": None, "orders": [], "alerts": [],
            "stations": {key: dict(id=key, name=name, dept=dept, status="unknown",
                                   current_order_id="", bubble="", updated_at=None)
                         for key, (dept, name) in roles.items()}}


def _snapshot_view(doc):
    # Ignore untouched v1 demo rows only when reading. Never delete source history.
    stations = _default_seed()["stations"]
    for key, row in doc.get("stations", {}).items():
        if doc.get("schema_version") == 1 and not row.get("updated_by"):
            if row.get("bubble", "").startswith(("87% 报价", "知识库已吃满", "验收落袋充", "3 单已推", "全线正常")):
                continue
        stations[key] = row
    orders = [o for o in doc.get("orders", []) if not (
        doc.get("schema_version") == 1 and not o.get("updated_by")
        and o.get("order_id") in ("22009", "20522", "20474")
        and o.get("title") == f"Marketplace #{o['order_id']} 交付包"
        and o.get("stage") == "submitted")]
    return dict(doc, orders=orders, stations=stations)


def _atomic_write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".marketplace.", suffix=".tmp", dir=os.path.dirname(path) or ".")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _clean_order_id(raw):
    s = str(raw or "").strip().lstrip("#")
    return s[:32]


def _parse_amount(raw, default=0.0):
    try:
        val = float(raw)
        if not math.isfinite(val) or val < 0 or val > 1_000_000:
            return default
        return round(val, 2)
    except (TypeError, ValueError):
        return default


class MarketplaceStore:
    """Thread-safe single-writer store for Marketplace Pixel Office."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._ensure_file()

    def _ensure_file(self):
        with self._lock:
            if not os.path.exists(self.path):
                _atomic_write_json(self.path, _default_seed())

    def _load(self):
        self._ensure_file()
        with open(self.path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        if not isinstance(doc, dict):
            raise ValueError("办公室存档格式异常")
        for key, station in _default_seed()["stations"].items():
            doc.setdefault("stations", {}).setdefault(key, station)
        doc.setdefault("orders", [])
        doc.setdefault("alerts", [])
        return doc

    def _save(self, doc):
        doc["updated_at"] = _now_ts()
        _atomic_write_json(self.path, doc)

    def _compute_summary(self, doc):
        doc = _snapshot_view(doc)
        orders = doc.get("orders") or []
        alerts = [a for a in (doc.get("alerts") or []) if a.get("active")]
        escrow_usd = round(
            sum(float(o.get("amount_usd") or 0) for o in orders if o.get("stage") in ("coding", "reviewing", "submitted", "alert")),
            2,
        )
        paid_usd = round(
            sum(float(o.get("amount_usd") or 0) for o in orders if o.get("stage") == "paid"),
            2,
        )
        if any(o.get("amount_usd") is None and o.get("stage") in ("coding", "reviewing", "submitted", "alert") for o in orders):
            escrow_usd = None
        if any(o.get("amount_usd") is None and o.get("stage") == "paid" for o in orders):
            paid_usd = None
        active_count = sum(1 for o in orders if o.get("stage") in ("bidding", "coding", "reviewing", "alert"))
        submitted_count = sum(1 for o in orders if o.get("stage") == "submitted")
        paid_count = sum(1 for o in orders if o.get("stage") == "paid")
        sales_st = (doc.get("stations") or {}).get("sales") or {}
        return {
            "escrow_usd": escrow_usd,
            "paid_usd": paid_usd,
            "active_count": active_count,
            "submitted_count": submitted_count,
            "paid_count": paid_count,
            "total_orders": len(orders),
            "alert_count": len(alerts),
            "active_bids": sales_st.get("active_bids"),
        }

    def get_snapshot(self):
        with self._lock:
            doc = _snapshot_view(self._load())
            active_alerts = [a for a in doc.get("alerts", []) if a.get("active")]
            return {
                "activity_ttl": ACTIVITY_TTL,
                "stations": doc.get("stations", {}),
                "orders": doc.get("orders", []),
                "alerts": active_alerts,
                "summary": self._compute_summary(doc),
                "updated_at": doc.get("updated_at", _now_ts()),
            }

    def upsert_order(self, payload, actor="owner"):
        if not isinstance(payload, dict):
            return 400, {"error": "JSON object required"}
        oid = _clean_order_id(payload.get("order_id") or payload.get("id"))
        if not oid:
            return 400, {"error": "order_id 不能为空"}
        now = _now_ts()
        with self._lock:
            doc = self._load()
            orders = doc.setdefault("orders", [])
            existing = next((o for o in orders if str(o.get("order_id")) == oid), None)
            stage = str(payload.get("stage") or (existing.get("stage") if existing else "coding")).strip()
            if stage not in VALID_STAGES:
                return 400, {"error": f"无效 stage: {stage}"}
            dept = str(payload.get("dept") or (existing.get("dept") if existing else self._dept_for_stage(stage))).strip()
            if dept not in VALID_DEPTS:
                dept = self._dept_for_stage(stage)

            if existing is None:
                entry = {
                    "order_id": oid,
                    "title": str(payload.get("title") or f"Marketplace #{oid}").strip()[:120],
                    "amount_usd": _parse_amount(payload.get("amount_usd"), None),
                    "dept": dept,
                    "stage": stage,
                    "assignee_role": str(payload.get("assignee_role") or "tech_worker").strip()[:40],
                    "repo_url": str(payload.get("repo_url") or "").strip()[:240],
                    "summary": str(payload.get("summary") or "").strip()[:500],
                    "diff_preview": str(payload.get("diff_preview") or "").strip()[:2000],
                    "alert_msg": str(payload.get("alert_msg") or "").strip()[:300],
                    "created_at": now,
                    "updated_at": now,
                    "updated_by": str(actor)[:40],
                }
                orders.insert(0, entry)
            else:
                if "title" in payload and payload["title"]:
                    existing["title"] = str(payload["title"]).strip()[:120]
                if "amount_usd" in payload and payload["amount_usd"] is not None:
                    existing["amount_usd"] = _parse_amount(payload["amount_usd"], existing.get("amount_usd", 0.0))
                existing["stage"] = stage
                existing["dept"] = dept
                if "assignee_role" in payload:
                    existing["assignee_role"] = str(payload["assignee_role"] or "").strip()[:40]
                if "repo_url" in payload:
                    existing["repo_url"] = str(payload["repo_url"] or "").strip()[:240]
                if "summary" in payload:
                    existing["summary"] = str(payload["summary"] or "").strip()[:500]
                if "diff_preview" in payload:
                    existing["diff_preview"] = str(payload["diff_preview"] or "").strip()[:2000]
                if "alert_msg" in payload:
                    existing["alert_msg"] = str(payload["alert_msg"] or "").strip()[:300]
                existing["updated_at"] = now
                existing["updated_by"] = str(actor)[:40]
                entry = existing

            # Sync station bubble automatically when an order moves into coding/reviewing/submitted/paid
            self._sync_station_for_order(doc, entry)
            self._save(doc)
            return 200, {"ok": True, "order": entry, "summary": self._compute_summary(doc)}

    def _dept_for_stage(self, stage):
        if stage == "bidding":
            return "sales"
        if stage in ("coding", "reviewing"):
            return "tech"
        if stage in ("submitted", "paid"):
            return "closing"
        return "muse"

    def _sync_station_for_order(self, doc, order):
        stations = doc.get("stations") or {}
        oid = order.get("order_id")
        amt = order.get("amount_usd")
        amt_s = f" ${amt:.2f}" if amt else ""
        stage = order.get("stage")
        role = order.get("assignee_role") or "tech_worker"
        now = _now_ts()

        if stage in ("submitted", "paid") and role in stations and stations[role].get("current_order_id") == oid:
            stations[role].update(status="done", bubble=f"#{oid} 已交付", updated_at=now)
        if stage == "coding" and role in stations:
            st = stations[role]
            st["status"] = "coding"
            st["current_order_id"] = oid
            st["bubble"] = f"猛猛写 #{oid}{amt_s} 中！"
            st["updated_at"] = now
        elif stage == "reviewing" and role in stations:
            st = stations[role]
            st["status"] = "reviewing"
            st["current_order_id"] = oid
            st["bubble"] = f"完整知识库验收 #{oid}{amt_s}…"
            st["updated_at"] = now
        elif stage == "submitted" and "closing" in stations:
            st = stations["closing"]
            st["status"] = "shipping"
            st["current_order_id"] = oid
            st["bubble"] = f"#{oid}{amt_s} 已推送提交，等甲方打款！"
            st["updated_at"] = now
        elif stage == "paid" and "closing" in stations:
            st = stations["closing"]
            st["status"] = "shipping"
            st["current_order_id"] = oid
            st["bubble"] = f"#{oid}{amt_s} 已打款落袋！"
            st["updated_at"] = now

    def update_station(self, station_id, payload, actor="owner"):
        if not isinstance(payload, dict):
            return 400, {"error": "JSON object required"}
        with self._lock:
            doc = self._load()
            stations = doc.get("stations") or {}
            st = stations.get(station_id)
            if not st:
                return 404, {"error": f"未知工位: {station_id}"}
            if "status" in payload:
                status = str(payload["status"]).strip()
                if status not in VALID_STATION_STATUSES:
                    return 400, {"error": f"无效工位状态: {status}"}
                st["status"] = status
            if "bubble" in payload:
                st["bubble"] = str(payload["bubble"] or "").strip()[:140]
            if "reserved" in payload:
                st["reserved"] = bool(payload["reserved"])

            if "active_bids" in payload and payload["active_bids"] is not None:
                try:
                    st["active_bids"] = max(0, int(payload["active_bids"]))
                except (TypeError, ValueError):
                    pass
            if "current_order_id" in payload:
                st["current_order_id"] = _clean_order_id(payload["current_order_id"])
            st["updated_at"] = _now_ts()
            st["updated_by"] = str(actor)[:40]
            self._save(doc)
            return 200, {"ok": True, "station": st, "summary": self._compute_summary(doc)}

    def raise_alert(self, payload, actor="bot"):
        if not isinstance(payload, dict):
            return 400, {"error": "JSON object required"}
        kind = str(payload.get("kind") or "quota_exceeded").strip()
        if kind not in VALID_ALERT_KINDS:
            kind = "custom"
        title = str(payload.get("title") or "红色告警：需要 Owner 查看").strip()[:120]
        message = str(payload.get("message") or "").strip()[:400]
        station_id = str(payload.get("station_id") or "sales").strip()[:40]
        order_id = _clean_order_id(payload.get("order_id") or "")
        now = _now_ts()

        with self._lock:
            doc = self._load()
            alert = {
                "id": f"al-{secrets.token_hex(4)}",
                "kind": kind,
                "title": title,
                "message": message,
                "station_id": station_id,
                "order_id": order_id,
                "actor": str(actor)[:40],
                "active": True,
                "created_at": now,
            }
            doc.setdefault("alerts", []).insert(0, alert)
            doc["alerts"] = doc["alerts"][:50]
            stations = doc.get("stations") or {}
            if station_id in stations:
                stations[station_id]["status"] = "alert"
                stations[station_id]["bubble"] = f"红警：{title[:40]}"
                stations[station_id]["updated_at"] = now
            if "muse" in stations:
                stations["muse"]["status"] = "alert"
                stations["muse"]["bubble"] = f"待处理 · {title[:36]}"
                stations["muse"]["updated_at"] = now
            self._save(doc)
            return 201, {"ok": True, "alert": alert, "summary": self._compute_summary(doc)}

    def ack_alert(self, alert_id, actor="owner"):
        with self._lock:
            doc = self._load()
            alerts = doc.get("alerts") or []
            found = None
            for a in alerts:
                if a.get("id") == alert_id:
                    a["active"] = False
                    a["acked_at"] = _now_ts()
                    a["acked_by"] = str(actor)[:40]
                    found = a
                    break
            if not found:
                return 404, {"error": "告警不存在"}
            still_active = [a for a in alerts if a.get("active")]
            stations = doc.get("stations") or {}
            st_id = found.get("station_id")
            for sid in (st_id, "muse"):
                if sid in stations and stations[sid].get("status") == "alert":
                    remaining = next((a for a in still_active if sid == "muse" or a.get("station_id") == sid), None)
                    if remaining:
                        stations[sid]["bubble"] = remaining["title"]
                    else:
                        stations[sid].update(status="unknown", bubble="", updated_at=None)
            self._save(doc)
            return 200, {"ok": True, "alert": found, "summary": self._compute_summary(doc)}

    def handle_bot_event(self, payload, actor="bot"):
        if not isinstance(payload, dict):
            return 400, {"error": "JSON object required"}
        ev = str(payload.get("event") or "").strip()
        if ev in ("order_upsert", "stage_change"):
            return self.upsert_order(payload, actor=actor)
        if ev == "station_status":
            st_id = str(payload.get("station_id") or "").strip()
            if not st_id:
                return 400, {"error": "station_id 不能为空"}
            return self.update_station(st_id, payload, actor=actor)
        if ev == "red_alert":
            return self.raise_alert(payload, actor=actor)
        if ev == "alert_ack":
            aid = str(payload.get("alert_id") or "").strip()
            if not aid:
                return 400, {"error": "alert_id 不能为空"}
            return self.ack_alert(aid, actor=actor)
        return 400, {"error": f"不支持的 event: {ev}"}
