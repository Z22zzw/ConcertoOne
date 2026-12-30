#!/usr/bin/env python3
"""Single-writer deterministic task engine for Concerto (stdlib only, 0 LLM).

Owns:
  - Three-tier write-lock auth (Owner SSO cookie / X-Muse-Token / X-Worker-Token)
  - SQLite WAL events.db (30-day idempotency dedupe, claim/lease consumer queue,
    command outbox for PC bridge heartbeat delivery)
  - Atomic single-writer updates to tasks.json (RLock + fcntl.flock + sha256
    external-edit backup + rolling backups + tmp/fsync/os.replace)
  - Option A lifecycle: worker task.submitted/task.completed stays in 运行中 with
    submission.state="submitted" and muse_review.state="pending"; only Muse
    task.muse_verified advances to 已完成待验收; only Owner SSO verify advances
    to 已完成已验.
  - sacp semantics: accepted != delivered, same-attempt negative terminal
    precedence, fail-closed evidence guard, and append-only audit logging.
"""
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

# Enhanced secret redaction (inspired by Alma hideSecrets)
_URL_CREDS_RE = re.compile(r"://[^/:\s@]+:[^/@\s]+@")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[^\s,;\"']+")
_PREFIXED_KEY_RE = re.compile(
    r"\b(?:cct_|[spr]k[-_]|gh[opsu]_|github_pat_|glpat-|xox[abprs]-|AKIA|AIza)[-_A-Za-z0-9]{10,}"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|token|api[_-]?key|secret)([\"']?\s*[=:]\s*[\"']?)([^\"'\s,;]+)"
)

_TASK_STATUS_ALIASES = {
    "pending": "待派",
    "todo": "待派",
    "queued": "待派",
    "待派": "待派",
    "assigned": "已派单",
    "dispatched": "已派单",
    "已派单": "已派单",
    "accepted": "已接单",
    "ack": "已接单",
    "已接单": "已接单",
    "running": "运行中",
    "in_progress": "运行中",
    "working": "运行中",
    "active": "运行中",
    "推进中": "运行中",
    "运行中": "运行中",
    # Legacy read compatibility: old tasks.json entries remain readable
    "done": "已完成待验收",
    "completed": "已完成待验收",
    "submitted": "已完成待验收",
    "review": "已完成待验收",
    "pending_review": "已完成待验收",
    "已完成": "已完成待验收",
    "已完成待验收": "已完成待验收",
    "待验收": "已完成待验收",
    "verified": "已完成已验",
    "accepted_by_owner": "已完成已验",
    "已完成已验": "已完成已验",
    "blocked": "卡点",
    "stuck": "卡点",
    "error": "卡点",
    "failed": "卡点",
    "卡住": "卡点",
    "卡点": "卡点",
}

EVENT_TYPE_ALIASES = {
    "task.dispatched": "task.dispatched",
    "dispatched": "task.dispatched",
    "task.accepted": "task.accepted",
    "accepted": "task.accepted",
    "task.started": "task.started",
    "started": "task.started",
    "task.idle": "task.idle",
    "task.progress": "task.progress",
    "progress": "task.progress",
    "task.submitted": "task.submitted",
    "submitted": "task.submitted",
    "task.completed": "task.submitted",
    "completed": "task.submitted",
    "task.waiting_approval": "task.waiting_approval",
    "waiting_approval": "task.waiting_approval",
    "task.blocked": "task.blocked",
    "blocked": "task.blocked",
    "task.error": "task.error",
    "error": "task.error",
    "task.stalled": "task.stalled",
    "stalled": "task.stalled",
    "task.paused": "task.paused",
    "paused": "task.paused",
    "task.unblocked": "task.unblocked",
    "unblocked": "task.unblocked",
    "task.muse_verified": "task.muse_verified",
    "muse_verified": "task.muse_verified",
    "task.rejected": "task.rejected",
    "rejected": "task.rejected",
    "task.hidden": "task.hidden",
    "hidden": "task.hidden",
    "task.revealed": "task.revealed",
    "revealed": "task.revealed",
    "task.reopened": "task.reopened",
    "reopened": "task.reopened",
    "task.corrected": "task.corrected",
    "corrected": "task.corrected",
    "task.verified": "task.verified",
    "verified": "task.verified",
}

WORKER_ALLOWED_EVENTS = {
    "task.accepted",
    "task.started",
    "task.idle",
    "task.progress",
    "task.submitted",
    "task.waiting_approval",
    "task.blocked",
    "task.error",
    "task.stalled",
    "task.paused",
}

MUSE_ONLY_EVENTS = {
    "task.dispatched",
    "task.muse_verified",
    "task.rejected",
    "task.unblocked",
    "task.hidden",
    "task.revealed",
    "task.reopened",
    "task.corrected",
}

NEGATIVE_BLOCKER_TYPES = {"error", "blocked", "stalled"}
VALID_RUNTIME_STATES = {"working", "blocked", "done", "idle", "unknown"}
VALID_PAUSE_STATES = {"none", "pause_requested", "paused"}
VALID_APPROVAL_STYLES = {"primary", "secondary", "danger"}

ACTIVITY_TTL = max(1, int(os.environ.get("CONCERTO_ACTIVITY_TTL", "1800")))
RETENTION_SECONDS = 30 * 86400
MAX_BACKUPS = 50
MAX_AUDIT_EVENTS_SCAN = 200


def redact_text(value):
    if value is None:
        return None
    s = str(value)
    s = _URL_CREDS_RE.sub("://[redacted]@", s)
    s = _BEARER_RE.sub("Bearer [redacted]", s)
    s = _PREFIXED_KEY_RE.sub("[redacted]", s)
    s = _KV_SECRET_RE.sub(r"\1\2[redacted]", s)
    return s


def _bounded_string(value, limit, redact=False):
    if value is None:
        return None
    s = str(value)[:limit]
    return redact_text(s) if redact else s


def safe_evidence_url(raw_url):
    u = str(raw_url or "").strip()
    if not u:
        return ""
    if u.startswith(("https://", "http://", "/", "#")):
        return u
    return ""


def normalize_tools(raw_tools):
    if raw_tools is None:
        return []
    if isinstance(raw_tools, str):
        parts = re.split(r"[,，、;；]+", raw_tools)
        return [p.strip() for p in parts if p and p.strip()]
    if isinstance(raw_tools, list):
        out = []
        for t in raw_tools:
            s = str(t or "").strip()
            if s:
                out.append(s)
        return out
    s = str(raw_tools).strip()
    return [s] if s else []


def _normalize_str_list(raw, limit=20, item_limit=200, redact=False):
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [p.strip() for p in re.split(r"[,，、;；\n]+", raw) if p.strip()]
    elif isinstance(raw, list):
        parts = [str(x).strip() for x in raw if isinstance(x, (str, int, float)) and str(x).strip()]
    else:
        return []
    out = []
    for item in parts[:limit]:
        s = item[:item_limit]
        out.append(redact_text(s) if redact else s)
    return out


def is_hidden_task(item):
    """Surprise tasks stay out of the list/counts until revealed (hidden removed)."""
    if not isinstance(item, dict):
        return False
    for key in ("hidden", "surprise", "secret"):
        v = item.get(key)
        if v is True or v == 1:
            return True
        if isinstance(v, str) and v.strip().lower() in ("true", "1", "yes", "hidden", "surprise"):
            return True
    return False


def _cst_now_str(ts=None):
    if ts is None:
        ts = time.time()
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts + 8 * 3600))


def _parse_ts(val):
    if val is None or val == "" or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if not 0 < val < 1e15:
            return None
        n = float(val)
        return int(n / 1000) if n > 1e12 else int(n)
    s = str(val).strip()
    if re.fullmatch(r"\d{10,13}", s):
        n = int(s)
        return n // 1000 if len(s) >= 13 else n
    try:
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
        return int(dt.timestamp())
    except Exception:
        return None


def _parse_expected_revision(val):
    if val is None:
        return None, None
    if isinstance(val, bool):
        return None, "expected_revision must be a non-negative integer"
    try:
        n = int(val)
    except (TypeError, ValueError):
        return None, "expected_revision must be a non-negative integer"
    if isinstance(val, float) and n != val:
        return None, "expected_revision must be a non-negative integer"
    if n < 0:
        return None, "expected_revision must be a non-negative integer"
    return n, None


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _canonical_hash(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(raw)


def _read_token_file(path):
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _default_approval_options():
    return [
        {"id": "approve", "label": "批准执行", "style": "primary"},
        {"id": "reject", "label": "拒绝并打回", "style": "danger"},
    ]


def _normalize_approval(raw_approval, event_id, fallback_summary=""):
    src = raw_approval if isinstance(raw_approval, dict) else {}
    prompt_id = _bounded_string(src.get("prompt_id") or src.get("promptId"), 128) or f"apr_{event_id}"
    title = _bounded_string(src.get("title"), 120, redact=True) or "需要确认"
    question = _bounded_string(src.get("question"), 400, redact=True) or _bounded_string(fallback_summary, 400, redact=True) or "请确认下一步操作"
    detail = _bounded_string(src.get("detail"), 1000, redact=True) or ""
    command = _bounded_string(src.get("command") or src.get("code"), 1000, redact=True) or ""
    raw_opts = src.get("options")
    options = []
    if isinstance(raw_opts, list):
        seen_ids = set()
        for opt in raw_opts[:8]:
            if not isinstance(opt, dict):
                continue
            oid = _bounded_string(opt.get("id") or opt.get("num"), 64)
            label = _bounded_string(opt.get("label"), 120, redact=True)
            if not oid or not label or oid in seen_ids:
                continue
            seen_ids.add(oid)
            style = str(opt.get("style") or "secondary").strip().lower()
            if style not in VALID_APPROVAL_STYLES:
                style = "danger" if oid in ("reject", "deny", "cancel") else ("primary" if oid in ("approve", "allow", "yes") else "secondary")
            options.append({"id": oid, "label": label, "style": style})
    if not options:
        options = _default_approval_options()
    expires_at = _parse_ts(src.get("expires_at") or src.get("expiresAt"))
    return {
        "prompt_id": prompt_id,
        "title": title,
        "question": question,
        "detail": detail,
        "command": command,
        "options": options,
        "expires_at": expires_at,
        "resolved": None,
    }


def _normalize_task(item, idx):
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or item.get("name") or "").strip()
    summary = str(
        item.get("summary")
        or item.get("progress")
        or item.get("note")
        or item.get("description")
        or item.get("task")
        or ""
    ).strip()
    if not title and not summary:
        return None
    if not title:
        title = f"未命名任务 #{idx + 1}"

    raw_status = str(item.get("status") or "未知").strip()
    status = _TASK_STATUS_ALIASES.get(raw_status.lower(), _TASK_STATUS_ALIASES.get(raw_status, raw_status))

    assignee = str(
        item.get("assignee")
        or item.get("executor")
        or item.get("owner")
        or item.get("agent")
        or "未分配"
    ).strip() or "未分配"

    ev = item.get("evidence")
    ev_url = ""
    ev_label = ""
    if isinstance(ev, dict):
        ev_url = safe_evidence_url(ev.get("url") or ev.get("href"))
        ev_label = str(ev.get("label") or ev.get("title") or "").strip()
    elif isinstance(ev, str):
        ev_url = safe_evidence_url(ev)
        ev_label = str(item.get("evidence_label") or "").strip()

    if not ev_url:
        ev_url = safe_evidence_url(item.get("evidence_url") or item.get("url") or item.get("link"))
    if not ev_label:
        ev_label = str(item.get("evidence_label") or item.get("link_label") or "").strip()
    if ev_url and not ev_label:
        ev_label = "查看产物"

    updated_at = item.get("updated_at")
    if updated_at is None:
        updated_at = ""
    elif not isinstance(updated_at, (int, float)):
        updated_at = str(updated_at).strip()

    raw_attempt = item.get("attempt")
    attempt = raw_attempt if isinstance(raw_attempt, int) and not isinstance(raw_attempt, bool) and raw_attempt >= 1 else 1
    raw_rev = item.get("revision")
    revision = raw_rev if isinstance(raw_rev, int) and not isinstance(raw_rev, bool) and raw_rev >= 1 else 1

    runtime_state = str(item.get("runtime_state") or "unknown").strip().lower()
    if runtime_state == "running":
        runtime_state = "working"
    if runtime_state not in VALID_RUNTIME_STATES:
        runtime_state = "unknown"

    pause_state = str(item.get("pause_state") or "none").strip().lower()
    if pause_state not in VALID_PAUSE_STATES:
        pause_state = "none"

    legacy_artifacts = _normalize_str_list(item.get("artifacts"), limit=20, item_limit=500, redact=False)

    sub_raw = item.get("submission") if isinstance(item.get("submission"), dict) else {}
    sub_state = str(sub_raw.get("state") or "none").strip().lower()
    if sub_state not in ("none", "submitted", "rejected"):
        sub_state = "none"
    submission = {
        "state": sub_state,
        "at": sub_raw.get("at"),
        "by": sub_raw.get("by"),
        "summary": str(sub_raw.get("summary") or "").strip(),
        "artifacts": _normalize_str_list(sub_raw.get("artifacts"), limit=20, item_limit=500) or legacy_artifacts,
        "evidence_url": safe_evidence_url(sub_raw.get("evidence_url") or ev_url),
        "no_artifact_reason": str(sub_raw.get("no_artifact_reason") or "").strip(),
        "attempt": int(sub_raw.get("attempt") or attempt) if isinstance(sub_raw.get("attempt"), int) else attempt,
    }

    mr_raw = item.get("muse_review") if isinstance(item.get("muse_review"), dict) else {}
    mr_state = str(mr_raw.get("state") or "none").strip().lower()
    if mr_state not in ("none", "pending", "passed", "rejected"):
        mr_state = "none"
    muse_review = {
        "state": mr_state,
        "at": mr_raw.get("at"),
        "by": mr_raw.get("by"),
        "checked": _normalize_str_list(mr_raw.get("checked"), limit=20, item_limit=200),
        "unchecked": _normalize_str_list(mr_raw.get("unchecked"), limit=20, item_limit=200),
        "note": str(mr_raw.get("note") or "").strip(),
        "attempt": int(mr_raw.get("attempt") or attempt) if isinstance(mr_raw.get("attempt"), int) else attempt,
    }

    ver_raw = item.get("verification") if isinstance(item.get("verification"), dict) else {}
    ver_state = str(ver_raw.get("state") or "").strip().lower()
    if ver_state not in ("unverified", "passed", "reopened"):
        ver_state = "unverified"
    ver_history = ver_raw.get("history") if isinstance(ver_raw.get("history"), list) else []
    verification = {
        "state": ver_state,
        "at": ver_raw.get("at"),
        "by": ver_raw.get("by"),
        "note": str(ver_raw.get("note") or "").strip(),
        "attempt": int(ver_raw.get("attempt") or attempt) if isinstance(ver_raw.get("attempt"), int) else attempt,
        "history": ver_history[-20:],
    }

    blocker = item.get("blocker") if isinstance(item.get("blocker"), dict) else None
    if blocker is not None:
        blocker = dict(blocker)
    elif status == "卡点" and (item.get("blocker_type") or item.get("pending_approval")):
        blocker = {
            "type": str(item.get("blocker_type") or ("waiting_approval" if item.get("pending_approval") else "blocked")),
            "since": None,
            "message": summary,
            "attempt": attempt,
            "approval": None,
        }

    rejections = item.get("rejections") if isinstance(item.get("rejections"), list) else []

    # Project legacy rows without changing tasks.json. A trigger or a dispatch is
    # not proof of an active process, and a delivery is not a Owner signature.
    reason = ""
    runtime_at = _parse_ts(item.get("runtime_updated_at"))
    if (status == "已完成已验" and verification["state"] == "passed"
            and str(verification["by"]).lower() == "owner" and verification["attempt"] == attempt):
        runtime_state = "done"
    elif status == "卡点" or blocker or pause_state == "paused":
        status, runtime_state = "卡点", "blocked"
    elif (status in ("已完成已验", "已完成待验收")
          or (submission["state"] == "submitted" and submission["attempt"] == attempt)
          or (status == "运行中" and runtime_state == "done" and sub_state != "rejected")):
        if status == "已完成已验":
            reason = "未找到 Owner 验收记录"
        status, runtime_state = "已完成待验收", "done"
        verification["state"] = "unverified"
    elif status == "运行中":
        if runtime_state == "blocked":
            status = "卡点"
        elif runtime_state != "working" or not runtime_at:
            status, runtime_state, reason = "未知", "unknown", "没有执行回报"
        elif not 0 <= time.time() - runtime_at <= ACTIVITY_TTL:
            status, runtime_state, reason = "未知", "unknown", "执行回报已过期或时间异常"
    elif status not in ("待派", "已派单", "已接单"):
        status, runtime_state, reason = "未知", "unknown", "状态未识别"

    out = {
        "status_reason": reason,
        "id": str(item.get("id") or f"task-{idx + 1}").strip() or f"task-{idx + 1}",
        "title": title,
        "assignee": assignee,
        "channel": str(item.get("channel") or "").strip(),
        "model_tier": str(item.get("model_tier") or "").strip(),
        "dispatch_reason": str(item.get("dispatch_reason") or "").strip(),
        "acceptance_criteria": _normalize_str_list(item.get("acceptance_criteria"), limit=20, item_limit=300),
        "status": status,
        "summary": summary,
        "evidence_url": ev_url or submission["evidence_url"],
        "evidence_label": ev_label if ev_url else "",
        "tools": normalize_tools(item.get("tools")),
        "artifacts": legacy_artifacts,
        "updated_at": updated_at,
        "revision": revision,
        "attempt": attempt,
        "runtime_state": runtime_state,
        "runtime_updated_at": runtime_at,
        "pause_state": pause_state,
        "pause_requested_at": item.get("pause_requested_at"),
        "paused_at": item.get("paused_at"),
        "submission": submission,
        "muse_review": muse_review,
        "verification": verification,
        "blocker": blocker,
        "rejections": rejections[-20:],
        "sla_sec": item.get("sla_sec") if isinstance(item.get("sla_sec"), int) else None,
        "retry_count": int(item.get("retry_count") or 0) if isinstance(item.get("retry_count"), int) else 0,
        "max_retries": item.get("max_retries") if isinstance(item.get("max_retries"), int) else None,
    }
    for opt_key in ("sessionId", "last_event_id", "completed_at", "event_summary", "pending_approval", "blocker_type", "no_artifact_required"):
        if opt_key in item:
            out[opt_key] = item[opt_key]
    return out


class TaskEngine:
    def __init__(
        self,
        data_dir=None,
        tasks_file=None,
        events_db=None,
        audit_log=None,
        worker_token_file=None,
        muse_token_file=None,
        backups_dir=None,
        lock_file=None,
    ):
        self.data_dir = data_dir or os.environ.get("CONSOLE_DATA_DIR", "/var/lib/concerto-console")
        self.tasks_file = tasks_file or os.environ.get("CONSOLE_TASKS_FILE", os.path.join(self.data_dir, "tasks.json"))
        self.events_db = events_db or os.environ.get("CONSOLE_EVENTS_DB", os.path.join(self.data_dir, "events.db"))
        self.audit_log = audit_log or os.environ.get("CONSOLE_TASK_AUDIT_LOG", os.path.join(self.data_dir, "task-events.jsonl"))
        self.worker_token_file = (
            worker_token_file
            or os.environ.get("CONSOLE_WORKER_TOKEN_FILE")
            or os.environ.get("CONSOLE_LOCALAGENT_TOKEN_FILE")
            or "/etc/concerto-console/localagent-heartbeat.token"
        )
        self.muse_token_file = (
            muse_token_file
            or os.environ.get("CONSOLE_MUSE_TOKEN_FILE")
            or "/etc/concerto-console/muse.token"
        )
        self.backups_dir = backups_dir or os.path.join(self.data_dir, "backups")
        self.lock_file = lock_file or os.path.join(self.data_dir, ".tasks.lock")
        self._rlock = threading.RLock()
        self._db_ready = False

    # ---------------- Locking & SQLite ----------------

    @contextlib.contextmanager
    def _tasks_lock(self):
        os.makedirs(self.data_dir, exist_ok=True)
        with self._rlock:
            with open(self.lock_file, "a+", encoding="utf-8") as lock_fh:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    def _connect_db(self):
        os.makedirs(os.path.dirname(self.events_db) or ".", exist_ok=True)
        conn = sqlite3.connect(self.events_db, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        if not self._db_ready:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                CREATE TABLE IF NOT EXISTS processed_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT,
                    task_id TEXT,
                    payload_hash TEXT,
                    source TEXT,
                    actor TEXT,
                    received_at INTEGER,
                    outcome TEXT,
                    response_json TEXT
                );
                CREATE TABLE IF NOT EXISTS consumer_queue (
                    event_id TEXT PRIMARY KEY,
                    consumer TEXT NOT NULL DEFAULT 'muse',
                    event_type TEXT NOT NULL,
                    task_id TEXT,
                    hidden INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    received_at INTEGER NOT NULL,
                    claimed_by TEXT,
                    lease_until INTEGER NOT NULL DEFAULT 0,
                    acked_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_cq_status_received
                    ON consumer_queue (status, received_at);
                CREATE TABLE IF NOT EXISTS command_outbox (
                    cmd_id TEXT PRIMARY KEY,
                    target TEXT NOT NULL DEFAULT 'pc-bridge',
                    cmd_type TEXT NOT NULL,
                    task_id TEXT,
                    session_id TEXT,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at INTEGER NOT NULL,
                    delivered_at INTEGER,
                    acked_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_co_target_status
                    ON command_outbox (target, status, created_at);
                """
            )
            conn.commit()
            self._db_ready = True
        return conn

    def _prune_old_rows(self, conn, now):
        cutoff = now - RETENTION_SECONDS
        conn.execute("DELETE FROM processed_events WHERE received_at < ?", (cutoff,))
        conn.execute("DELETE FROM consumer_queue WHERE status = 'acked' AND received_at < ?", (cutoff,))
        conn.execute("DELETE FROM command_outbox WHERE status = 'acked' AND created_at < ?", (cutoff,))

    def _get_meta(self, conn, key):
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def _set_meta(self, conn, key, value):
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # ---------------- Auth Helpers ----------------

    @staticmethod
    def auth_owner(cookie_ctx):
        if isinstance(cookie_ctx, dict) and cookie_ctx.get("user") == "owner":
            return "owner"
        return None

    def auth_token_role(self, headers):
        muse_expected = _read_token_file(self.muse_token_file)
        worker_expected = _read_token_file(self.worker_token_file)

        muse_hdr = (headers.get("X-Muse-Token") or "").strip()
        if muse_hdr:
            if muse_expected and hmac.compare_digest(muse_hdr, muse_expected):
                return "muse"
            return None

        worker_hdr = (headers.get("X-Worker-Token") or headers.get("X-LocalAgent-Token") or "").strip()
        if worker_hdr:
            if worker_expected and hmac.compare_digest(worker_hdr, worker_expected):
                return "worker"
            return None

        auth_hdr = (headers.get("Authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            bearer = auth_hdr[7:].strip()
            if bearer:
                if muse_expected and hmac.compare_digest(bearer, muse_expected):
                    return "muse"
                if worker_expected and hmac.compare_digest(bearer, worker_expected):
                    return "worker"
        return None

    # ---------------- Audit & Backup ----------------

    def _append_audit(
        self,
        event_id="",
        task_id=None,
        event_type="",
        actor_role="",
        source="",
        from_status=None,
        to_status=None,
        outcome="",
        reason="",
        revision=None,
        attempt=None,
        hidden=False,
    ):
        os.makedirs(os.path.dirname(self.audit_log) or ".", exist_ok=True)
        entry = {
            "audit_id": f"aud_{uuid.uuid4().hex[:12]}",
            "logged_at": int(time.time()),
            "event_id": event_id,
            "task_id": task_id,
            "event_type": event_type,
            "actor_role": actor_role,
            "source": source,
            "from_status": from_status,
            "to_status": to_status,
            "outcome": outcome,
            "reason": reason,
            "revision": revision,
            "attempt": attempt,
            "hidden": bool(hidden),
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with open(self.audit_log, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    def _backup_bytes(self, raw_bytes, tag):
        try:
            os.makedirs(self.backups_dir, exist_ok=True)
            name = f"tasks.json.{tag}.{int(time.time())}-{uuid.uuid4().hex[:6]}.bak"
            path = os.path.join(self.backups_dir, name)
            with open(path, "wb") as fh:
                fh.write(raw_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            self._prune_backups()
            return path
        except OSError:
            return None

    def _prune_backups(self):
        try:
            files = []
            for name in os.listdir(self.backups_dir):
                if name.startswith("tasks.json.") and name.endswith(".bak"):
                    full = os.path.join(self.backups_dir, name)
                    if os.path.isfile(full):
                        files.append((os.path.getmtime(full), full))
            files.sort(key=lambda x: x[0], reverse=True)
            for _, full in files[MAX_BACKUPS:]:
                try:
                    os.unlink(full)
                except OSError:
                    pass
        except OSError:
            pass

    def _fsync_dir(self, path):
        dir_path = os.path.dirname(os.path.abspath(path)) or "."
        try:
            dfd = os.open(dir_path, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass

    def _atomic_write_tasks(self, conn, root, old_raw_bytes=None):
        old_rev = int(root.get("revision") or 0) if isinstance(root.get("revision"), int) else 0
        if old_raw_bytes is not None:
            self._backup_bytes(old_raw_bytes, f"rev{old_rev}")
        root["revision"] = old_rev + 1
        root["updated_at"] = _cst_now_str()
        data = json.dumps(root, ensure_ascii=False, indent=2).encode("utf-8")
        os.makedirs(os.path.dirname(self.tasks_file) or ".", exist_ok=True)
        tmp = f"{self.tasks_file}.tmp-{os.getpid()}-{threading.get_ident()}"
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, self.tasks_file)
        self._fsync_dir(self.tasks_file)
        self._set_meta(conn, "tasks_sha256", _sha256_bytes(data))
        return root["revision"]

    def _load_tasks_for_write(self, conn, create_if_missing=False):
        """Load tasks.json inside _tasks_lock.

        Returns (root, raw_bytes, err_tuple).
        err_tuple is (http_code, code, message) if corrupted.
        """
        if not os.path.exists(self.tasks_file):
            if create_if_missing:
                return {"revision": 0, "updated_at": _cst_now_str(), "tasks": []}, None, None
            return None, None, None
        try:
            with open(self.tasks_file, "rb") as fh:
                raw_bytes = fh.read()
        except OSError as exc:
            return None, None, (503, "STORAGE_UNAVAILABLE", f"读取 tasks.json 失败: {exc}")
        if not raw_bytes.strip():
            return None, raw_bytes, (503, "STORAGE_CORRUPTED", "tasks.json 损坏（空文件），已拒绝写入以保护现场，请使用 taskctl rollback 恢复")
        try:
            root = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return None, raw_bytes, (503, "STORAGE_CORRUPTED", "tasks.json 损坏，已拒绝写入以保护现场，请使用 taskctl rollback 恢复")
        if not isinstance(root, dict) or not isinstance(root.get("tasks"), list):
            return None, raw_bytes, (503, "STORAGE_CORRUPTED", "tasks.json 根节点格式非法，已拒绝写入以保护现场，请使用 taskctl rollback 恢复")

        current_sha = _sha256_bytes(raw_bytes)
        known_sha = self._get_meta(conn, "tasks_sha256")
        if known_sha and known_sha != current_sha:
            self._backup_bytes(raw_bytes, "ext")
            self._append_audit(
                event_id="",
                task_id=None,
                event_type="external_edit_detected",
                actor_role="external",
                source="disk",
                outcome="external_edit_detected",
                reason="tasks.json changed outside engine lock; backed up before merge",
                revision=root.get("revision"),
            )
            self._set_meta(conn, "tasks_sha256", current_sha)
        elif not known_sha:
            self._set_meta(conn, "tasks_sha256", current_sha)
        return root, raw_bytes, None

    def _find_task(self, tasks, task_id=None, session_id=None):
        if task_id is not None and str(task_id) != "":
            for task in tasks:
                if isinstance(task, dict) and str(task.get("id", "")) == str(task_id):
                    return task
        if session_id:
            for task in tasks:
                if isinstance(task, dict) and any(
                    str(task.get(k, "")) == str(session_id) for k in ("sessionId", "session_id", "dsh_session_id")
                ):
                    return task
        return None

    def _enqueue_consumer(self, conn, event_id, event_type, task_id, hidden, payload, consumer="muse"):
        now = int(time.time())
        conn.execute(
            """
            INSERT OR IGNORE INTO consumer_queue
                (event_id, consumer, event_type, task_id, hidden, payload_json, status, received_at, claimed_by, lease_until, acked_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, NULL, 0, NULL)
            """,
            (
                event_id,
                consumer,
                event_type,
                task_id,
                1 if hidden else 0,
                json.dumps(payload, ensure_ascii=False),
                now,
            ),
        )

    def _enqueue_command_conn(self, conn, cmd_type, task_id, session_id, payload, target="pc-bridge"):
        now = int(time.time())
        cmd_id = f"cmd_{uuid.uuid4().hex[:16]}"
        conn.execute(
            """
            INSERT INTO command_outbox
                (cmd_id, target, cmd_type, task_id, session_id, payload_json, status, created_at, delivered_at, acked_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, NULL, NULL)
            """,
            (
                cmd_id,
                target,
                cmd_type,
                task_id,
                session_id,
                json.dumps(payload, ensure_ascii=False),
                now,
            ),
        )
        return cmd_id

    def enqueue_command(self, cmd_type, task_id, session_id, payload, target="pc-bridge"):
        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    return self._enqueue_command_conn(conn, cmd_type, task_id, session_id, payload, target=target)

    def pop_pending_commands(self, target="pc-bridge", ack_ids=None, limit=50):
        now = int(time.time())
        limit = max(1, min(100, int(limit)))
        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    if isinstance(ack_ids, list) and ack_ids:
                        clean = [str(x)[:128] for x in ack_ids[:200] if isinstance(x, str) and x.strip()]
                        if clean:
                            ph = ",".join("?" for _ in clean)
                            conn.execute(
                                f"UPDATE command_outbox SET status = 'acked', acked_at = ? "
                                f"WHERE target = ? AND cmd_id IN ({ph})",
                                [now, target] + clean,
                            )
                    rows = conn.execute(
                        """
                        SELECT cmd_id, cmd_type, task_id, session_id, payload_json, created_at
                        FROM command_outbox
                        WHERE target = ? AND status = 'pending'
                        ORDER BY created_at ASC, rowid ASC
                        LIMIT ?
                        """,
                        (target, limit),
                    ).fetchall()
                    out = []
                    ids = []
                    for r in rows:
                        ids.append(r["cmd_id"])
                        try:
                            payload = json.loads(r["payload_json"])
                        except Exception:
                            payload = {}
                        out.append(
                            {
                                "cmdId": r["cmd_id"],
                                "cmdType": r["cmd_type"],
                                "taskId": r["task_id"],
                                "sessionId": r["session_id"],
                                "payload": payload,
                                "createdAt": r["created_at"],
                            }
                        )
                    if ids:
                        ph = ",".join("?" for _ in ids)
                        conn.execute(
                            f"UPDATE command_outbox SET delivered_at = ? WHERE cmd_id IN ({ph})",
                            [now] + ids,
                        )
                    self._prune_old_rows(conn, now)
                    return out

    # ---------------- Read API ----------------

    def _empty_tasks_payload(self, available=False, file_mtime=None, warning=""):
        out = {
            "available": available,
            "source": self.tasks_file,
            "revision": 0,
            "updated_at": None,
            "file_mtime": file_mtime,
            "tasks": [],
            "total": 0,
            "counts": {
                "total": 0,
                "running": 0,
                "muse_review": 0,
                "review": 0,
                "done": 0,
                "blocked": 0,
                "pending": 0,
                "unknown": 0,
                "waiting_approval": 0,
            },
        }
        if warning:
            out["warning"] = warning
        return out

    def read_tasks(self, since_rev=None):
        if not os.path.exists(self.tasks_file):
            return self._empty_tasks_payload(available=False)
        try:
            st = os.stat(self.tasks_file)
            file_mtime = int(st.st_mtime)
            with open(self.tasks_file, "r", encoding="utf-8") as fh:
                raw_text = fh.read().strip()
        except Exception as e:
            return self._empty_tasks_payload(available=False, warning=f"读取 tasks.json 失败: {e}")

        if not raw_text:
            return self._empty_tasks_payload(available=True, file_mtime=file_mtime)

        try:
            parsed = json.loads(raw_text)
        except Exception as e:
            return self._empty_tasks_payload(
                available=True,
                file_mtime=file_mtime,
                warning=f"tasks.json JSON 解析失败，已容错返回空列表: {e}",
            )

        top_updated = None
        revision = 0
        if isinstance(parsed, list):
            raw_list = parsed
        elif isinstance(parsed, dict):
            raw_list = parsed.get("tasks")
            if raw_list is None:
                raw_list = parsed.get("items")
            if raw_list is None:
                raw_list = parsed.get("list")
            if not isinstance(raw_list, list):
                raw_list = []
            top_updated = parsed.get("updated_at")
            raw_rev = parsed.get("revision")
            revision = raw_rev if isinstance(raw_rev, int) and not isinstance(raw_rev, bool) else 0
        else:
            return self._empty_tasks_payload(
                available=True,
                file_mtime=file_mtime,
                warning="tasks.json 根节点格式非对象或数组，已容错返回空列表",
            )

        if since_rev is not None:
            try:
                if int(since_rev) == revision and revision > 0 and not any(
                    isinstance(row, dict) and row.get("runtime_state") in ("working", "running") for row in raw_list
                ):
                    return {
                        "unchanged": True,
                        "available": True,
                        "revision": revision,
                        "updated_at": top_updated if top_updated is not None else file_mtime,
                        "file_mtime": file_mtime,
                    }
            except (TypeError, ValueError):
                pass

        tasks = []
        for idx, item in enumerate(raw_list):
            if is_hidden_task(item):
                continue
            norm = _normalize_task(item, idx)
            if norm:
                tasks.append(norm)

        running_cnt = sum(1 for t in tasks if t["status"] == "运行中")
        muse_review_cnt = sum(
            1
            for t in tasks
            if t["status"] == "已完成待验收"
            and t.get("submission", {}).get("state") == "submitted"
            and t.get("muse_review", {}).get("state") == "pending"
        )
        review_cnt = sum(1 for t in tasks if t["status"] == "已完成待验收")
        done_cnt = sum(1 for t in tasks if t["status"] == "已完成已验")
        blocked_cnt = sum(1 for t in tasks if t["status"] == "卡点")
        waiting_approval_cnt = sum(
            1
            for t in tasks
            if t["status"] == "卡点"
            and (t.get("blocker") or {}).get("type") == "waiting_approval"
            and (t.get("blocker") or {}).get("approval")
            and not (t["blocker"]["approval"]).get("resolved")
        )
        unknown_cnt = sum(t["status"] == "未知" for t in tasks)
        pending_cnt = len(tasks) - running_cnt - review_cnt - done_cnt - blocked_cnt - unknown_cnt
        order = {"已完成待验收": 0, "卡点": 1, "运行中": 2, "未知": 3, "已完成已验": 5}
        tasks.sort(key=lambda task: order.get(task["status"], 4))

        return {
            "available": True,
            "source": self.tasks_file,
            "revision": revision,
            "updated_at": top_updated if top_updated is not None else file_mtime,
            "file_mtime": file_mtime,
            "tasks": tasks,
            "total": len(tasks),
            "counts": {
                "total": len(tasks),
                "running": running_cnt,
                "muse_review": muse_review_cnt,
                "review": review_cnt,
                "done": done_cnt,
                "blocked": blocked_cnt,
                "pending": pending_cnt,
                "unknown": unknown_cnt,
                "waiting_approval": waiting_approval_cnt,
            },
        }

    # ---------------- Event Queue Read/Ack ----------------

    def get_events(self, status="pending", limit=50, claim=False, consumer=None, lease_sec=180):
        if status not in ("pending", "acked", "all"):
            return 400, {"error": "invalid status"}
        try:
            limit = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            return 400, {"error": "invalid limit"}
        try:
            lease_sec = max(10, min(3600, int(lease_sec)))
        except (TypeError, ValueError):
            lease_sec = 180
        consumer_id = (str(consumer or "").strip())[:128]
        if claim and not consumer_id:
            return 400, {"error": "consumer is required when claim=true"}

        now = int(time.time())
        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    self._prune_old_rows(conn, now)
                    if claim:
                        total_row = conn.execute(
                            "SELECT COUNT(*) AS c FROM consumer_queue WHERE status = 'pending' AND (lease_until <= ? OR claimed_by = ?)",
                            (now, consumer_id),
                        ).fetchone()
                        rows = conn.execute(
                            """
                            SELECT * FROM consumer_queue
                            WHERE status = 'pending' AND (lease_until <= ? OR claimed_by = ?)
                            ORDER BY received_at ASC, rowid ASC
                            LIMIT ?
                            """,
                            (now, consumer_id, limit),
                        ).fetchall()
                        ids = [r["event_id"] for r in rows]
                        lease_until = now + lease_sec
                        if ids:
                            ph = ",".join("?" for _ in ids)
                            conn.execute(
                                f"UPDATE consumer_queue SET claimed_by = ?, lease_until = ? WHERE event_id IN ({ph})",
                                [consumer_id, lease_until] + ids,
                            )
                    else:
                        if status == "all":
                            total_row = conn.execute("SELECT COUNT(*) AS c FROM consumer_queue").fetchone()
                            rows = conn.execute(
                                "SELECT * FROM consumer_queue ORDER BY received_at ASC, rowid ASC LIMIT ?",
                                (limit,),
                            ).fetchall()
                        else:
                            total_row = conn.execute(
                                "SELECT COUNT(*) AS c FROM consumer_queue WHERE status = ?",
                                (status,),
                            ).fetchone()
                            rows = conn.execute(
                                "SELECT * FROM consumer_queue WHERE status = ? ORDER BY received_at ASC, rowid ASC LIMIT ?",
                                (status, limit),
                            ).fetchall()

                    events = []
                    for r in rows:
                        try:
                            payload = json.loads(r["payload_json"])
                        except Exception:
                            payload = {}
                        item = dict(payload)
                        item["eventId"] = r["event_id"]
                        item["eventType"] = r["event_type"]
                        item["receivedAt"] = r["received_at"]
                        item["status"] = r["status"]
                        item["ackedAt"] = r["acked_at"]
                        item["hidden"] = bool(r["hidden"])
                        item["claimedBy"] = consumer_id if claim else r["claimed_by"]
                        item["leaseUntil"] = (now + lease_sec) if claim else r["lease_until"]
                        events.append(item)
                    return 200, {"ok": True, "events": events, "total": int(total_row["c"]) if total_row else len(events)}

    def ack_events(self, ids):
        if not isinstance(ids, list) or len(ids) > 200 or any(not isinstance(x, str) for x in ids):
            return 400, {"error": "eventIds must be an array of at most 200 strings"}
        now = int(time.time())
        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    found = set()
                    newly = 0
                    for eid in ids:
                        row = conn.execute(
                            "SELECT status FROM consumer_queue WHERE event_id = ?",
                            (eid,),
                        ).fetchone()
                        if row is None:
                            continue
                        found.add(eid)
                        if row["status"] != "acked":
                            conn.execute(
                                "UPDATE consumer_queue SET status = 'acked', acked_at = ?, lease_until = 0 WHERE event_id = ?",
                                (now, eid),
                            )
                            newly += 1
                    self._prune_old_rows(conn, now)
                    return 200, {"ok": True, "acked": newly, "notFound": [x for x in ids if x not in found]}

    # ---------------- Event Normalization ----------------

    def _normalize_event(self, data):
        def get(name, alias=None):
            return data.get(name) if name in data else (data.get(alias) if alias else None)

        event_id = get("eventId", "event_id")
        if not isinstance(event_id, str) or not _EVENT_ID_RE.fullmatch(event_id):
            return None, "eventId is required and must match [A-Za-z0-9._:-]{1,128}"
        raw_type = get("eventType", "event_type")
        if not isinstance(raw_type, str) or raw_type not in EVENT_TYPE_ALIASES:
            return None, "invalid eventType"
        etype = EVENT_TYPE_ALIASES[raw_type]

        session = get("sessionId", "session_id")
        task_id = get("taskId", "task_id")
        if session is not None and len(str(session)) > 128:
            return None, "sessionId too long"
        if task_id is not None and len(str(task_id)) > 128:
            return None, "taskId too long"

        event = {"eventId": event_id, "eventType": etype}
        if session is not None:
            event["sessionId"] = str(session)
        if task_id is not None:
            event["taskId"] = str(task_id)

        title = _bounded_string(data.get("title"), 200, redact=True)
        if title is not None:
            event["title"] = title
        completed = get("completedAt", "completed_at")
        if completed is not None:
            event["completedAt"] = completed[:64] if isinstance(completed, str) else completed
        summary = _bounded_string(data.get("summary"), 600, redact=True)
        if summary is not None:
            event["summary"] = summary
        note = _bounded_string(data.get("note"), 600, redact=True)
        if note is not None:
            event["note"] = note

        artifacts = data.get("artifacts")
        if isinstance(artifacts, list):
            event["artifacts"] = [redact_text(str(x)[:500]) for x in artifacts if isinstance(x, str)][:20]

        ev_url = get("evidence_url", "evidenceUrl")
        if ev_url is not None:
            cleaned_url = safe_evidence_url(ev_url)
            if cleaned_url:
                event["evidence_url"] = cleaned_url
        ev_label = get("evidence_label", "evidenceLabel")
        if ev_label is not None:
            event["evidence_label"] = _bounded_string(ev_label, 120, redact=True)

        no_art = get("no_artifact_reason", "noArtifactReason")
        if no_art is not None:
            event["no_artifact_reason"] = _bounded_string(no_art, 300, redact=True)

        if "checked" in data:
            event["checked"] = _normalize_str_list(data.get("checked"), limit=20, item_limit=200, redact=True)
        if "unchecked" in data:
            event["unchecked"] = _normalize_str_list(data.get("unchecked"), limit=20, item_limit=200, redact=True)
        if "reason_tags" in data or "reasonTags" in data:
            event["reason_tags"] = _normalize_str_list(
                get("reason_tags", "reasonTags"), limit=10, item_limit=80, redact=True
            )
        if "requeue" in data:
            event["requeue"] = bool(data.get("requeue"))

        if "attempt" in data and data.get("attempt") is not None:
            att = data.get("attempt")
            if isinstance(att, int) and not isinstance(att, bool) and att >= 1:
                event["attempt"] = att
            else:
                return None, "attempt must be a positive integer"

        occ = get("occurredAt", "occurred_at")
        occ_ts = _parse_ts(occ)
        if occ_ts is not None:
            event["occurredAt"] = occ_ts

        if "tools" in data and data.get("tools") is not None:
            event["tools"] = normalize_tools(data.get("tools"))

        for key in ("source", "host", "turnId"):
            if data.get(key) is not None:
                event[key] = _bounded_string(data.get(key), 128)
        if isinstance(data.get("durationMs"), (int, float)) and not isinstance(data.get("durationMs"), bool):
            event["durationMs"] = data["durationMs"]
        signals = data.get("signals")
        if isinstance(signals, dict):
            try:
                if len(json.dumps(signals, ensure_ascii=False)) <= 2000:
                    event["signals"] = signals
            except (TypeError, ValueError):
                pass
        if etype == "task.blocked" and data.get("blocker"):
            event["blocker"] = _bounded_string(data["blocker"], 400, redact=True)
        if etype == "task.waiting_approval":
            event["approval"] = _normalize_approval(
                data.get("approval"), event_id, fallback_summary=event.get("summary") or ""
            )
        if data.get("expected_revision") is not None:
            er = data.get("expected_revision")
            if isinstance(er, int) and not isinstance(er, bool) and er >= 0:
                event["expected_revision"] = er
        return event, None

    # ---------------- Event Ingestion ----------------

    def ingest_event(self, data, actor_role):
        event, error = self._normalize_event(data)
        if error:
            return 400, {"error": error}

        etype = event["eventType"]
        eid = event["eventId"]
        tid = event.get("taskId")
        source = event.get("source") or actor_role

        # 3-tier write-lock check (never trust actor in body)
        if etype == "task.verified" and actor_role != "owner":
            now = int(time.time())
            alert_id = f"sec_{eid}"[:128]
            with self._tasks_lock():
                with contextlib.closing(self._connect_db()) as conn:
                    with conn:
                        self._enqueue_consumer(
                            conn,
                            alert_id,
                            "security.alert",
                            tid,
                            False,
                            {
                                "eventId": alert_id,
                                "eventType": "security.alert",
                                "taskId": tid,
                                "source": "task-engine",
                                "summary": f"拦截越权验收尝试：actor_role={actor_role} 试图写入 task.verified (eventId={eid})",
                                "originalEventId": eid,
                                "occurredAt": now,
                            },
                        )
                self._append_audit(
                    event_id=eid,
                    task_id=tid,
                    event_type=etype,
                    actor_role=actor_role,
                    source=source,
                    outcome="security_violation",
                    reason="non-owner actor attempted task.verified",
                )
            return 403, {"error": "仅 Owner 本人 SSO 可执行最终验收", "code": "FORBIDDEN_VERIFIER"}

        if etype in MUSE_ONLY_EVENTS and actor_role not in ("muse", "owner"):
            self._append_audit(
                event_id=eid,
                task_id=tid,
                event_type=etype,
                actor_role=actor_role,
                source=source,
                outcome="rejected",
                reason="worker actor forbidden for privileged event",
            )
            return 403, {"error": f"角色 {actor_role} 无权提交 {etype}", "code": "FORBIDDEN_ACTOR"}

        payload_hash = _canonical_hash(event)
        now = int(time.time())

        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    existing = conn.execute(
                        "SELECT payload_hash, response_json FROM processed_events WHERE event_id = ?",
                        (eid,),
                    ).fetchone()
                    if existing is not None:
                        if existing["payload_hash"] != payload_hash:
                            self._append_audit(
                                event_id=eid,
                                task_id=tid,
                                event_type=etype,
                                actor_role=actor_role,
                                source=source,
                                outcome="rejected",
                                reason="eventId payload conflict",
                            )
                            return 409, {"error": "eventId payload conflict", "code": "EVENT_ID_CONFLICT"}
                        prev = {}
                        try:
                            prev = json.loads(existing["response_json"] or "{}")
                        except Exception:
                            pass
                        resp = {
                            "ok": True,
                            "duplicate": True,
                            "eventId": eid,
                            "taskUpdated": False,
                            "taskId": prev.get("taskId"),
                            "taskStatus": prev.get("taskStatus"),
                        }
                        return 200, resp

                    root, raw_bytes, load_err = self._load_tasks_for_write(conn, create_if_missing=False)
                    if load_err:
                        code, err_code, msg = load_err
                        return code, {"error": msg, "code": err_code}

                    task = self._find_task(root["tasks"], tid, event.get("sessionId")) if root else None
                    if task is None:
                        self._enqueue_consumer(conn, eid, etype, tid, False, event)
                        resp = {
                            "ok": True,
                            "duplicate": False,
                            "eventId": eid,
                            "taskUpdated": False,
                            "taskId": None,
                            "taskStatus": None,
                        }
                        conn.execute(
                            """
                            INSERT INTO processed_events
                                (event_id, event_type, task_id, payload_hash, source, actor, received_at, outcome, response_json)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (eid, etype, tid, payload_hash, source, actor_role, now, "unmatched", json.dumps(resp, ensure_ascii=False)),
                        )
                        self._append_audit(
                            event_id=eid,
                            task_id=tid,
                            event_type=etype,
                            actor_role=actor_role,
                            source=source,
                            outcome="unmatched",
                            reason="task not found; queued without creating task",
                        )
                        self._prune_old_rows(conn, now)
                        return 200, resp

                    hidden = is_hidden_task(task)
                    real_task_id = task.get("id")
                    old_status = (_normalize_task(task, 0) or {}).get("status", "未知")
                    task_rev = task.get("revision") if isinstance(task.get("revision"), int) else 1
                    task_attempt = task.get("attempt") if isinstance(task.get("attempt"), int) and task.get("attempt") >= 1 else 1

                    # Optional optimistic lock
                    if "expected_revision" in event and event["expected_revision"] != task_rev:
                        return 409, {
                            "error": "任务已被更新，请刷新后重试",
                            "code": "REVISION_CONFLICT",
                            "currentRevision": task_rev,
                        }

                    http_code, err_body, updated, reason, stale = self._apply_event_to_task(
                        task, event, actor_role, old_status, task_attempt, now
                    )
                    if err_body is not None:
                        self._append_audit(
                            event_id=eid,
                            task_id=real_task_id,
                            event_type=etype,
                            actor_role=actor_role,
                            source=source,
                            from_status=old_status,
                            to_status=old_status,
                            outcome="rejected",
                            reason=err_body.get("code") or err_body.get("error", ""),
                            revision=task_rev,
                            attempt=task_attempt,
                            hidden=hidden,
                        )
                        return http_code, err_body

                    new_root_rev = root.get("revision", 0)
                    new_status = (_normalize_task(task, 0) or {}).get("status", old_status)
                    new_attempt = task.get("attempt", task_attempt)
                    if updated:
                        task["revision"] = task_rev + 1
                        task["updated_at"] = _cst_now_str(now)
                        task["last_event_id"] = eid
                        if event.get("sessionId") is not None:
                            task["sessionId"] = event["sessionId"]
                        if event.get("occurredAt") is not None:
                            task["last_event_at"] = max(int(task.get("last_event_at") or 0), int(event["occurredAt"]))
                        new_root_rev = self._atomic_write_tasks(conn, root, old_raw_bytes=raw_bytes)

                    queue_payload = dict(event)
                    queue_payload["taskId"] = real_task_id
                    queue_payload["taskStatus"] = new_status
                    queue_payload["attempt"] = new_attempt
                    self._enqueue_consumer(conn, eid, etype, real_task_id, hidden, queue_payload)

                    resp = {
                        "ok": True,
                        "duplicate": False,
                        "eventId": eid,
                        "taskUpdated": updated,
                        "taskId": real_task_id,
                        "taskStatus": new_status,
                        "revision": new_root_rev,
                        "attempt": new_attempt,
                    }
                    if reason:
                        resp["reason"] = reason
                    if stale:
                        resp["stale"] = True

                    outcome = "applied" if updated else ("stale_ignored" if stale else "ignored")
                    conn.execute(
                        """
                        INSERT INTO processed_events
                            (event_id, event_type, task_id, payload_hash, source, actor, received_at, outcome, response_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (eid, etype, real_task_id, payload_hash, source, actor_role, now, outcome, json.dumps(resp, ensure_ascii=False)),
                    )
                    self._append_audit(
                        event_id=eid,
                        task_id=real_task_id,
                        event_type=etype,
                        actor_role=actor_role,
                        source=source,
                        from_status=old_status,
                        to_status=new_status,
                        outcome=outcome,
                        reason=reason or "",
                        revision=new_root_rev,
                        attempt=new_attempt,
                        hidden=hidden,
                    )
                    self._prune_old_rows(conn, now)
                    return 200, resp

    def _apply_event_to_task(self, task, event, actor_role, old_status, task_attempt, now):
        """Apply normalized event to task dict in-place.

        Returns (http_code, err_body_or_None, updated_bool, reason_str, stale_bool).
        """
        etype = event["eventType"]

        # Immutability of 已完成已验 (only Owner SSO reopen can leave it)
        if old_status == "已完成已验":
            if etype == "task.hidden":
                return 409, {"error": "已验收任务不可重新隐藏", "code": "INVALID_TRANSITION"}, False, "already_verified", False
            return 200, None, False, "already_verified", False

        ev_summary = event.get("summary") or ""
        ev_note = event.get("note") or ""
        ev_artifacts = event.get("artifacts") if "artifacts" in event else None
        ev_url = event.get("evidence_url") or ""
        ev_label = event.get("evidence_label") or ""
        ev_attempt = event.get("attempt")

        if ev_attempt is not None and ev_attempt < task_attempt:
            return 200, None, False, "stale_attempt", True
        if event.get("occurredAt") is not None and event["occurredAt"] < (task.get("last_event_at") or 0):
            return 200, None, False, "stale_event", True
        if etype == "task.hidden":
            task["hidden"] = True
            return 200, None, True, "", False
        if etype == "task.revealed":
            for k in ("hidden", "surprise", "secret"):
                task.pop(k, None)
            task["hidden"] = False
            return 200, None, True, "", False

        if etype == "task.submitted":
            if (task.get("blocker") or {}).get("type") in ("waiting_approval", "paused"):
                return 200, None, False, "awaiting_owner", True
            # Evidence guard (fail-closed)
            existing_artifacts = task.get("artifacts") if isinstance(task.get("artifacts"), list) else []
            existing_url = safe_evidence_url(task.get("evidence_url"))
            no_art_reason = (event.get("no_artifact_reason") or "").strip()
            has_no_art_flag = bool(task.get("no_artifact_required"))
            if task_attempt > 1:
                existing_artifacts, existing_url = [], ""
            ev_artifacts = [a for a in (ev_artifacts or []) if a.strip()]
            if not (ev_artifacts or existing_artifacts or ev_url or existing_url or no_art_reason or has_no_art_flag):
                return (
                    422,
                    {"error": "提交必须附带 artifacts、evidence_url 或 no_artifact_reason", "code": "MISSING_EVIDENCE"},
                    False,
                    "missing_evidence",
                    False,
                )

            if ev_attempt is not None:
                if ev_attempt < task_attempt:
                    return 200, None, False, "stale_attempt", True
                if ev_attempt > task_attempt:
                    task["attempt"] = ev_attempt
                    task_attempt = ev_attempt
                    task.pop("blocker", None)
                    task.pop("blocker_type", None)
                    task.pop("pending_approval", None)
                else:
                    # Same-attempt negative terminal precedence (sacp)
                    blk = task.get("blocker") if isinstance(task.get("blocker"), dict) else {}
                    blk_attempt = blk.get("attempt", task_attempt)
                    if old_status == "卡点" and blk.get("type") in NEGATIVE_BLOCKER_TYPES and blk_attempt == task_attempt:
                        return 200, None, False, "negative_terminal_precedence", False
            else:
                blk = task.get("blocker") if isinstance(task.get("blocker"), dict) else {}
                blk_attempt = blk.get("attempt", task_attempt)
                if old_status == "卡点" and blk.get("type") in NEGATIVE_BLOCKER_TYPES and blk_attempt == task_attempt:
                    return 200, None, False, "negative_terminal_precedence", False

            merged_artifacts = ev_artifacts if ev_artifacts else existing_artifacts
            final_url = ev_url or existing_url
            task["status"] = "已完成待验收"
            task["attempt"] = task_attempt
            task["runtime_state"] = "done"
            task["runtime_updated_at"] = min(event.get("occurredAt", now), now)
            task["submission"] = {
                "state": "submitted",
                "at": now,
                "by": event.get("source") or actor_role,
                "summary": ev_summary,
                "artifacts": merged_artifacts,
                "evidence_url": final_url,
                "no_artifact_reason": no_art_reason,
                "attempt": task_attempt,
            }
            task["muse_review"] = {
                "state": "pending",
                "at": None,
                "by": None,
                "checked": [],
                "unchecked": [],
                "note": "",
                "attempt": task_attempt,
            }
            task.pop("pending_approval", None)
            task.pop("blocker_type", None)
            task["blocker"] = None
            task["artifacts"] = merged_artifacts
            task["evidence_url"] = final_url
            if ev_label:
                task["evidence_label"] = ev_label
            if event.get("completedAt") is not None:
                task["completed_at"] = event["completedAt"]
            if ev_summary:
                task["summary"] = ev_summary
                task["event_summary"] = ev_summary
            if "tools" in event and event["tools"]:
                existing_tools = normalize_tools(task.get("tools"))
                for t in event["tools"]:
                    if t not in existing_tools:
                        existing_tools.append(t)
                task["tools"] = existing_tools
            return 200, None, True, "", False

        if etype in ("task.error", "task.blocked", "task.stalled"):
            if ev_attempt is not None and ev_attempt < task_attempt:
                return 200, None, False, "stale_attempt", True
            if ev_attempt is not None and ev_attempt > task_attempt:
                task["attempt"] = ev_attempt
                task_attempt = ev_attempt
            btype = {"task.error": "error", "task.blocked": "blocked", "task.stalled": "stalled"}[etype]
            prefixes = {"error": "【报错】", "blocked": "【卡点】", "stalled": "【僵死】"}
            prefix = prefixes[btype]
            task["status"] = "卡点"
            task["attempt"] = task_attempt
            task["runtime_state"] = "blocked"
            task["runtime_updated_at"] = now
            task["blocker_type"] = btype
            task.pop("pending_approval", None)
            msg = event.get("blocker") or ev_summary or ev_note or str(task.get("summary") or "")
            task["blocker"] = {
                "type": btype,
                "since": now,
                "message": msg,
                "attempt": task_attempt,
                "approval": None,
            }
            # Same-attempt negative terminal overrides submitted (preserve artifacts for forensics)
            sub = task.get("submission")
            if isinstance(sub, dict) and sub.get("state") == "submitted" and sub.get("attempt", task_attempt) == task_attempt:
                sub["state"] = "rejected"
                mr = task.get("muse_review")
                if isinstance(mr, dict):
                    mr["state"] = "none"
            if ev_summary:
                task["summary"] = ev_summary if ev_summary.startswith(prefix) else prefix + ev_summary
                task["event_summary"] = ev_summary
            else:
                cur = str(task.get("summary") or "")
                if not cur.startswith(prefix):
                    task["summary"] = prefix + cur
            return 200, None, True, "", False

        if etype == "task.waiting_approval":
            if ev_attempt is not None and ev_attempt < task_attempt:
                return 200, None, False, "stale_attempt", True
            if ev_attempt is not None and ev_attempt > task_attempt:
                task["attempt"] = ev_attempt
                task_attempt = ev_attempt
            prefix = "【待审批】"
            approval_obj = event.get("approval") or _normalize_approval({}, event["eventId"], ev_summary)
            task["status"] = "卡点"
            task["attempt"] = task_attempt
            task["runtime_state"] = "blocked"
            task["runtime_updated_at"] = now
            task["blocker_type"] = "waiting_approval"
            task["pending_approval"] = True
            task["blocker"] = {
                "type": "waiting_approval",
                "since": now,
                "message": ev_summary or approval_obj.get("question") or "",
                "attempt": task_attempt,
                "approval": approval_obj,
            }
            if ev_summary:
                task["summary"] = ev_summary if ev_summary.startswith(prefix) else prefix + ev_summary
                task["event_summary"] = ev_summary
            else:
                cur = str(task.get("summary") or "")
                if not cur.startswith(prefix):
                    task["summary"] = prefix + cur
            return 200, None, True, "", False

        if etype == "task.accepted":
            if old_status in ("运行中", "已完成待验收"):
                return 200, None, False, "no_regression", True
            if old_status == "卡点":
                return 200, None, False, "no_regression", True
            task["status"] = "已接单"
            task["runtime_state"] = "unknown"
            task["runtime_updated_at"] = now
            if ev_summary:
                task["summary"] = ev_summary
            return 200, None, True, "", False

        if etype == "task.idle":
            if old_status in ("卡点", "已完成待验收"):
                return 200, None, False, "no_regression", True
            task.update(status="已接单", runtime_state="idle", runtime_updated_at=now, summary=ev_summary)
            return 200, None, True, "", False

        if etype in ("task.started", "task.progress"):
            occ = event.get("occurredAt")
            last_ev_at = task.get("last_event_at")
            if occ is not None and isinstance(last_ev_at, (int, float)) and occ < last_ev_at:
                if old_status in ("已完成待验收", "卡点") or (task.get("submission") or {}).get("state") == "submitted":
                    return 200, None, False, "stale_event", True
            if old_status == "已完成待验收":
                return 200, None, False, "no_regression", True
            if old_status == "卡点" and (task.get("blocker") or {}).get("type") in ("waiting_approval", "paused"):
                return 200, None, False, "awaiting_owner", True
            if old_status == "卡点" and etype == "task.started":
                task["attempt"] = task_attempt + 1
                task["blocker"] = None
                task.pop("blocker_type", None)
                task.pop("pending_approval", None)
                task["pause_state"] = "none"
                task["status"] = "运行中"
            elif old_status == "卡点" and etype == "task.progress":
                return 200, None, False, "blocked_ignores_progress", True
            else:
                task["status"] = "运行中"
                if etype == "task.started":
                    task["pause_state"] = "none"
            task["runtime_state"] = "working"
            task["runtime_updated_at"] = min(event.get("occurredAt", now), now)
            if ev_summary:
                task["summary"] = ev_summary
                task["event_summary"] = ev_summary
            if "tools" in event and event["tools"]:
                existing_tools = normalize_tools(task.get("tools"))
                for t in event["tools"]:
                    if t not in existing_tools:
                        existing_tools.append(t)
                task["tools"] = existing_tools
            return 200, None, True, "", False

        if etype == "task.paused":
            msg = ev_summary or ev_note or "执行器已确认暂停"
            task["pause_state"] = "paused"
            task["paused_at"] = now
            task["status"] = "卡点"
            task["runtime_state"] = "idle"
            task["runtime_updated_at"] = now
            task["blocker_type"] = "paused"
            task.pop("pending_approval", None)
            task["blocker"] = {
                "type": "paused",
                "since": now,
                "message": msg,
                "attempt": task_attempt,
                "approval": None,
            }
            if not str(task.get("summary") or "").startswith("【已暂停】"):
                task["summary"] = "【已暂停】" + (msg if ev_summary or ev_note else str(task.get("summary") or msg))
            return 200, None, True, "", False

        if etype == "task.unblocked":
            task["blocker"] = None
            task.pop("blocker_type", None)
            task.pop("pending_approval", None)
            task["pause_state"] = "none"
            task["attempt"] = task_attempt + 1
            task.update(status="已接单", runtime_state="unknown", runtime_updated_at=None)
            if ev_summary or ev_note:
                task["summary"] = ev_summary or ev_note
            return 200, None, True, "", False

        if etype == "task.muse_verified":
            if old_status != "已完成待验收":
                return 409, {"error": "请先提交交付证据", "code": "INVALID_TRANSITION"}, False, "no_submission", False
            checked = event.get("checked") if "checked" in event else []
            unchecked = event.get("unchecked") if "unchecked" in event else []
            note = ev_note or ev_summary or ""
            task["status"] = "已完成待验收"
            task["muse_review"] = {
                "state": "passed",
                "at": now,
                "by": actor_role,
                "checked": checked,
                "unchecked": unchecked,
                "note": note,
                "attempt": task_attempt,
            }
            ver = task.get("verification") if isinstance(task.get("verification"), dict) else {}
            ver["state"] = "unverified"
            ver["attempt"] = task_attempt
            task["verification"] = ver
            task["blocker"] = None
            task.pop("blocker_type", None)
            task.pop("pending_approval", None)
            task["pause_state"] = "none"
            task["runtime_state"] = "done"
            if ev_url:
                task["evidence_url"] = ev_url
            if ev_label:
                task["evidence_label"] = ev_label
            if ev_artifacts:
                task["artifacts"] = ev_artifacts
            if ev_summary:
                task["summary"] = ev_summary
            return 200, None, True, "", False

        if etype in ("task.rejected", "task.corrected"):
            tags = event.get("reason_tags") or []
            note = ev_note or ev_summary or ""
            rejs = task.get("rejections") if isinstance(task.get("rejections"), list) else []
            rejs.append(
                {
                    "at": now,
                    "by": actor_role,
                    "reason_tags": tags,
                    "note": note,
                    "attempt": task_attempt,
                }
            )
            task["rejections"] = rejs[-20:]
            task["attempt"] = task_attempt + 1
            task.update(status="已派单" if event.get("requeue") else "已接单", runtime_state="unknown", runtime_updated_at=None)
            task["blocker"] = None
            task.pop("blocker_type", None)
            task.pop("pending_approval", None)
            task["pause_state"] = "none"
            sub = task.get("submission") if isinstance(task.get("submission"), dict) else {}
            sub["state"] = "rejected"
            task["submission"] = sub
            mr = task.get("muse_review") if isinstance(task.get("muse_review"), dict) else {}
            mr["state"] = "rejected"
            task["muse_review"] = mr
            ver = task.get("verification") if isinstance(task.get("verification"), dict) else {}
            ver["state"] = "unverified"
            task["verification"] = ver
            if note:
                task["summary"] = f"【已打回】{note}" if not note.startswith("【已打回】") else note
            return 200, None, True, "", False

        if etype == "task.dispatched":
            if old_status in ("待派", "已派单"):
                task["status"] = "已派单"
                if ev_summary:
                    task["summary"] = ev_summary
                return 200, None, True, "", False
            return 409, {"error": f"当前状态 {old_status} 不允许重新派单", "code": "INVALID_TRANSITION"}, False, "invalid_transition", False

        return 400, {"error": f"unsupported eventType: {etype}"}, False, "unsupported", False

    # ---------------- Dispatch Task (Muse / Owner) ----------------

    def dispatch_task(self, data, actor_role):
        if actor_role not in ("muse", "owner"):
            return 403, {"error": f"角色 {actor_role} 无权派单", "code": "FORBIDDEN_ACTOR"}
        if not isinstance(data, dict):
            return 400, {"error": "请求体必须为 JSON 对象"}
        task_id = str(data.get("id") or "").strip()
        title = _bounded_string(data.get("title"), 200, redact=True) or ""
        assignee = _bounded_string(data.get("assignee"), 80) or ""
        if not _TASK_ID_RE.fullmatch(task_id):
            return 400, {"error": "id 必填且仅允许 [A-Za-z0-9._:-]{1,128}"}
        if not title.strip():
            return 400, {"error": "title 必填"}
        if not assignee.strip():
            return 400, {"error": "assignee 必填"}

        raw_status = str(data.get("status") or "已派单").strip()
        status = "待派" if raw_status in ("待派", "pending", "todo") else "已派单"
        now = int(time.time())
        eid = str(data.get("eventId") or f"disp_{task_id}_{now}_{uuid.uuid4().hex[:6]}")[:128]

        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    root, raw_bytes, load_err = self._load_tasks_for_write(conn, create_if_missing=True)
                    if load_err:
                        code, err_code, msg = load_err
                        return code, {"error": msg, "code": err_code}

                    existing = self._find_task(root["tasks"], task_id)
                    if existing is not None:
                        old_status = str(existing.get("status") or "待派").strip()
                        if old_status == "已完成已验":
                            return 409, {"error": "已验收任务不可改派，请先重开", "code": "INVALID_TRANSITION"}
                        if old_status not in ("待派", "已派单"):
                            return 409, {"error": f"当前状态 {old_status} 不可覆盖派单", "code": "INVALID_TRANSITION"}
                        existing.update(
                            {
                                "title": title.strip(),
                                "assignee": assignee.strip(),
                                "status": status,
                                "channel": _bounded_string(data.get("channel"), 80) or existing.get("channel", ""),
                                "model_tier": _bounded_string(data.get("model_tier"), 80) or existing.get("model_tier", ""),
                                "dispatch_reason": _bounded_string(data.get("dispatch_reason"), 400, redact=True) or existing.get("dispatch_reason", ""),
                                "acceptance_criteria": _normalize_str_list(data.get("acceptance_criteria"), redact=True)
                                if "acceptance_criteria" in data
                                else existing.get("acceptance_criteria", []),
                                "tools": normalize_tools(data.get("tools")) if "tools" in data else existing.get("tools", []),
                                "summary": _bounded_string(data.get("summary"), 600, redact=True) or existing.get("summary", ""),
                                "updated_at": _cst_now_str(now),
                                "revision": (existing.get("revision") if isinstance(existing.get("revision"), int) else 1) + 1,
                                "last_event_id": eid,
                            }
                        )
                        if "hidden" in data:
                            existing["hidden"] = bool(data.get("hidden"))
                        if isinstance(data.get("sla_sec"), int):
                            existing["sla_sec"] = data["sla_sec"]
                        if isinstance(data.get("max_retries"), int):
                            existing["max_retries"] = data["max_retries"]
                        task_obj = existing
                        from_status = old_status
                    else:
                        task_obj = {
                            "id": task_id,
                            "title": title.strip(),
                            "assignee": assignee.strip(),
                            "channel": _bounded_string(data.get("channel"), 80) or "",
                            "model_tier": _bounded_string(data.get("model_tier"), 80) or "",
                            "dispatch_reason": _bounded_string(data.get("dispatch_reason"), 400, redact=True) or "",
                            "acceptance_criteria": _normalize_str_list(data.get("acceptance_criteria"), redact=True),
                            "status": status,
                            "summary": _bounded_string(data.get("summary"), 600, redact=True) or "",
                            "evidence_url": safe_evidence_url(data.get("evidence_url")),
                            "evidence_label": _bounded_string(data.get("evidence_label"), 120, redact=True) or "",
                            "tools": normalize_tools(data.get("tools")),
                            "artifacts": [],
                            "updated_at": _cst_now_str(now),
                            "revision": 1,
                            "attempt": 1,
                            "runtime_state": "unknown",
                            "runtime_updated_at": None,
                            "pause_state": "none",
                            "submission": {
                                "state": "none",
                                "at": None,
                                "by": None,
                                "summary": "",
                                "artifacts": [],
                                "evidence_url": "",
                                "no_artifact_reason": "",
                                "attempt": 1,
                            },
                            "muse_review": {
                                "state": "none",
                                "at": None,
                                "by": None,
                                "checked": [],
                                "unchecked": [],
                                "note": "",
                                "attempt": 1,
                            },
                            "verification": {
                                "state": "unverified",
                                "at": None,
                                "by": None,
                                "note": "",
                                "attempt": 1,
                                "history": [],
                            },
                            "blocker": None,
                            "rejections": [],
                            "hidden": bool(data.get("hidden", False)),
                            "last_event_id": eid,
                            "sla_sec": data.get("sla_sec") if isinstance(data.get("sla_sec"), int) else None,
                            "retry_count": 0,
                            "max_retries": data.get("max_retries") if isinstance(data.get("max_retries"), int) else None,
                        }
                        if data.get("sessionId"):
                            task_obj["sessionId"] = _bounded_string(data.get("sessionId"), 128)
                        if data.get("no_artifact_required"):
                            task_obj["no_artifact_required"] = True
                        root["tasks"].append(task_obj)
                        from_status = None

                    new_root_rev = self._atomic_write_tasks(conn, root, old_raw_bytes=raw_bytes)
                    self._append_audit(
                        event_id=eid,
                        task_id=task_id,
                        event_type="task.dispatched",
                        actor_role=actor_role,
                        source=actor_role,
                        from_status=from_status,
                        to_status=status,
                        outcome="applied",
                        revision=new_root_rev,
                        attempt=task_obj.get("attempt", 1),
                        hidden=bool(task_obj.get("hidden")),
                    )
                    return 200, {
                        "ok": True,
                        "revision": new_root_rev,
                        "task": _normalize_task(task_obj, 0),
                    }

    # ---------------- Owner SSO Direct Controls ----------------

    def owner_verify(self, task_id, action, body):
        action = str(action or "verify").strip().lower()
        if action not in ("verify", "reject", "reopen"):
            return 400, {"error": "action must be verify, reject, or reopen"}
        note = _bounded_string(body.get("note"), 600, redact=True) or ""
        reason_tags = _normalize_str_list(body.get("reason_tags") or body.get("reasonTags"), limit=10, item_limit=80, redact=True)
        expected_rev, rev_err = _parse_expected_revision(body.get("expected_revision"))
        if rev_err:
            return 400, {"error": rev_err}
        requeue = bool(body.get("requeue", False))
        now = int(time.time())
        eid = f"wil_{action}_{task_id}_{now}_{uuid.uuid4().hex[:6]}"[:128]

        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    root, raw_bytes, load_err = self._load_tasks_for_write(conn, create_if_missing=False)
                    if load_err:
                        code, err_code, msg = load_err
                        return code, {"error": msg, "code": err_code}
                    task = self._find_task(root["tasks"], task_id) if root else None
                    if task is None:
                        return 404, {"error": "任务不存在", "code": "NOT_FOUND"}

                    hidden = is_hidden_task(task)
                    old_status = (_normalize_task(task, 0) or {}).get("status", "未知")
                    task_rev = task.get("revision") if isinstance(task.get("revision"), int) else 1
                    task_attempt = task.get("attempt") if isinstance(task.get("attempt"), int) and task.get("attempt") >= 1 else 1

                    if expected_rev is not None and expected_rev != task_rev:
                        return 409, {
                            "error": "任务已被更新，请刷新后重试",
                            "code": "REVISION_CONFLICT",
                            "currentRevision": task_rev,
                        }

                    ver = task.get("verification") if isinstance(task.get("verification"), dict) else {"state": "unverified", "history": []}
                    history = ver.get("history") if isinstance(ver.get("history"), list) else []

                    if action == "verify":
                        if old_status == "已完成已验":
                            return 200, {
                                "ok": True,
                                "idempotent": True,
                                "revision": root.get("revision", 0),
                                "task": _normalize_task(task, 0),
                            }
                        if old_status != "已完成待验收":
                            return 409, {"error": f"仅已完成待验收任务可执行验收（当前：{old_status}）", "code": "INVALID_TRANSITION"}
                        rec = {"action": "verify", "at": now, "by": "owner", "note": note, "attempt": task_attempt}
                        history.append(rec)
                        task["status"] = "已完成已验"
                        task["verification"] = {
                            "state": "passed",
                            "at": now,
                            "by": "owner",
                            "note": note,
                            "attempt": task_attempt,
                            "history": history[-20:],
                        }
                        task["blocker"] = None
                        task.pop("blocker_type", None)
                        task.pop("pending_approval", None)
                        task["pause_state"] = "none"
                        task["runtime_state"] = "done"
                        ev_type = "task.verified"

                    elif action == "reject":
                        if old_status not in ("已完成待验收", "运行中"):
                            return 409, {"error": f"当前状态 {old_status} 不支持打回", "code": "INVALID_TRANSITION"}
                        if not reason_tags and not note.strip():
                            return 400, {"error": "打回需至少选择一个原因标签或填写一句说明", "code": "MISSING_REASON"}
                        rejs = task.get("rejections") if isinstance(task.get("rejections"), list) else []
                        rejs.append(
                            {
                                "at": now,
                                "by": "owner",
                                "reason_tags": reason_tags,
                                "note": note.strip(),
                                "attempt": task_attempt,
                            }
                        )
                        task["rejections"] = rejs[-20:]
                        task["attempt"] = task_attempt + 1
                        task.update(status="已派单" if requeue else "已接单", runtime_state="unknown", runtime_updated_at=None)
                        task["blocker"] = None
                        task.pop("blocker_type", None)
                        task.pop("pending_approval", None)
                        task["pause_state"] = "none"
                        sub = task.get("submission") if isinstance(task.get("submission"), dict) else {}
                        sub["state"] = "rejected"
                        task["submission"] = sub
                        mr = task.get("muse_review") if isinstance(task.get("muse_review"), dict) else {}
                        mr["state"] = "rejected"
                        task["muse_review"] = mr
                        ver["state"] = "unverified"
                        ver["attempt"] = task["attempt"]
                        ver["history"] = history[-20:]
                        task["verification"] = ver
                        tag_txt = "、".join(reason_tags)
                        summary_msg = f"【已打回】{tag_txt}{(' · ' if tag_txt and note.strip() else '')}{note.strip()}"
                        task["summary"] = summary_msg
                        ev_type = "task.rejected"

                    else:  # reopen
                        if old_status != "已完成已验":
                            return 409, {"error": f"仅已完成已验任务可重开（当前：{old_status}）", "code": "INVALID_TRANSITION"}
                        if not history and ver.get("state") == "passed":
                            history.append(
                                {
                                    "action": "verify",
                                    "at": ver.get("at"),
                                    "by": ver.get("by") or "owner",
                                    "note": ver.get("note") or "",
                                    "attempt": ver.get("attempt") or task_attempt,
                                }
                            )
                        history.append({"action": "reopen", "at": now, "by": "owner", "note": note.strip(), "attempt": task_attempt})
                        task["attempt"] = task_attempt + 1
                        task["status"] = "已接单"
                        task["verification"] = {
                            "state": "reopened",
                            "at": now,
                            "by": "owner",
                            "note": note.strip(),
                            "attempt": task["attempt"],
                            "history": history[-20:],
                        }
                        task["submission"] = {
                            "state": "none",
                            "at": None,
                            "by": None,
                            "summary": "",
                            "artifacts": task.get("artifacts") if isinstance(task.get("artifacts"), list) else [],
                            "evidence_url": safe_evidence_url(task.get("evidence_url")),
                            "no_artifact_reason": "",
                            "attempt": task["attempt"],
                        }
                        task["muse_review"] = {
                            "state": "none",
                            "at": None,
                            "by": None,
                            "checked": [],
                            "unchecked": [],
                            "note": "",
                            "attempt": task["attempt"],
                        }
                        if note.strip() or reason_tags:
                            rejs = task.get("rejections") if isinstance(task.get("rejections"), list) else []
                            rejs.append(
                                {
                                    "at": now,
                                    "by": "owner",
                                    "reason_tags": reason_tags,
                                    "note": note.strip(),
                                    "attempt": task_attempt,
                                }
                            )
                            task["rejections"] = rejs[-20:]
                        task["pause_state"] = "none"
                        task["runtime_state"] = "unknown"
                        if note.strip():
                            task["summary"] = f"【已重开】{note.strip()}"
                        ev_type = "task.reopened"

                    task["revision"] = task_rev + 1
                    task["updated_at"] = _cst_now_str(now)
                    task["last_event_id"] = eid
                    new_root_rev = self._atomic_write_tasks(conn, root, old_raw_bytes=raw_bytes)

                    if ev_type in ("task.rejected", "task.reopened"):
                        self._enqueue_consumer(
                            conn,
                            eid,
                            ev_type,
                            task_id,
                            hidden,
                            {
                                "eventId": eid,
                                "eventType": ev_type,
                                "taskId": task_id,
                                "actor": "owner",
                                "source": "console-sso",
                                "reason_tags": reason_tags,
                                "note": note.strip(),
                                "attempt": task.get("attempt"),
                                "occurredAt": now,
                            },
                        )

                    self._append_audit(
                        event_id=eid,
                        task_id=task_id,
                        event_type=ev_type,
                        actor_role="owner",
                        source="console-sso",
                        from_status=old_status,
                        to_status=task["status"],
                        outcome="applied",
                        reason=",".join(reason_tags) or note.strip(),
                        revision=new_root_rev,
                        attempt=task.get("attempt"),
                        hidden=hidden,
                    )
                    return 200, {
                        "ok": True,
                        "revision": new_root_rev,
                        "task": _normalize_task(task, 0),
                    }

    def owner_approve(self, task_id, prompt_id, option_id, note="", expected_revision=None):
        prompt_id = str(prompt_id or "").strip()
        option_id = str(option_id or "").strip()
        note = _bounded_string(note, 400, redact=True) or ""
        if not prompt_id or not option_id:
            return 400, {"error": "prompt_id and option_id are required"}
        expected_rev, rev_err = _parse_expected_revision(expected_revision)
        if rev_err:
            return 400, {"error": rev_err}
        now = int(time.time())
        eid = f"apr_{task_id}_{now}_{uuid.uuid4().hex[:6]}"[:128]

        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    root, raw_bytes, load_err = self._load_tasks_for_write(conn, create_if_missing=False)
                    if load_err:
                        code, err_code, msg = load_err
                        return code, {"error": msg, "code": err_code}
                    task = self._find_task(root["tasks"], task_id) if root else None
                    if task is None:
                        return 404, {"error": "任务不存在", "code": "NOT_FOUND"}

                    hidden = is_hidden_task(task)
                    old_status = (_normalize_task(task, 0) or {}).get("status", "未知")
                    task_rev = task.get("revision") if isinstance(task.get("revision"), int) else 1

                    if expected_rev is not None and expected_rev != task_rev:
                        return 409, {
                            "error": "任务已被更新，请刷新后重试",
                            "code": "REVISION_CONFLICT",
                            "currentRevision": task_rev,
                        }

                    blk = task.get("blocker") if isinstance(task.get("blocker"), dict) else None
                    approval = blk.get("approval") if blk and isinstance(blk.get("approval"), dict) else None
                    if approval is None:
                        last_res = task.get("last_approval_resolved")
                        if isinstance(last_res, dict) and last_res.get("prompt_id") == prompt_id:
                            if last_res.get("option_id") == option_id:
                                return 200, {
                                    "ok": True,
                                    "idempotent": True,
                                    "revision": root.get("revision", 0),
                                    "task": _normalize_task(task, 0),
                                }
                            return 409, {"error": "该审批项已处理", "code": "ALREADY_RESOLVED"}
                        return 409, {"error": "当前无待审批项", "code": "NO_PENDING_APPROVAL"}
                    if approval.get("prompt_id") != prompt_id:
                        return 409, {"error": "审批 ID 不匹配，可能已更新", "code": "PROMPT_MISMATCH"}

                    resolved = approval.get("resolved")
                    if isinstance(resolved, dict):
                        if resolved.get("option_id") == option_id:
                            return 200, {
                                "ok": True,
                                "idempotent": True,
                                "revision": root.get("revision", 0),
                                "task": _normalize_task(task, 0),
                            }
                        return 409, {"error": "该审批项已处理", "code": "ALREADY_RESOLVED"}

                    if old_status != "卡点" or blk.get("type") != "waiting_approval":
                        return 409, {"error": "当前任务不在待审批状态", "code": "NO_PENDING_APPROVAL"}

                    expires_at = approval.get("expires_at")
                    if isinstance(expires_at, (int, float)) and now > expires_at:
                        return 409, {"error": "该审批项已过期", "code": "PROMPT_EXPIRED"}

                    matched_opt = None
                    for opt in approval.get("options") or []:
                        if isinstance(opt, dict) and str(opt.get("id")) == option_id:
                            matched_opt = opt
                            break
                    if matched_opt is None:
                        return 400, {"error": f"无效的审批选项: {option_id}", "code": "INVALID_OPTION"}

                    is_reject = matched_opt.get("style") == "danger" or option_id in ("reject", "deny", "cancel")
                    resolved_obj = {
                        "prompt_id": prompt_id,
                        "option_id": option_id,
                        "label": matched_opt.get("label", option_id),
                        "by": "owner",
                        "at": now,
                        "note": note,
                    }
                    approval["resolved"] = resolved_obj
                    task.pop("pending_approval", None)

                    cur_summary = str(task.get("summary") or "")
                    cur_summary = re.sub(r"^【待审批】", "", cur_summary).strip()
                    if is_reject:
                        task["status"] = "卡点"
                        task["blocker_type"] = "blocked"
                        blk["type"] = "blocked"
                        blk["message"] = f"审批已拒绝：{matched_opt.get('label', option_id)}" + (f" · {note}" if note else "")
                        task["summary"] = f"【已拒绝审批】{matched_opt.get('label', option_id)}" + (f" · {note}" if note else "")
                    else:
                        task["status"] = "已接单"
                        task["runtime_state"] = "unknown"
                        task["runtime_updated_at"] = None
                        task.pop("blocker_type", None)
                        task["last_approval_resolved"] = resolved_obj
                        task["blocker"] = None
                        approved_note = f"已批准：{matched_opt.get('label', option_id)}" + (f" · {note}" if note else "")
                        task["summary"] = f"{approved_note}" + (f"（{cur_summary}）" if cur_summary else "")

                    task["revision"] = task_rev + 1
                    task["updated_at"] = _cst_now_str(now)
                    task["last_event_id"] = eid
                    new_root_rev = self._atomic_write_tasks(conn, root, old_raw_bytes=raw_bytes)

                    cmd_payload = {
                        "prompt_id": prompt_id,
                        "option_id": option_id,
                        "label": matched_opt.get("label", option_id),
                        "approved": not is_reject,
                        "by": "owner",
                        "note": note,
                        "at": now,
                    }
                    self._enqueue_command_conn(
                        conn, "approval.resolved", task_id, task.get("sessionId"), cmd_payload, target="pc-bridge"
                    )
                    self._enqueue_consumer(
                        conn,
                        eid,
                        "approval.resolved",
                        task_id,
                        hidden,
                        {
                            "eventId": eid,
                            "eventType": "approval.resolved",
                            "taskId": task_id,
                            "actor": "owner",
                            "source": "console-sso",
                            "approval": cmd_payload,
                            "occurredAt": now,
                        },
                    )
                    self._append_audit(
                        event_id=eid,
                        task_id=task_id,
                        event_type="approval.resolved",
                        actor_role="owner",
                        source="console-sso",
                        from_status=old_status,
                        to_status=task["status"],
                        outcome="applied",
                        reason=f"{prompt_id}:{option_id}",
                        revision=new_root_rev,
                        attempt=task.get("attempt"),
                        hidden=hidden,
                    )
                    return 200, {
                        "ok": True,
                        "revision": new_root_rev,
                        "task": _normalize_task(task, 0),
                    }

    def owner_pause(self, task_id, action="pause", reason="", expected_revision=None):
        action = str(action or "pause").strip().lower()
        if action not in ("pause", "resume"):
            return 400, {"error": "action must be pause or resume"}
        expected_rev, rev_err = _parse_expected_revision(expected_revision)
        if rev_err:
            return 400, {"error": rev_err}
        reason = _bounded_string(reason, 300, redact=True) or ""
        now = int(time.time())
        eid = f"{action}_{task_id}_{now}_{uuid.uuid4().hex[:6]}"[:128]

        with self._tasks_lock():
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    root, raw_bytes, load_err = self._load_tasks_for_write(conn, create_if_missing=False)
                    if load_err:
                        code, err_code, msg = load_err
                        return code, {"error": msg, "code": err_code}
                    task = self._find_task(root["tasks"], task_id) if root else None
                    if task is None:
                        return 404, {"error": "任务不存在", "code": "NOT_FOUND"}

                    hidden = is_hidden_task(task)
                    old_status = (_normalize_task(task, 0) or {}).get("status", "未知")
                    task_rev = task.get("revision") if isinstance(task.get("revision"), int) else 1
                    cur_pause = str(task.get("pause_state") or "none").strip().lower()

                    if expected_rev is not None and expected_rev != task_rev:
                        return 409, {
                            "error": "任务已被更新，请刷新后重试",
                            "code": "REVISION_CONFLICT",
                            "currentRevision": task_rev,
                        }

                    if action == "pause":
                        if old_status in ("已完成已验", "已完成待验收", "待派"):
                            return 409, {"error": f"当前状态 {old_status} 不可暂停", "code": "INVALID_TRANSITION"}
                        task["pause_state"] = "pause_requested"
                        task["pause_requested_at"] = now
                        cmd_type = "task.pause"
                    else:
                        if cur_pause not in ("pause_requested", "paused"):
                            return 409, {"error": "当前任务未处于暂停态", "code": "INVALID_TRANSITION"}
                        task["pause_state"] = "none"
                        task["paused_at"] = None
                        blk = task.get("blocker") if isinstance(task.get("blocker"), dict) else {}
                        if old_status == "卡点" and blk.get("type") == "paused":
                            task["status"] = "已接单"
                            task["blocker"] = None
                            task.pop("blocker_type", None)
                            task["runtime_state"] = "unknown"
                            task["runtime_updated_at"] = None
                            cur_s = str(task.get("summary") or "")
                            if cur_s.startswith("【已暂停】"):
                                task["summary"] = cur_s[len("【已暂停】"):].strip()
                        cmd_type = "task.resume"

                    task["revision"] = task_rev + 1
                    task["updated_at"] = _cst_now_str(now)
                    task["last_event_id"] = eid
                    new_root_rev = self._atomic_write_tasks(conn, root, old_raw_bytes=raw_bytes)

                    payload = {"action": action, "reason": reason, "by": "owner", "at": now}
                    self._enqueue_command_conn(
                        conn, cmd_type, task_id, task.get("sessionId"), payload, target="pc-bridge"
                    )
                    self._enqueue_consumer(
                        conn,
                        eid,
                        cmd_type,
                        task_id,
                        hidden,
                        {
                            "eventId": eid,
                            "eventType": cmd_type,
                            "taskId": task_id,
                            "actor": "owner",
                            "source": "console-sso",
                            "reason": reason,
                            "occurredAt": now,
                        },
                    )
                    self._append_audit(
                        event_id=eid,
                        task_id=task_id,
                        event_type=cmd_type,
                        actor_role="owner",
                        source="console-sso",
                        from_status=old_status,
                        to_status=task["status"],
                        outcome="applied",
                        reason=reason,
                        revision=new_root_rev,
                        attempt=task.get("attempt"),
                        hidden=hidden,
                    )
                    return 200, {
                        "ok": True,
                        "revision": new_root_rev,
                        "task": _normalize_task(task, 0),
                    }

    # ---------------- Backup List & Rollback ----------------

    def list_backups(self):
        if not os.path.isdir(self.backups_dir):
            return []
        items = []
        for name in os.listdir(self.backups_dir):
            if name.startswith("tasks.json.") and name.endswith(".bak"):
                full = os.path.join(self.backups_dir, name)
                if os.path.isfile(full):
                    st = os.stat(full)
                    items.append({"name": name, "size": st.st_size, "mtime": int(st.st_mtime)})
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items

    def rollback_backup(self, name):
        if not name or "/" in name or "\\" in name or ".." in name:
            return 400, {"error": "invalid backup filename"}
        target = os.path.realpath(os.path.join(self.backups_dir, name))
        base = os.path.realpath(self.backups_dir)
        if not target.startswith(base + os.sep) or not os.path.isfile(target):
            return 404, {"error": "backup not found"}
        with self._tasks_lock():
            with open(target, "rb") as fh:
                raw = fh.read()
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict) or not isinstance(parsed.get("tasks"), list):
                return 400, {"error": "backup file is not valid tasks.json"}
            with contextlib.closing(self._connect_db()) as conn:
                with conn:
                    old_bytes = None
                    if os.path.exists(self.tasks_file):
                        try:
                            with open(self.tasks_file, "rb") as old_fh:
                                old_bytes = old_fh.read()
                        except OSError:
                            pass
                    new_rev = self._atomic_write_tasks(conn, parsed, old_raw_bytes=old_bytes)
                    self._append_audit(
                        event_id=f"rb_{int(time.time())}",
                        task_id=None,
                        event_type="tasks.rollback",
                        actor_role="operator",
                        source="taskctl",
                        outcome="applied",
                        reason=f"restored from {name}",
                        revision=new_rev,
                    )
                    return 200, {"ok": True, "restored": name, "revision": new_rev}
