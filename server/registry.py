#!/usr/bin/env python3
"""Concerto Ensemble SQLite Registry — agents, invites, channels/messages, inbox, settings.

Stdlib only. Stored in $CONSOLE_DATA_DIR/concerto.db (0600, WAL mode).
Never modifies tasks.json schema or /etc/concerto-console tokens.
"""
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlparse

from task_engine import redact_text

ALL_SCOPES = (
    "tasks:read",
    "tasks:claim",
    "tasks:progress",
    "tasks:complete",
    "chat:read",
    "chat:post",
)
VALID_SCOPES = set(ALL_SCOPES)
VALID_MEMORY_MODES = ("none", "persona", "project")
VALID_WAKE_METHODS = ("poll", "webhook", "cdp")
VALID_STATUSES = ("pending", "active", "disabled")
VALID_INBOX_KINDS = ("mention", "assign", "review", "callback")

_NAME_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff _.-]{1,32}$")
_RESERVED_NAMES = {"all", "owner", "system", "everyone", "here"}
_DEFAULT_WAKE_RULES = {"on_submit": [], "max_hop": 1}


def _sha256_hex(text):
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def validate_agent_name(name):
    if not isinstance(name, str):
        return None, "name 必须为字符串"
    cleaned = name.strip()
    if not _NAME_RE.fullmatch(cleaned):
        return None, "name 仅允许 1-32 位中英文、数字、空格、_ . -"
    if cleaned.lower() in _RESERVED_NAMES:
        return None, f"name '{cleaned}' 为系统保留名称"
    return cleaned, None


def validate_wake_url(raw_url):
    if not raw_url:
        return "", None
    if not isinstance(raw_url, str):
        return None, "wake_url 必须为字符串"
    url = raw_url.strip()
    if not url:
        return "", None
    if len(url) > 512:
        return None, "wake_url 过长"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return url, None
    if parsed.scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return url, None
    return None, "wake_url 仅允许 https:// 公网地址或本机 http://127.0.0.1|localhost|[::1]"


def _normalize_capabilities(raw):
    if not isinstance(raw, list):
        return []
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        s = item.strip()[:40]
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
        if len(out) >= 16:
            break
    return out


def _normalize_scopes(raw):
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        s = str(item).strip()
        if s in VALID_SCOPES and s not in out:
            out.append(s)
    return out


class Registry:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.db_path = os.path.join(data_dir, "concerto.db")
        self._write_lock = threading.RLock()
        self._init_db()

    def _connect(self):
        os.makedirs(self.data_dir, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _chmod_db(self):
        for suffix in ("", "-wal", "-shm"):
            p = self.db_path + suffix
            if os.path.exists(p):
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass

    def _init_db(self):
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS agents (
                            id TEXT PRIMARY KEY,
                            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                            kind TEXT NOT NULL DEFAULT 'generic',
                            description TEXT NOT NULL DEFAULT '',
                            avatar TEXT NOT NULL DEFAULT '',
                            role TEXT NOT NULL DEFAULT '',
                            capabilities TEXT NOT NULL DEFAULT '[]',
                            scopes TEXT NOT NULL DEFAULT '[]',
                            memory_mode TEXT NOT NULL DEFAULT 'none',
                            persona TEXT NOT NULL DEFAULT '',
                            wake_method TEXT NOT NULL DEFAULT 'poll',
                            wake_url TEXT NOT NULL DEFAULT '',
                            status TEXT NOT NULL DEFAULT 'pending',
                            token_hash TEXT NOT NULL,
                            token_prefix TEXT NOT NULL,
                            created_at INTEGER NOT NULL,
                            approved_at INTEGER,
                            last_seen_at INTEGER,
                            invite_label TEXT NOT NULL DEFAULT ''
                        );

                        CREATE TABLE IF NOT EXISTS invites (
                            token_hash TEXT PRIMARY KEY,
                            token_id TEXT NOT NULL UNIQUE,
                            label TEXT NOT NULL DEFAULT '',
                            preset_kind TEXT NOT NULL DEFAULT 'generic',
                            created_at INTEGER NOT NULL,
                            expires_at INTEGER NOT NULL,
                            used_at INTEGER,
                            used_by TEXT,
                            revoked INTEGER NOT NULL DEFAULT 0
                        );

                        CREATE TABLE IF NOT EXISTS messages (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            channel TEXT NOT NULL,
                            author_kind TEXT NOT NULL,
                            author_id TEXT NOT NULL,
                            author_name TEXT NOT NULL DEFAULT '',
                            body TEXT NOT NULL,
                            mentions TEXT NOT NULL DEFAULT '[]',
                            task_id TEXT,
                            meta TEXT NOT NULL DEFAULT '{}',
                            created_at INTEGER NOT NULL
                        );
                        CREATE INDEX IF NOT EXISTS idx_messages_channel_id
                            ON messages(channel, id);

                        CREATE TABLE IF NOT EXISTS inbox (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            agent_id TEXT NOT NULL,
                            kind TEXT NOT NULL,
                            channel TEXT NOT NULL,
                            task_id TEXT,
                            message_id INTEGER,
                            prompt TEXT NOT NULL,
                            hop INTEGER NOT NULL DEFAULT 0,
                            created_at INTEGER NOT NULL,
                            delivered_at INTEGER,
                            acked_at INTEGER
                        );
                        CREATE INDEX IF NOT EXISTS idx_inbox_agent_ack
                            ON inbox(agent_id, acked_at, id);

                        CREATE TABLE IF NOT EXISTS settings (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        );
                        """
                    )
                    conn.execute(
                        "INSERT OR IGNORE INTO settings (key, value) VALUES ('project_brief', '')"
                    )
                    conn.execute(
                        "INSERT OR IGNORE INTO settings (key, value) VALUES ('wake_rules', ?)",
                        (json.dumps(_DEFAULT_WAKE_RULES, ensure_ascii=False),),
                    )
            self._chmod_db()

    @staticmethod
    def _row_to_agent(row):
        if row is None:
            return None
        def _jload(val, default):
            try:
                return json.loads(val) if val else default
            except Exception:
                return default
        return {
            "id": row["id"],
            "name": row["name"],
            "kind": row["kind"],
            "description": row["description"],
            "avatar": row["avatar"],
            "role": row["role"],
            "capabilities": _jload(row["capabilities"], []),
            "scopes": _jload(row["scopes"], []),
            "memory_mode": row["memory_mode"],
            "persona": row["persona"],
            "wake_method": row["wake_method"],
            "wake_url": row["wake_url"],
            "status": row["status"],
            "created_at": row["created_at"],
            "approved_at": row["approved_at"],
            "last_seen_at": row["last_seen_at"],
            "invite_label": row["invite_label"],
        }

    @staticmethod
    def _row_to_invite(row, now=None):
        if row is None:
            return None
        now = int(time.time()) if now is None else now
        if row["revoked"]:
            state = "revoked"
        elif row["used_at"]:
            state = "used"
        elif row["expires_at"] <= now:
            state = "expired"
        else:
            state = "active"
        return {
            "token_id": row["token_id"],
            "label": row["label"],
            "preset_kind": row["preset_kind"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "used_at": row["used_at"],
            "used_by": row["used_by"],
            "revoked": bool(row["revoked"]),
            "state": state,
        }

    @staticmethod
    def _row_to_message(row):
        if row is None:
            return None
        try:
            mentions = json.loads(row["mentions"] or "[]")
        except Exception:
            mentions = []
        try:
            meta = json.loads(row["meta"] or "{}")
        except Exception:
            meta = {}
        return {
            "id": row["id"],
            "channel": row["channel"],
            "author_kind": row["author_kind"],
            "author_id": row["author_id"],
            "author_name": row["author_name"] or row["author_id"],
            "body": row["body"],
            "mentions": mentions,
            "task_id": row["task_id"],
            "meta": meta,
            "created_at": row["created_at"],
        }

    @staticmethod
    def _row_to_inbox(row):
        if row is None:
            return None
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "kind": row["kind"],
            "channel": row["channel"],
            "task_id": row["task_id"],
            "message_id": row["message_id"],
            "prompt": row["prompt"],
            "hop": row["hop"],
            "created_at": row["created_at"],
            "delivered_at": row["delivered_at"],
            "acked_at": row["acked_at"],
        }

    # ---------------- Invites ----------------

    def create_invite(self, label="", preset_kind="generic", ttl_hours=24):
        now = int(time.time())
        try:
            ttl = float(ttl_hours)
        except (TypeError, ValueError):
            ttl = 24.0
        ttl = max(0.01, min(ttl, 24.0 * 30))
        expires_at = now + int(ttl * 3600)
        raw_token = secrets.token_urlsafe(32)
        th = _sha256_hex(raw_token)
        token_id = th[:12]
        clean_label = str(label or "").strip()[:80]
        clean_preset = str(preset_kind or "generic").strip()[:40] or "generic"
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO invites (token_hash, token_id, label, preset_kind, created_at, expires_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (th, token_id, clean_label, clean_preset, now, expires_at),
                    )
            self._chmod_db()
        return {
            "token": raw_token,
            "token_id": token_id,
            "label": clean_label,
            "preset_kind": clean_preset,
            "created_at": now,
            "expires_at": expires_at,
        }

    def peek_invite(self, raw_token):
        if not raw_token or not isinstance(raw_token, str):
            return None, "INVALID_INVITE"
        th = _sha256_hex(raw_token.strip())
        now = int(time.time())
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM invites WHERE token_hash = ?", (th,)
            ).fetchone()
        if row is None:
            return None, "INVITE_NOT_FOUND"
        if row["revoked"]:
            return None, "INVITE_REVOKED"
        if row["used_at"]:
            return None, "INVITE_USED"
        if row["expires_at"] <= now:
            return None, "INVITE_EXPIRED"
        return self._row_to_invite(row, now=now), None

    def list_invites(self, limit=100):
        now = int(time.time())
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM invites ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
        return [self._row_to_invite(r, now=now) for r in rows]

    def revoke_invite(self, token_id):
        tid = str(token_id or "").strip()
        if not tid:
            return False
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    cur = conn.execute(
                        "UPDATE invites SET revoked = 1 WHERE token_id = ? AND used_at IS NULL",
                        (tid,),
                    )
                    return cur.rowcount > 0

    # ---------------- Agents ----------------

    def register_agent(
        self,
        raw_invite,
        name,
        kind="generic",
        description="",
        capabilities=None,
        wake_url="",
    ):
        clean_name, name_err = validate_agent_name(name)
        if name_err:
            return None, None, (400, "INVALID_NAME", name_err)
        clean_url, url_err = validate_wake_url(wake_url)
        if url_err:
            return None, None, (400, "INVALID_WAKE_URL", url_err)
        if not raw_invite or not isinstance(raw_invite, str):
            return None, None, (410, "INVALID_INVITE", "邀请链接无效或缺失")

        th = _sha256_hex(raw_invite.strip())
        now = int(time.time())
        agent_id = "ag_" + secrets.token_hex(4)
        raw_token = f"cct_{agent_id}_{secrets.token_urlsafe(32)}"
        agent_token_hash = _sha256_hex(raw_token)
        token_prefix = raw_token[:16] + "..."
        clean_kind = str(kind or "generic").strip()[:40] or "generic"
        clean_desc = redact_text(str(description or "").strip()[:400])
        caps = _normalize_capabilities(capabilities or [])
        wake_method = "webhook" if clean_url else "poll"

        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    inv = conn.execute(
                        "SELECT * FROM invites WHERE token_hash = ?", (th,)
                    ).fetchone()
                    if inv is None:
                        return None, None, (410, "INVITE_NOT_FOUND", "邀请链接无效")
                    if inv["revoked"]:
                        return None, None, (410, "INVITE_REVOKED", "邀请链接已被撤销")
                    if inv["used_at"]:
                        return None, None, (410, "INVITE_USED", "邀请链接已被使用")
                    if inv["expires_at"] <= now:
                        return None, None, (410, "INVITE_EXPIRED", "邀请链接已过期")

                    dup = conn.execute(
                        "SELECT id FROM agents WHERE name = ? COLLATE NOCASE", (clean_name,)
                    ).fetchone()
                    if dup is not None:
                        return None, None, (409, "NAME_EXISTS", f"成员名 '{clean_name}' 已存在")

                    conn.execute(
                        """
                        INSERT INTO agents (
                            id, name, kind, description, avatar, role,
                            capabilities, scopes, memory_mode, persona,
                            wake_method, wake_url, status,
                            token_hash, token_prefix, created_at, invite_label
                        ) VALUES (?, ?, ?, ?, '', '', ?, '[]', 'none', '', ?, ?, 'pending', ?, ?, ?, ?)
                        """,
                        (
                            agent_id,
                            clean_name,
                            clean_kind,
                            clean_desc,
                            json.dumps(caps, ensure_ascii=False),
                            wake_method,
                            clean_url,
                            agent_token_hash,
                            token_prefix,
                            now,
                            inv["label"] or "",
                        ),
                    )
                    conn.execute(
                        "UPDATE invites SET used_at = ?, used_by = ? WHERE token_hash = ?",
                        (now, agent_id, th),
                    )
                    row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            self._chmod_db()
        return self._row_to_agent(row), raw_token, None

    def auth_agent(self, raw_token):
        if not raw_token or not isinstance(raw_token, str):
            return None
        tok = raw_token.strip()
        if not tok.startswith("cct_") or len(tok) < 20:
            return None
        th = _sha256_hex(tok)
        now = int(time.time())
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM agents WHERE token_hash = ?", (th,)
            ).fetchone()
            if row is None:
                return None
            if not hmac.compare_digest(row["token_hash"], th):
                return None
            if row["status"] == "disabled":
                return None
            if not row["last_seen_at"] or now - row["last_seen_at"] >= 10:
                with self._write_lock:
                    with conn:
                        conn.execute(
                            "UPDATE agents SET last_seen_at = ? WHERE id = ?",
                            (now, row["id"]),
                        )
            agent = self._row_to_agent(row)
            agent["last_seen_at"] = now
            return agent

    def list_agents(self):
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM agents
                ORDER BY
                    CASE status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 ELSE 2 END,
                    created_at DESC
                """
            ).fetchall()
        return [self._row_to_agent(r) for r in rows]

    def get_agent(self, agent_id):
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM agents WHERE id = ?", (str(agent_id),)
            ).fetchone()
        return self._row_to_agent(row)

    def get_agent_by_name(self, name):
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM agents WHERE name = ? COLLATE NOCASE",
                (str(name or "").strip(),),
            ).fetchone()
        return self._row_to_agent(row)

    def resolve_agent(self, ident):
        ident_s = str(ident or "").strip()
        if not ident_s:
            return None
        ag = self.get_agent(ident_s)
        if ag is not None:
            return ag
        return self.get_agent_by_name(ident_s)

    def update_agent(self, agent_id, **fields):
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    row = conn.execute(
                        "SELECT * FROM agents WHERE id = ?", (agent_id,)
                    ).fetchone()
                    if row is None:
                        return None, (404, "AGENT_NOT_FOUND", "成员不存在")

                    updates = {}
                    if "name" in fields and fields["name"] is not None:
                        clean_name, err = validate_agent_name(fields["name"])
                        if err:
                            return None, (400, "INVALID_NAME", err)
                        dup = conn.execute(
                            "SELECT id FROM agents WHERE name = ? COLLATE NOCASE AND id != ?",
                            (clean_name, agent_id),
                        ).fetchone()
                        if dup is not None:
                            return None, (409, "NAME_EXISTS", f"成员名 '{clean_name}' 已被占用")
                        updates["name"] = clean_name
                    if "kind" in fields and fields["kind"] is not None:
                        updates["kind"] = str(fields["kind"]).strip()[:40] or "generic"
                    if "description" in fields and fields["description"] is not None:
                        updates["description"] = redact_text(str(fields["description"]).strip()[:400])
                    if "avatar" in fields and fields["avatar"] is not None:
                        av = str(fields["avatar"]).strip()[:300]
                        if av and not (av.startswith("/") or av.startswith("https://")):
                            return None, (400, "INVALID_AVATAR", "avatar 须为站内路径或 https URL")
                        updates["avatar"] = av
                    if "role" in fields and fields["role"] is not None:
                        updates["role"] = str(fields["role"]).strip()[:60]
                    if "capabilities" in fields and fields["capabilities"] is not None:
                        updates["capabilities"] = json.dumps(
                            _normalize_capabilities(fields["capabilities"]), ensure_ascii=False
                        )
                    if "scopes" in fields and fields["scopes"] is not None:
                        updates["scopes"] = json.dumps(
                            _normalize_scopes(fields["scopes"]), ensure_ascii=False
                        )
                    if "memory_mode" in fields and fields["memory_mode"] is not None:
                        mm = str(fields["memory_mode"]).strip()
                        if mm not in VALID_MEMORY_MODES:
                            return None, (400, "INVALID_MEMORY_MODE", f"memory_mode 仅允许 {VALID_MEMORY_MODES}")
                        updates["memory_mode"] = mm
                    if "persona" in fields and fields["persona"] is not None:
                        updates["persona"] = redact_text(str(fields["persona"]).strip()[:4000])
                    if "wake_method" in fields and fields["wake_method"] is not None:
                        wm = str(fields["wake_method"]).strip()
                        if wm not in VALID_WAKE_METHODS:
                            return None, (400, "INVALID_WAKE_METHOD", f"wake_method 仅允许 {VALID_WAKE_METHODS}")
                        updates["wake_method"] = wm
                    if "wake_url" in fields and fields["wake_url"] is not None:
                        clean_url, uerr = validate_wake_url(fields["wake_url"])
                        if uerr:
                            return None, (400, "INVALID_WAKE_URL", uerr)
                        updates["wake_url"] = clean_url
                    if "status" in fields and fields["status"] is not None:
                        st = str(fields["status"]).strip()
                        if st not in VALID_STATUSES:
                            return None, (400, "INVALID_STATUS", f"status 仅允许 {VALID_STATUSES}")
                        updates["status"] = st
                        if st == "active" and not row["approved_at"]:
                            updates["approved_at"] = int(time.time())

                    if updates:
                        cols = ", ".join(f"{k} = ?" for k in updates)
                        vals = list(updates.values()) + [agent_id]
                        conn.execute(f"UPDATE agents SET {cols} WHERE id = ?", vals)
                    updated = conn.execute(
                        "SELECT * FROM agents WHERE id = ?", (agent_id,)
                    ).fetchone()
        return self._row_to_agent(updated), None

    def approve_agent(self, agent_id, **overrides):
        cur = self.get_agent(agent_id)
        if cur is None:
            return None, (404, "AGENT_NOT_FOUND", "成员不存在")
        fields = dict(overrides)
        fields["status"] = "active"
        if "scopes" not in fields or fields["scopes"] is None:
            if not cur.get("scopes"):
                fields["scopes"] = list(ALL_SCOPES)
        return self.update_agent(agent_id, **fields)

    def disable_agent(self, agent_id):
        return self.update_agent(agent_id, status="disabled")

    def rotate_token(self, agent_id):
        raw_token = f"cct_{agent_id}_{secrets.token_urlsafe(32)}"
        th = _sha256_hex(raw_token)
        prefix = raw_token[:16] + "..."
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    cur = conn.execute(
                        "UPDATE agents SET token_hash = ?, token_prefix = ? WHERE id = ?",
                        (th, prefix, agent_id),
                    )
                    if cur.rowcount == 0:
                        return None, None, (404, "AGENT_NOT_FOUND", "成员不存在")
                    row = conn.execute(
                        "SELECT * FROM agents WHERE id = ?", (agent_id,)
                    ).fetchone()
        return self._row_to_agent(row), raw_token, None

    # ---------------- Messages & Channels ----------------

    def post_message(
        self,
        channel,
        author_kind,
        author_id,
        author_name,
        body,
        mentions=None,
        task_id=None,
        meta=None,
    ):
        ch = str(channel or "lobby").strip()[:140] or "lobby"
        if task_id is None and ch.startswith("task:"):
            task_id = ch[5:].strip() or None
        clean_body = redact_text(str(body or "").strip()[:8000])
        if not clean_body:
            return None, (400, "EMPTY_BODY", "消息内容不能为空")
        now = int(time.time())
        mentions_json = json.dumps(list(mentions or []), ensure_ascii=False)
        meta_json = json.dumps(meta or {}, ensure_ascii=False)
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    cur = conn.execute(
                        """
                        INSERT INTO messages (
                            channel, author_kind, author_id, author_name,
                            body, mentions, task_id, meta, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ch,
                            str(author_kind),
                            str(author_id),
                            str(author_name or author_id)[:60],
                            clean_body,
                            mentions_json,
                            task_id,
                            meta_json,
                            now,
                        ),
                    )
                    row = conn.execute(
                        "SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)
                    ).fetchone()
        return self._row_to_message(row), None

    def list_messages(self, channel="lobby", since_id=0, limit=100):
        ch = str(channel or "lobby").strip() or "lobby"
        try:
            sid = max(0, int(since_id or 0))
        except (TypeError, ValueError):
            sid = 0
        try:
            lim = max(1, min(int(limit or 100), 200))
        except (TypeError, ValueError):
            lim = 100
        with contextlib.closing(self._connect()) as conn:
            if sid > 0:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE channel = ? AND id > ? ORDER BY id ASC LIMIT ?",
                    (ch, sid, lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM (
                        SELECT * FROM messages WHERE channel = ? ORDER BY id DESC LIMIT ?
                    ) sub ORDER BY id ASC
                    """,
                    (ch, lim),
                ).fetchall()
        return [self._row_to_message(r) for r in rows]

    def list_channels(self, tasks_list=None):
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT channel, COUNT(*) AS cnt, MAX(created_at) AS last_at, MAX(id) AS last_id
                FROM messages
                GROUP BY channel
                """
            ).fetchall()
        stats = {r["channel"]: dict(r) for r in rows}
        task_map = {}
        for t in tasks_list or []:
            tid = str(t.get("id") or "").strip()
            if tid and not t.get("hidden"):
                task_map[f"task:{tid}"] = t

        lobby_st = stats.get("lobby", {})
        channels = [
            {
                "channel": "lobby",
                "kind": "lobby",
                "title": "合奏大厅",
                "task_id": None,
                "status": None,
                "assignee": None,
                "message_count": lobby_st.get("cnt", 0),
                "last_message_at": lobby_st.get("last_at") or 0,
                "last_message_id": lobby_st.get("last_id") or 0,
            }
        ]

        seen = {"lobby"}
        task_entries = []
        for ch_name in set(stats.keys()) | set(task_map.keys()):
            if ch_name in seen or not ch_name.startswith("task:"):
                continue
            seen.add(ch_name)
            tid = ch_name[5:]
            st = stats.get(ch_name, {})
            t = task_map.get(ch_name) or {}
            task_entries.append(
                {
                    "channel": ch_name,
                    "kind": "task",
                    "title": t.get("title") or tid,
                    "task_id": tid,
                    "status": t.get("status") or "",
                    "assignee": t.get("assignee") or "",
                    "message_count": st.get("cnt", 0),
                    "last_message_at": st.get("last_at") or 0,
                    "last_message_id": st.get("last_id") or 0,
                }
            )
        task_entries.sort(key=lambda x: (-(x["last_message_at"] or 0), x["channel"]))
        channels.extend(task_entries)
        return channels

    # ---------------- Inbox ----------------

    def enqueue_inbox(
        self,
        agent_id,
        kind,
        channel,
        prompt,
        task_id=None,
        message_id=None,
        hop=0,
    ):
        k = kind if kind in VALID_INBOX_KINDS else "mention"
        now = int(time.time())
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    cur = conn.execute(
                        """
                        INSERT INTO inbox (
                            agent_id, kind, channel, task_id, message_id,
                            prompt, hop, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(agent_id),
                            k,
                            str(channel or "lobby"),
                            task_id,
                            message_id,
                            str(prompt or "")[:16000],
                            max(0, int(hop or 0)),
                            now,
                        ),
                    )
                    row = conn.execute(
                        "SELECT * FROM inbox WHERE id = ?", (cur.lastrowid,)
                    ).fetchone()
        return self._row_to_inbox(row)

    def recent_messages(self):
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT author_id, body, created_at FROM messages WHERE id IN (
                    SELECT MAX(id) FROM messages WHERE author_kind = 'agent' GROUP BY author_id
                )
            """).fetchall()
        return {row["author_id"]: dict(row) for row in rows}

    def latest_triggers(self):
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT id, agent_id, kind, created_at, delivered_at, acked_at
                FROM inbox WHERE id IN (SELECT MAX(id) FROM inbox GROUP BY agent_id)
            """).fetchall()
        return {r["agent_id"]: dict(r) for r in rows}

    def pull_inbox(self, agent_id, limit=10):
        lim = max(1, min(int(limit or 10), 50))
        now = int(time.time())
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    rows = conn.execute(
                        """
                        SELECT * FROM inbox
                        WHERE agent_id = ? AND acked_at IS NULL
                        ORDER BY id ASC
                        LIMIT ?
                        """,
                        (str(agent_id), lim),
                    ).fetchall()
                    ids = [r["id"] for r in rows]
                    if ids:
                        placeholders = ",".join("?" for _ in ids)
                        conn.execute(
                            f"UPDATE inbox SET delivered_at = COALESCE(delivered_at, ?) WHERE id IN ({placeholders})",
                            [now] + ids,
                        )
        items = []
        for r in rows:
            item = self._row_to_inbox(r)
            if item["delivered_at"] is None:
                item["delivered_at"] = now
            items.append(item)
        return items

    def get_inbox_item(self, item_id, agent_id=None):
        try:
            iid = int(item_id)
        except (TypeError, ValueError):
            return None
        with contextlib.closing(self._connect()) as conn:
            if agent_id:
                row = conn.execute(
                    "SELECT * FROM inbox WHERE id = ? AND agent_id = ?",
                    (iid, str(agent_id)),
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM inbox WHERE id = ?", (iid,)).fetchone()
        return self._row_to_inbox(row)

    def ack_inbox(self, agent_id, ids):
        clean_ids = []
        for x in ids or []:
            try:
                clean_ids.append(int(x))
            except (TypeError, ValueError):
                continue
        if not clean_ids:
            return 0
        now = int(time.time())
        placeholders = ",".join("?" for _ in clean_ids)
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    cur = conn.execute(
                        f"""
                        UPDATE inbox SET acked_at = ?
                        WHERE agent_id = ? AND id IN ({placeholders}) AND acked_at IS NULL
                        """,
                        [now, str(agent_id)] + clean_ids,
                    )
                    return cur.rowcount

    # ---------------- Settings ----------------

    def get_setting(self, key, default=None):
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (str(key),)
            ).fetchone()
        return row["value"] if row is not None else default

    def set_setting(self, key, value):
        with self._write_lock:
            with contextlib.closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO settings (key, value) VALUES (?, ?)
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value
                        """,
                        (str(key), str(value)),
                    )
        return str(value)

    def get_wake_rules(self):
        raw = self.get_setting("wake_rules", "")
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            parsed = {}
        on_submit = parsed.get("on_submit")
        if not isinstance(on_submit, list):
            on_submit = list(_DEFAULT_WAKE_RULES["on_submit"])
        try:
            max_hop = max(1, min(int(parsed.get("max_hop", 3)), 10))
        except (TypeError, ValueError):
            max_hop = 3
        return {"on_submit": [str(x) for x in on_submit], "max_hop": max_hop}
