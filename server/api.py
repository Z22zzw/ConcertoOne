#!/usr/bin/env python3
"""Concerto Console unified backend API — stdlib only, binds 127.0.0.1, gated by nginx SSO.

Endpoints:
  GET    /healthz
  GET    /api/status            -> {generated_at, user, traffic, nodes, agents, localagent, services, system, counts}
  GET    /api/tasks             -> {available, source, revision, updated_at, file_mtime, tasks, total, counts}
  POST   /api/tasks             -> dispatch task (Muse token or Owner SSO)
  POST   /api/tasks/<id>/verify -> verify / reject / reopen (Owner SSO only)
  POST   /api/tasks/<id>/approve-> resolve waiting_approval prompt (Owner SSO only)
  POST   /api/tasks/<id>/pause  -> request pause / resume (Owner SSO only)
  GET    /api/notes             -> {notes, total, tags}
  POST   /api/notes             -> {note}
  PATCH  /api/notes/<id>        -> {note}
  DELETE /api/notes/<id>        -> {deleted}
  GET    /api/files             -> {root, path, parent, entries, disk}
  GET    /api/files/download    -> file stream (attachment by default, safe inline preview)
  POST   /api/files/upload      -> streaming binary upload to /srv/share
  POST   /api/files/mkdir       -> create directory under /srv/share
  DELETE /api/files             -> delete file or empty directory under /srv/share
  POST   /api/events            -> unified task event ingestion (alias: /api/localagent/event)
  GET    /api/events            -> poll consumer queue with claim/lease (alias: /api/localagent/events)
  POST   /api/events/ack        -> acknowledge queued events (alias: /api/localagent/events/ack)
  POST   /api/localagent/heartbeat   -> PC bridge heartbeat + pending_commands delivery
  GET/POST /api/logout          -> clear sso cookie & redirect to /sso/login

All system/network/agent probes are live; anything unprobeable is null/unknown, never invented.
"""
import base64
import hashlib
import hmac
import ipaddress
import calendar
from collections import deque
import contextlib
import fcntl
import json
import mimetypes
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse
import urllib.error
import urllib.request

_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)

from bus import EventBus
from marketplace import MarketplaceStore
from ensemble import EnsembleOrchestrator
from registry import Registry
from task_engine import TaskEngine, EVENT_TYPE_ALIASES, ACTIVITY_TTL, _parse_ts
from activity import can_chat, is_muse, one_line, roster, save_report
from quota import get_quota, read_secret, report_official
from opsbridge_bridge import get_opsbridge
import chat_media

PORT = int(os.environ.get("CONSOLE_PORT", "18110"))
CONCERTO_PUBLIC_URL = os.environ.get("CONCERTO_PUBLIC_URL", "https://console.example.com:8443").rstrip("/")
MAX_AVATAR_BYTES = 1_048_576
MAX_SSE_CONNS = 20
_JOIN_TEMPLATE_PATH = os.path.join(_SERVER_DIR, "templates", "join.md")
_RUNNER_SCRIPT_PATH = os.path.join(_SERVER_DIR, "connectors", "concerto_agent.py")
_CST_TZ = timezone(timedelta(hours=8))
QUOTA_BYTES = 2_000_000_000_000  # 2 TB plan quota (decimal)
DATA_DIR = os.environ.get("CONSOLE_DATA_DIR", "/var/lib/concerto-console")
NOTES_DB = os.path.join(DATA_DIR, "notes.db")
TASKS_FILE = os.environ.get("CONSOLE_TASKS_FILE", os.path.join(DATA_DIR, "tasks.json"))
EVENTS_DB = os.environ.get("CONSOLE_EVENTS_DB", os.path.join(DATA_DIR, "events.db"))
TASK_AUDIT_LOG = os.environ.get("CONSOLE_TASK_AUDIT_LOG", os.path.join(DATA_DIR, "task-events.jsonl"))
LOCALAGENT_STATE_FILE = os.path.join(DATA_DIR, "localagent-state.json")
SHARE_ROOT = os.path.realpath(os.environ.get("CONSOLE_SHARE_ROOT", "/srv/share"))
AGENTS_FILE = os.environ.get("CONSOLE_AGENTS_FILE", "/var/lib/office/agents.json")
LOCALAGENT_FILE = os.environ.get(
    "CONSOLE_LOCALAGENT_FILE", os.path.join(DATA_DIR, "localagent-local.json"))
LOCALAGENT_EVENTS_FILE = os.environ.get(
    "CONSOLE_LOCALAGENT_EVENTS_FILE", os.path.join(DATA_DIR, "localagent-events.json"))
# Local LocalAgent heartbeat: PC bridge pushes status here (container probe retired
# 2026-12-26). Token lives only in this root/dsh-readable file on the VPS and
# on Owner's PC; never in git/chat/frontend.
LOCALAGENT_HEARTBEAT_TOKEN_FILE = os.environ.get(
    "CONSOLE_WORKER_TOKEN_FILE",
    os.environ.get("CONSOLE_LOCALAGENT_TOKEN_FILE", "/etc/concerto-console/localagent-heartbeat.token"),
)
MUSE_TOKEN_FILE = os.environ.get(
    "CONSOLE_MUSE_TOKEN_FILE", "/etc/concerto-console/muse.token"
)
# sing-box Clash API endpoints (secret loaded at runtime from CLASH_ENV_FILE; never committed)
CLASH_ENV_FILE = os.environ.get("CLASH_ENV_FILE", "/etc/concerto-clash.env")
CLASH_TOKYO_URL = os.environ.get("CLASH_TOKYO_URL", "http://127.0.0.1:9090").rstrip("/")
CLASH_HK_URL = os.environ.get("CLASH_HK_URL", "http://127.0.0.1:19091").rstrip("/")
CLASH_KNOWN_DEVICES_FILE = os.environ.get(
    "CLASH_KNOWN_DEVICES_FILE", os.path.join(DATA_DIR, "clash-known-devices.json")
)
CLASH_TIMEOUT_SEC = float(os.environ.get("CLASH_TIMEOUT_SEC", "2.5"))
CLASH_CACHE_TTL_SEC = float(os.environ.get("CLASH_CACHE_TTL_SEC", "3.0"))
CLASH_FORCE_MIN_INTERVAL_SEC = 1.0
_CLASH_DEFAULT_KNOWN = (
    ("dev-windows", "Windows", "预置占位，请改名并填入来源 IP"),
    ("dev-phone", "手机", "预置占位，请改名并填入来源 IP"),
)
_clash_known_lock = threading.RLock()
_clash_cache_lock = threading.Lock()
_clash_cache = {"at": 0.0, "data": None}
_clash_secret_cache = {"path": "", "mtime_ns": -1, "size": -1, "secret": ""}
_clash_no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# HK NAT VPS read-only traffic counter monitor (host/port/key loaded at runtime from NAT_ENV_FILE)
NAT_ENV_FILE = os.environ.get("NAT_ENV_FILE", "/etc/concerto-nat.env")
NAT_TRAFFIC_STATE_FILE = os.environ.get(
    "NAT_TRAFFIC_STATE_FILE", os.path.join(DATA_DIR, "nat-traffic-state.json")
)
NAT_TRAFFIC_CACHE_TTL_SEC = float(os.environ.get("NAT_TRAFFIC_CACHE_TTL_SEC", "60"))
NAT_TRAFFIC_FORCE_MIN_INTERVAL_SEC = float(os.environ.get("NAT_TRAFFIC_FORCE_MIN_INTERVAL_SEC", "10"))
NAT_TRAFFIC_POLL_SEC = float(os.environ.get("NAT_TRAFFIC_POLL_SEC", "300"))
NAT_SSH_TIMEOUT_SEC = float(os.environ.get("NAT_SSH_TIMEOUT_SEC", "8"))
NAT_DEFAULT_QUOTA_BYTES = 233_000_000_000  # 233 GB (SI decimal, aligned with main quota card)
NAT_DEFAULT_EXPIRES_AT = "2027-01-28"
NAT_DEFAULT_IFACE = "eth0"
_nat_state_lock = threading.RLock()
_nat_fetch_lock = threading.Lock()
_nat_cache = {"at": 0.0, "data": None}
_nat_env_cache = {"path": "", "mtime_ns": -1, "size": -1, "values": {}}

MAX_JSON_BYTES = 1_048_576
MAX_LOCALAGENT_EVENT_BYTES = 64 * 1024
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_NOTE_CHARS = 20_000
SAFE_INLINE_MIMES = {
    "image/png", "image/jpeg", "image/webp", "image/gif",
    "text/plain", "application/json",
}

# Only real platform services; retired third-party tools (beszel/memos/filebrowser) removed.
SERVICES = [
    ("sing-box", "443/tcp · 8443/udp"),
    ("nginx", "8443"),
    ("sso", "19090"),
    ("concerto-console-api", str(PORT)),
    ("dsh", "3080"),
    ("clash-sub", "18081"),
    ("vnstat", "—"),
]

_cache_lock = threading.Lock()
_cache = {"at": 0.0, "data": None}
_hw_lock = threading.Lock()
_notes_lock = threading.Lock()
_notes_ready = False
_localagent_events_lock = threading.Lock()

_prev_cpu = {"total": 0, "idle": 0, "user": 0, "sys": 0, "iowait": 0, "cores": {}}
_last_cpu = {"usage_pct": None, "breakdown": None, "cores": []}
_prev_net = {"at": 0.0, "rx": 0, "tx": 0, "iface": None}
_last_net = {"iface": None, "rx_bps": None, "tx_bps": None, "rx_bytes": None, "tx_bytes": None}
_sys_history = deque(maxlen=60)
_exit = {"ip_at": 0.0, "ip": None, "probe_at": 0.0, "probe_ms": None}
_static_sys = {}
SSO_STATE_DIR = os.environ.get('SSO_STATE_DIR', '/var/lib/sso')
SSO_SESSIONS_FILE = os.environ.get('SSO_SESSIONS_FILE', os.path.join(SSO_STATE_DIR, 'sessions.json'))
SSO_LOGIN_LOG_FILE = os.environ.get('SSO_LOGIN_LOG_FILE', os.path.join(SSO_STATE_DIR, 'login.log.jsonl'))
DEVICES_ACTIVITY_FILE = os.environ.get('DEVICES_ACTIVITY_FILE', os.path.join(DATA_DIR, 'devices-activity.json'))
DEVICES_ONLINE_WINDOW = int(os.environ.get('DEVICES_ONLINE_WINDOW_SEC', '900'))
_device_lock = threading.RLock()
_api_devices = {}

def _client_ip(headers, peer):
    if peer in ('127.0.0.1', '::1'):
        for hdr in ('X-Forwarded-For', 'X-Real-IP'):
            raw = (headers.get(hdr) or '').strip()
            if not raw:
                continue
            for part in raw.split(','):
                candidate = part.strip()
                if not candidate:
                    continue
                try:
                    return str(ipaddress.ip_address(candidate))
                except Exception:
                    continue
    return peer

def _ua_info(raw):
    ua = re.sub(r'[\x00-\x1f\x7f]', '', raw or '')[:256]; low = ua.lower()
    if 'curl/' in low:
        m = re.search(r'curl/(\\d+(?:\\.\\d+)?)', ua, re.I); return ua, ('CLI · curl ' + m.group(1) if m else 'CLI · curl'), 'cli'
    if any(x in low for x in ('bot','spider','crawler')): return ua,'Bot / 抓取器','bot'
    if 'iphone' in low: osn,typ='iOS','mobile'
    elif 'ipad' in low: osn,typ='iPadOS','tablet'
    elif 'android' in low: osn,typ='Android',('mobile' if 'mobile' in low else 'tablet')
    elif 'windows nt' in low: osn,typ='Windows','desktop'
    elif 'mac os x' in low or 'macintosh' in low: osn,typ='macOS','desktop'
    elif 'linux' in low: osn,typ='Linux','desktop'
    else: osn,typ='','unknown'
    pats=[(r'Edg[AiOS]*/(\\d+)','Edge'),(r'OPR/(\\d+)','Opera'),(r'(?:Firefox|FxiOS)/(\\d+)','Firefox'),(r'(?:Chrome|CriOS)/(\\d+)','Chrome'),(r'Version/(\\d+(?:\\.\\d+)?).*Safari','Safari')]
    br=''
    for pat,name in pats:
        m=re.search(pat,ua,re.I)
        if m: br=f'{name} {m.group(1)}'; break
    return ua, ' · '.join(x for x in (osn,br) if x) or '未知设备', typ

def _cookie_ctx(headers, peer):
    raw_cookie=''
    for item in headers.get('Cookie','').split(';'):
        if item.strip().startswith('sso='): raw_cookie=item.strip()[4:]; break
    if '.' not in raw_cookie: return None
    raw,sig=raw_cookie.split('.',1)
    try:
        secret_path=os.environ.get('SSO_SECRET_FILE','/etc/sso/config.json')
        with open(secret_path) as f: secret=json.load(f).get('secret','')
        expected=hmac.new(bytes.fromhex(secret),raw.encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig,expected): return None
        data=json.loads(base64.urlsafe_b64decode(raw+'==='));
        if data.get('u')!='owner' or data.get('exp',0)<=int(time.time()): return None
        sid=data.get('sid') or ('lg'+hashlib.sha256(('wc-sso-sid-v1:'+sig).encode()).hexdigest()[:14])
        ua,short,typ=_ua_info(headers.get('User-Agent',''))
        return {'user':str(data['u']),'sid':sid,'ip':_client_ip(headers,peer),'ua':ua,'ua_short':short,'device_type':typ}
    except Exception: return None

def _load_json_file(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception: return default

def _touch_device(ctx, route):
    if not ctx: return
    now=int(time.time()); sid=ctx['sid']
    with _device_lock:
        e=_api_devices.setdefault(sid, {'key':sid,'sid':sid,'user':ctx['user'],'first_seen_at':now,'req_count':0,'ip_history':[]})
        e.update(last_seen_at=now,ip=ctx['ip'],ua=ctx['ua'],ua_short=ctx['ua_short'],device_type=ctx['device_type'],user=ctx['user'],last_path=route,req_count=e.get('req_count',0)+1)
        hist=e.setdefault('ip_history',[])
        if not any(x.get('ip')==ctx['ip'] for x in hist): hist.append({'ip':ctx['ip'],'first_seen_at':now,'last_seen_at':now})
        else:
            for x in hist:
                if x.get('ip')==ctx['ip']: x['last_seen_at']=now
        try:
            os.makedirs(DATA_DIR,exist_ok=True); tmp=DEVICES_ACTIVITY_FILE+'.tmp'
            fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
            with os.fdopen(fd,'w') as f: json.dump({'version':1,'updated_at':now,'devices':_api_devices},f,ensure_ascii=False)
            os.chmod(tmp,0o600); os.replace(tmp,DEVICES_ACTIVITY_FILE); os.chmod(DEVICES_ACTIVITY_FILE,0o600)
        except Exception: pass

def _devices_response(ctx, scope='all'):
    now=int(time.time()); sessions=_load_json_file(SSO_SESSIONS_FILE,{}).get('sessions',{}); activity=_load_json_file(DEVICES_ACTIVITY_FILE,{}).get('devices',{})
    merged={}; excluded=set()
    for sid,e in sessions.items():
        if e.get('expires_at',0)<=now or e.get('revoked_at'): excluded.add(sid); continue
        merged[sid]=dict(e, sources=['sso'])
    for sid,e in activity.items():
        if sid in excluded: continue
        m=merged.setdefault(sid,dict(e,sources=[])); m.update({k:v for k,v in e.items() if v not in (None,'')}); m['sources']=sorted(set(m.get('sources',[])+['api']))
    out=[]
    for sid,e in merged.items():
        last=int(e.get('last_seen_at') or 0); age=now-last; presence='online' if age<=DEVICES_ONLINE_WINDOW else ('recent' if age<=86400 else 'idle')
        d=dict(e); d.update(id='sid:'+sid,sid=sid,ip_history=e.get('ip_history',[]),ip_changed=len(e.get('ip_history',[]))>1,presence=presence,is_online=presence=='online',is_current=bool(ctx and sid==ctx['sid']),api_req_count=e.get('req_count',0))
        if scope!='online' or d['is_online']: out.append(d)
    out.sort(key=lambda d:(not d['is_current'],not d['is_online'],-int(d.get('last_seen_at') or 0)))
    return {'generated_at':now,'online_window_s':DEVICES_ONLINE_WINDOW,'current_ip':ctx['ip'] if ctx else None,'current_sid':ctx['sid'] if ctx else None,'sources_available':{'sso':os.path.exists(SSO_SESSIONS_FILE),'api':os.path.exists(DEVICES_ACTIVITY_FILE)},'warnings':[],'summary':{'total_sessions':len(out),'online_count':sum(x['is_online'] for x in out),'recent_24h_count':sum(now-int(x.get('last_seen_at') or 0)<=86400 for x in out),'unique_ips':len({x.get('ip') for x in out if x.get('ip')}),'online_unique_ips':len({x.get('ip') for x in out if x.get('is_online') and x.get('ip')})},'devices':out}

def _login_log_response(qs):
    now=int(time.time()); range_s={'24h':86400,'7d':604800,'30d':2592000,'90d':7776000,'all':10**12}.get((qs.get('range') or ['7d'])[0],604800); rows=[]; parse_errors=0
    paths=[SSO_LOGIN_LOG_FILE]+[SSO_LOGIN_LOG_FILE+'.'+str(i) for i in range(1,6)]
    for path in paths:
        try:
            with open(path) as f:
                for line in f:
                    try:
                        x=json.loads(line); x['ts']=int(x.get('ts',0))
                        if x['ts']>=now-range_s: rows.append(x)
                    except Exception: parse_errors+=1
        except OSError: continue
    rows.sort(key=lambda x:x.get('ts',0),reverse=True); fails=[x for x in rows if x.get('result')=='fail']; by={}
    for x in fails: by.setdefault(x.get('ip',''),[]).append(x)
    anomalies=[]
    for ip,items in by.items():
        items.sort(key=lambda x:x['ts']); marked=[]
        for i,x in enumerate(items):
            c5=sum(y['ts']>=x['ts']-300 for y in items[max(0,i-20):i+1]); c1=sum(y['ts']>=x['ts']-3600 for y in items[max(0,i-100):i+1])
            x.update(is_anomaly=c5>=3 or c1>=5, anomaly_reason=(f'5 分钟内失败 {c5} 次' if c5>=3 else f'1 小时内失败 {c1} 次') if c5>=3 or c1>=5 else '', ip_fail_count_5m=c5,ip_fail_count_1h=c1)
            if x['is_anomaly']: marked.append(x)
        if marked: anomalies.append({'ip':ip,'total_fails':len(items),'fail_count_5m_max':max(x['ip_fail_count_5m'] for x in marked),'fail_count_1h_max':max(x['ip_fail_count_1h'] for x in marked),'severity':'high' if max(x['ip_fail_count_5m'] for x in marked)>=5 else 'medium','reason':marked[-1]['anomaly_reason']})
    result=(qs.get('result') or ['all'])[0]; ip=(qs.get('ip') or [''])[0]; term=(qs.get('q') or [''])[0][:64].lower(); filtered=[x for x in rows if (result=='all' or (result=='anomaly' and x.get('is_anomaly')) or x.get('result')==result) and (not ip or x.get('ip')==ip) and (not term or term in json.dumps(x,ensure_ascii=False).lower())]
    limit=max(1,min(200,int((qs.get('limit') or ['50'])[0]) if (qs.get('limit') or ['50'])[0].isdigit() else 50)); offset=max(0,int((qs.get('offset') or ['0'])[0]) if (qs.get('offset') or ['0'])[0].isdigit() else 0); summary_only=(qs.get('summary_only') or ['0'])[0]=='1'
    return {'generated_at':now,'available':os.path.exists(SSO_LOGIN_LOG_FILE),'source':SSO_LOGIN_LOG_FILE,'range':(qs.get('range') or ['7d'])[0],'retention_days':90,'thresholds':{'burst_5m':3,'burst_1h':5},'warnings':[],'parse_errors':parse_errors,'summary':{'total_count':len(rows),'success_count':sum(x.get('result')=='success' for x in rows),'fail_count':len(fails),'logout_count':sum(x.get('result')=='logout' for x in rows),'anomaly_count':sum(x.get('is_anomaly',False) for x in fails),'anomaly_ip_count':len(anomalies)},'summary_24h':{'anomaly_ip_count':len(anomalies)},'anomalies':anomalies,'total':len(filtered),'limit':limit,'offset':offset,'has_more':offset+limit<len(filtered),'entries':[] if summary_only else filtered[offset:offset+limit]}


def _normalize_clash_ip(raw):
    val = str(raw or "").strip()
    if not val:
        return ""
    if val.startswith("[") and val.endswith("]"):
        val = val[1:-1].strip()
    try:
        addr = ipaddress.ip_address(val)
    except ValueError:
        return ""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return str(addr)


def _safe_nonneg_int(raw):
    try:
        v = int(raw or 0)
        return v if v >= 0 else 0
    except (TypeError, ValueError):
        return 0


def _parse_clash_ts(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        return int(raw) if raw > 0 else None
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Trim nanosecond/sub-microsecond precision so datetime.fromisoformat handles Go timestamps
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def _read_clash_secret():
    path = CLASH_ENV_FILE
    try:
        st = os.stat(path)
    except OSError:
        return ""
    with _clash_cache_lock:
        if (
            _clash_secret_cache["path"] == path
            and _clash_secret_cache["mtime_ns"] == st.st_mtime_ns
            and _clash_secret_cache["size"] == st.st_size
        ):
            return _clash_secret_cache["secret"]
    secret = ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                if s.startswith("export "):
                    s = s[7:].strip()
                if "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k.strip() != "CLASH_API_SECRET":
                    continue
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                else:
                    v = v.split("#", 1)[0].strip()
                secret = v
                break
    except OSError:
        return ""
    with _clash_cache_lock:
        _clash_secret_cache.update(
            path=path,
            mtime_ns=st.st_mtime_ns,
            size=st.st_size,
            secret=secret,
        )
    return secret


def _invalidate_clash_cache():
    with _clash_cache_lock:
        _clash_cache["at"] = 0.0
        _clash_cache["data"] = None


def _write_clash_known_store(devices):
    now = int(time.time())
    payload = {"version": 1, "updated_at": now, "devices": devices}
    path = CLASH_KNOWN_DEVICES_FILE
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return payload


def _normalize_known_device_entry(item, fallback_now):
    if not isinstance(item, dict):
        return None
    dev_id = str(item.get("id") or "").strip()
    name = str(item.get("name") or "").strip()[:48]
    if not dev_id or not name:
        return None
    raw_ip = str(item.get("ip") or "").strip()
    ip = _normalize_clash_ip(raw_ip) if raw_ip else ""
    note = str(item.get("note") or "").strip()[:120]
    created_at = _safe_nonneg_int(item.get("created_at")) or fallback_now
    updated_at = _safe_nonneg_int(item.get("updated_at")) or created_at
    return {
        "id": dev_id,
        "name": name,
        "ip": ip,
        "note": note,
        "placeholder": not bool(ip),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _load_clash_known_store():
    now = int(time.time())
    with _clash_known_lock:
        path = CLASH_KNOWN_DEVICES_FILE
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                items = raw.get("devices") if isinstance(raw, dict) else []
                devices = []
                seen_ids = set()
                for item in items if isinstance(items, list) else []:
                    norm = _normalize_known_device_entry(item, now)
                    if norm and norm["id"] not in seen_ids:
                        seen_ids.add(norm["id"])
                        devices.append(norm)
                return {
                    "version": 1,
                    "updated_at": _safe_nonneg_int(raw.get("updated_at")) if isinstance(raw, dict) else now,
                    "devices": devices,
                }
            except Exception:
                return {"version": 1, "updated_at": now, "devices": []}
        defaults = [
            {
                "id": dev_id,
                "name": name,
                "ip": "",
                "note": note,
                "placeholder": True,
                "created_at": now,
                "updated_at": now,
            }
            for dev_id, name, note in _CLASH_DEFAULT_KNOWN
        ]
        try:
            return _write_clash_known_store(defaults)
        except OSError:
            return {"version": 1, "updated_at": now, "devices": defaults}


def _create_clash_known_device(body):
    if not isinstance(body, dict):
        return None, (400, "请求体必须为 JSON 对象")
    name = str(body.get("name") or "").strip()
    if not name:
        return None, (400, "设备名称不能为空")
    if len(name) > 48:
        return None, (400, "设备名称过长（最多 48 字符）")
    raw_ip = str(body.get("ip") or "").strip()
    ip = ""
    if raw_ip:
        ip = _normalize_clash_ip(raw_ip)
        if not ip:
            return None, (400, "IP 地址格式无效")
    note = str(body.get("note") or "").strip()[:120]
    now = int(time.time())
    with _clash_known_lock:
        store = _load_clash_known_store()
        devices = list(store["devices"])
        if ip and any(d["ip"] == ip for d in devices):
            return None, (409, f"IP {ip} 已绑定到其他已知设备")
        entry = {
            "id": f"dev-{uuid.uuid4().hex[:10]}",
            "name": name,
            "ip": ip,
            "note": note,
            "placeholder": not bool(ip),
            "created_at": now,
            "updated_at": now,
        }
        devices.append(entry)
        _write_clash_known_store(devices)
    _invalidate_clash_cache()
    return entry, None


def _update_clash_known_device(dev_id, body):
    if not isinstance(body, dict):
        return None, (400, "请求体必须为 JSON 对象")
    now = int(time.time())
    with _clash_known_lock:
        store = _load_clash_known_store()
        devices = list(store["devices"])
        idx = next((i for i, d in enumerate(devices) if d["id"] == dev_id), -1)
        if idx < 0:
            return None, (404, "已知设备不存在")
        cur = dict(devices[idx])
        if "name" in body:
            name = str(body.get("name") or "").strip()
            if not name:
                return None, (400, "设备名称不能为空")
            if len(name) > 48:
                return None, (400, "设备名称过长（最多 48 字符）")
            cur["name"] = name
        if "ip" in body:
            raw_ip = str(body.get("ip") or "").strip()
            if raw_ip:
                ip = _normalize_clash_ip(raw_ip)
                if not ip:
                    return None, (400, "IP 地址格式无效")
                if any(i != idx and d["ip"] == ip for i, d in enumerate(devices)):
                    return None, (409, f"IP {ip} 已绑定到其他已知设备")
                cur["ip"] = ip
            else:
                cur["ip"] = ""
        if "note" in body:
            cur["note"] = str(body.get("note") or "").strip()[:120]
        cur["placeholder"] = not bool(cur["ip"])
        cur["updated_at"] = now
        devices[idx] = cur
        _write_clash_known_store(devices)
    _invalidate_clash_cache()
    return cur, None


def _delete_clash_known_device(dev_id):
    with _clash_known_lock:
        store = _load_clash_known_store()
        devices = [d for d in store["devices"] if d["id"] != dev_id]
        if len(devices) == len(store["devices"]):
            return False
        _write_clash_known_store(devices)
    _invalidate_clash_cache()
    return True


def _fetch_clash_connections(node_id, label, base_url, secret, timeout):
    now = int(time.time())
    url = f"{base_url}/connections"
    headers = {"Accept": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _clash_no_proxy_opener.open(req, timeout=timeout) as resp:
            raw_body = resp.read(4 * 1024 * 1024)
        payload = json.loads(raw_body.decode("utf-8"))
        if not isinstance(payload, dict):
            return {
                "id": node_id,
                "label": label,
                "online": False,
                "connection_count": 0,
                "upload_bytes": 0,
                "download_bytes": 0,
                "error": "响应格式异常",
                "fetched_at": now,
            }, []
        conns = payload.get("connections")
        if conns is None:
            conns = []
        if not isinstance(conns, list):
            return {
                "id": node_id,
                "label": label,
                "online": False,
                "connection_count": 0,
                "upload_bytes": 0,
                "download_bytes": 0,
                "error": "连接列表格式异常",
                "fetched_at": now,
            }, []
        return {
            "id": node_id,
            "label": label,
            "online": True,
            "connection_count": 0,
            "upload_bytes": 0,
            "download_bytes": 0,
            "error": None,
            "fetched_at": now,
        }, conns
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            err_msg = f"鉴权失败 (HTTP {e.code})"
        else:
            err_msg = f"HTTP {e.code}"
    except (TimeoutError, socket.timeout):
        err_msg = "响应超时"
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            err_msg = "响应超时"
        else:
            err_msg = "连接不可达"
    except Exception:
        err_msg = "响应解析失败"
    return {
        "id": node_id,
        "label": label,
        "online": False,
        "connection_count": 0,
        "upload_bytes": 0,
        "download_bytes": 0,
        "error": err_msg,
        "fetched_at": now,
    }, []


def _collect_clash_devices(force=False):
    now_mono = time.monotonic()
    with _clash_cache_lock:
        cached = _clash_cache["data"]
        age = now_mono - _clash_cache["at"]
        if cached is not None:
            if not force and age < CLASH_CACHE_TTL_SEC:
                return cached
            if force and age < CLASH_FORCE_MIN_INTERVAL_SEC:
                return cached

    now = int(time.time())
    secret = _read_clash_secret()
    nodes_cfg = [
        ("tokyo", "东京", CLASH_TOKYO_URL.rstrip("/")),
        ("hk", "香港", CLASH_HK_URL.rstrip("/")),
    ]
    results = {}

    def _worker(nid, label, url):
        results[nid] = _fetch_clash_connections(nid, label, url, secret, CLASH_TIMEOUT_SEC)

    threads = [
        threading.Thread(target=_worker, args=(nid, label, url), daemon=True)
        for nid, label, url in nodes_cfg
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=CLASH_TIMEOUT_SEC + 1.0)

    known_store = _load_clash_known_store()
    known_devices = known_store["devices"]
    known_by_ip = {d["ip"]: d for d in known_devices if d.get("ip")}

    grouped = {}
    node_summaries = []
    for nid, label, _url in nodes_cfg:
        node_info, conns = results.get(
            nid,
            (
                {
                    "id": nid,
                    "label": label,
                    "online": False,
                    "connection_count": 0,
                    "upload_bytes": 0,
                    "download_bytes": 0,
                    "error": "响应超时",
                    "fetched_at": now,
                },
                [],
            ),
        )
        node_conn_count = 0
        node_up = 0
        node_down = 0
        if node_info["online"]:
            for conn in conns:
                if not isinstance(conn, dict):
                    continue
                meta = conn.get("metadata")
                if not isinstance(meta, dict):
                    continue
                src_ip = _normalize_clash_ip(meta.get("sourceIP"))
                if not src_ip:
                    continue
                up = _safe_nonneg_int(conn.get("upload"))
                down = _safe_nonneg_int(conn.get("download"))
                host = str(meta.get("host") or "").strip()[:255]
                if not host:
                    host = str(meta.get("destinationIP") or "").strip()[:128]
                start_ts = _parse_clash_ts(conn.get("start"))
                network = str(meta.get("network") or "").strip().lower()[:16]

                node_conn_count += 1
                node_up += up
                node_down += down

                key = (nid, src_ip)
                grp = grouped.get(key)
                if grp is None:
                    grp = {
                        "entry_id": nid,
                        "entry_label": label,
                        "source_ip": src_ip,
                        "connection_count": 0,
                        "upload_bytes": 0,
                        "download_bytes": 0,
                        "last_active_at": None,
                        "oldest_conn_at": None,
                        "hosts": {},
                        "networks": set(),
                    }
                    grouped[key] = grp
                grp["connection_count"] += 1
                grp["upload_bytes"] += up
                grp["download_bytes"] += down
                if start_ts is not None:
                    if grp["last_active_at"] is None or start_ts > grp["last_active_at"]:
                        grp["last_active_at"] = start_ts
                    if grp["oldest_conn_at"] is None or start_ts < grp["oldest_conn_at"]:
                        grp["oldest_conn_at"] = start_ts
                if host:
                    hs = grp["hosts"].get(host)
                    if hs is None:
                        hs = {"host": host, "count": 0, "upload_bytes": 0, "download_bytes": 0}
                        grp["hosts"][host] = hs
                    hs["count"] += 1
                    hs["upload_bytes"] += up
                    hs["download_bytes"] += down
                if network:
                    grp["networks"].add(network)

        node_info["connection_count"] = node_conn_count
        node_info["upload_bytes"] = node_up
        node_info["download_bytes"] = node_down
        node_summaries.append(node_info)

    devices_out = []
    for grp in grouped.values():
        src_ip = grp["source_ip"]
        known = known_by_ip.get(src_ip)
        top_hosts = sorted(
            grp["hosts"].values(),
            key=lambda h: (-(h["upload_bytes"] + h["download_bytes"]), -h["count"], h["host"]),
        )[:5]
        total_bytes = grp["upload_bytes"] + grp["download_bytes"]
        devices_out.append({
            "id": f"{grp['entry_id']}:{src_ip}",
            "entry_id": grp["entry_id"],
            "entry_label": grp["entry_label"],
            "source_ip": src_ip,
            "online": True,
            "presence": "online",
            "is_known": bool(known),
            "is_unknown": not bool(known),
            "known_id": known["id"] if known else None,
            "device_name": known["name"] if known else None,
            "note": known["note"] if known else "",
            "connection_count": grp["connection_count"],
            "upload_bytes": grp["upload_bytes"],
            "download_bytes": grp["download_bytes"],
            "total_bytes": total_bytes,
            "last_active_at": grp["last_active_at"] if grp["last_active_at"] is not None else now,
            "oldest_conn_at": grp["oldest_conn_at"],
            "networks": sorted(grp["networks"]),
            "top_hosts": top_hosts,
        })

    devices_out.sort(
        key=lambda d: (not d["is_unknown"], -d["total_bytes"], -d["connection_count"], d["entry_id"], d["source_ip"])
    )

    nodes_online = sum(1 for n in node_summaries if n["online"])
    snapshot = {
        "generated_at": now,
        "secret_configured": bool(secret),
        "cache_ttl_s": CLASH_CACHE_TTL_SEC,
        "nodes": node_summaries,
        "summary": {
            "online_device_count": len(devices_out),
            "known_device_count": sum(1 for d in devices_out if d["is_known"]),
            "unknown_device_count": sum(1 for d in devices_out if d["is_unknown"]),
            "total_connections": sum(d["connection_count"] for d in devices_out),
            "total_upload_bytes": sum(d["upload_bytes"] for d in devices_out),
            "total_download_bytes": sum(d["download_bytes"] for d in devices_out),
            "nodes_online": nodes_online,
            "nodes_total": len(node_summaries),
        },
        "devices": devices_out,
        "known_devices": known_devices,
        "known_updated_at": known_store["updated_at"],
    }
    with _clash_cache_lock:
        _clash_cache["at"] = time.monotonic()
        _clash_cache["data"] = snapshot
    return snapshot


def _read_nat_env_file():
    path = NAT_ENV_FILE
    try:
        st = os.stat(path)
    except OSError:
        return {}
    with _nat_state_lock:
        if (
            _nat_env_cache["path"] == path
            and _nat_env_cache["mtime_ns"] == st.st_mtime_ns
            and _nat_env_cache["size"] == st.st_size
        ):
            return dict(_nat_env_cache["values"])
    vals = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                if s.startswith("export "):
                    s = s[7:].strip()
                if "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                if not k:
                    continue
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                else:
                    v = v.split("#", 1)[0].strip()
                vals[k] = v
    except OSError:
        return {}
    with _nat_state_lock:
        _nat_env_cache.update(
            path=path,
            mtime_ns=st.st_mtime_ns,
            size=st.st_size,
            values=dict(vals),
        )
    return vals


def _read_nat_config():
    env_vals = _read_nat_env_file()

    def _get(key, default=""):
        raw = os.environ.get(key)
        if raw is not None and str(raw).strip() != "":
            return str(raw).strip()
        raw_f = env_vals.get(key)
        if raw_f is not None and str(raw_f).strip() != "":
            return str(raw_f).strip()
        return default

    try:
        port = int(_get("NAT_SSH_PORT", "22"))
        if not (1 <= port <= 65535):
            port = 22
    except ValueError:
        port = 22

    try:
        quota_bytes = int(_get("NAT_TRAFFIC_QUOTA_BYTES", str(NAT_DEFAULT_QUOTA_BYTES)))
        if quota_bytes <= 0:
            quota_bytes = NAT_DEFAULT_QUOTA_BYTES
    except ValueError:
        quota_bytes = NAT_DEFAULT_QUOTA_BYTES

    iface = _get("NAT_TRAFFIC_IFACE", NAT_DEFAULT_IFACE)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", iface):
        iface = NAT_DEFAULT_IFACE

    expires_at = _get("NAT_TRAFFIC_EXPIRES_AT", NAT_DEFAULT_EXPIRES_AT)
    try:
        date.fromisoformat(expires_at)
    except ValueError:
        expires_at = NAT_DEFAULT_EXPIRES_AT

    known_hosts = _get("NAT_SSH_KNOWN_HOSTS", "")
    strict_hk = _get("NAT_SSH_STRICT_HOST_KEY", "yes" if known_hosts else "accept-new").lower()
    if strict_hk not in ("yes", "accept-new", "no"):
        strict_hk = "yes" if known_hosts else "accept-new"

    return {
        "id": _get("NAT_TRAFFIC_ID", "hk-nat")[:64],
        "label": _get("NAT_TRAFFIC_LABEL", "香港 NAT 入口")[:64],
        "plan": _get("NAT_TRAFFIC_PLAN", "50M / 233G · 双向计费")[:96],
        "host": _get("NAT_SSH_HOST", ""),
        "port": port,
        "user": _get("NAT_SSH_USER", "root"),
        "key": _get("NAT_SSH_KEY", ""),
        "known_hosts": known_hosts,
        "strict_host_key": strict_hk,
        "iface": iface,
        "quota_bytes": quota_bytes,
        "expires_at": expires_at,
    }


def _parse_nat_probe_output(raw_text, iface):
    """Parse combined output of /proc/net/dev, boot_id, and /proc/uptime."""
    if not raw_text:
        return None, "空响应"
    sections = raw_text.split("---BOOT---", 1)
    net_part = sections[0]
    boot_id = ""
    uptime_s = None
    if len(sections) == 2:
        rest = sections[1].split("---UP---", 1)
        boot_id = rest[0].strip().splitlines()[0].strip() if rest[0].strip() else ""
        if len(rest) == 2:
            up_tokens = rest[1].strip().split()
            if up_tokens:
                try:
                    uptime_s = max(0.0, float(up_tokens[0]))
                except ValueError:
                    uptime_s = None

    rx_bytes = None
    tx_bytes = None
    for line in net_part.splitlines():
        if ":" not in line:
            continue
        name, body = line.split(":", 1)
        if name.strip() != iface:
            continue
        cols = body.split()
        if len(cols) < 9:
            return None, "响应格式异常"
        try:
            rx_bytes = max(0, int(cols[0]))
            tx_bytes = max(0, int(cols[8]))
        except ValueError:
            return None, "响应格式异常"
        break

    if rx_bytes is None or tx_bytes is None:
        return None, f"未找到网卡 {iface}"

    return {
        "iface": iface,
        "rx_bytes": rx_bytes,
        "tx_bytes": tx_bytes,
        "boot_id": boot_id[:64],
        "uptime_s": uptime_s,
    }, None


def _fetch_nat_proc_counters(cfg, timeout=None):
    host = cfg.get("host") or ""
    if not host:
        return None, "未配置 NAT 监控主机"
    if not re.fullmatch(r"[A-Za-z0-9._:\-\[\]]{1,128}", host):
        return None, "主机地址配置无效"
    user = cfg.get("user") or "root"
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", user):
        return None, "用户名配置无效"

    ssh_timeout = NAT_SSH_TIMEOUT_SEC if timeout is None else float(timeout)
    cmd = [
        "/usr/bin/ssh",
        "-n",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=5",
        "-o", "ServerAliveInterval=3",
        "-o", "ServerAliveCountMax=1",
        "-o", "PasswordAuthentication=no",
        "-o", "LogLevel=ERROR",
        "-o", f"StrictHostKeyChecking={cfg.get('strict_host_key', 'accept-new')}",
        "-p", str(cfg["port"]),
    ]
    if cfg.get("key"):
        cmd.extend(["-i", cfg["key"], "-o", "IdentitiesOnly=yes"])
    if cfg.get("known_hosts"):
        cmd.extend(["-o", f"UserKnownHostsFile={cfg['known_hosts']}"])
    cmd.append(f"{user}@{host}")
    cmd.append("cat /proc/net/dev; echo ---BOOT---; cat /proc/sys/kernel/random/boot_id; echo ---UP---; cat /proc/uptime")

    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=ssh_timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None, "SSH 连接超时"
    except FileNotFoundError:
        return None, "缺少 ssh 客户端"
    except Exception:
        return None, "SSH 执行异常"

    if res.returncode != 0:
        err_l = (res.stderr or "").lower()
        if "permission denied" in err_l or "publickey" in err_l:
            return None, "SSH 鉴权失败"
        if "timed out" in err_l:
            return None, "SSH 连接超时"
        if "host key verification failed" in err_l:
            return None, "SSH 主机指纹不匹配"
        return None, "SSH 连接不可达"

    return _parse_nat_probe_output(res.stdout, cfg["iface"])


def _load_nat_traffic_state():
    path = NAT_TRAFFIC_STATE_FILE
    with _nat_state_lock:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    return None


def _save_nat_traffic_state(state):
    path = NAT_TRAFFIC_STATE_FILE
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    with _nat_state_lock:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def _apply_nat_sample(prev_state, sample, cfg, now_ts=None):
    """Apply a raw /proc/net/dev sample with reboot-safe accumulation and rate delta."""
    ts = time.time() if now_ts is None else float(now_ts)
    now_int = int(ts)
    raw_rx = _safe_nonneg_int(sample.get("rx_bytes"))
    raw_tx = _safe_nonneg_int(sample.get("tx_bytes"))
    boot_id = str(sample.get("boot_id") or "")
    uptime_s = sample.get("uptime_s")
    iface = str(sample.get("iface") or cfg["iface"])

    if not isinstance(prev_state, dict) or prev_state.get("last_raw_rx") is None:
        return {
            "version": 1,
            "host_id": cfg["id"],
            "iface": iface,
            "cycle_start": datetime.fromtimestamp(ts, tz=_CST_TZ).date().isoformat(),
            "expires_at": cfg["expires_at"],
            "quota_bytes": cfg["quota_bytes"],
            "acc_rx_bytes": 0,
            "acc_tx_bytes": 0,
            "last_boot_id": boot_id,
            "last_raw_rx": raw_rx,
            "last_raw_tx": raw_tx,
            "last_sample_ts": round(ts, 3),
            "last_uptime_s": uptime_s,
            "rx_bps": None,
            "tx_bps": None,
            "reboot_count": 0,
            "samples": 1,
            "updated_at": now_int,
        }

    acc_rx = _safe_nonneg_int(prev_state.get("acc_rx_bytes"))
    acc_tx = _safe_nonneg_int(prev_state.get("acc_tx_bytes"))
    last_rx = _safe_nonneg_int(prev_state.get("last_raw_rx"))
    last_tx = _safe_nonneg_int(prev_state.get("last_raw_tx"))
    last_boot = str(prev_state.get("last_boot_id") or "")
    last_iface = str(prev_state.get("iface") or iface)
    last_ts = prev_state.get("last_sample_ts")
    reboot_count = _safe_nonneg_int(prev_state.get("reboot_count"))
    samples = _safe_nonneg_int(prev_state.get("samples")) + 1

    boot_changed = bool(boot_id and last_boot and boot_id != last_boot)
    counter_dropped = (raw_rx < last_rx) or (raw_tx < last_tx)
    iface_changed = iface != last_iface

    rx_bps = prev_state.get("rx_bps")
    tx_bps = prev_state.get("tx_bps")
    if boot_changed or counter_dropped or iface_changed:
        acc_rx += last_rx
        acc_tx += last_tx
        if boot_changed or counter_dropped:
            reboot_count += 1
        rx_bps = None
        tx_bps = None
    else:
        dt = (ts - float(last_ts)) if last_ts is not None else 0.0
        if dt >= 1.0:
            rx_bps = round((raw_rx - last_rx) / dt, 1)
            tx_bps = round((raw_tx - last_tx) / dt, 1)

    return {
        "version": 1,
        "host_id": cfg["id"],
        "iface": iface,
        "cycle_start": prev_state.get("cycle_start") or datetime.fromtimestamp(ts, tz=_CST_TZ).date().isoformat(),
        "expires_at": cfg["expires_at"],
        "quota_bytes": cfg["quota_bytes"],
        "acc_rx_bytes": acc_rx,
        "acc_tx_bytes": acc_tx,
        "last_boot_id": boot_id or last_boot,
        "last_raw_rx": raw_rx,
        "last_raw_tx": raw_tx,
        "last_sample_ts": round(ts, 3),
        "last_uptime_s": uptime_s,
        "rx_bps": rx_bps,
        "tx_bps": tx_bps,
        "reboot_count": reboot_count,
        "samples": samples,
        "updated_at": now_int,
    }


def _build_nat_traffic_response(cfg, state, online, error_msg=None, now_ts=None):
    ts = time.time() if now_ts is None else float(now_ts)
    now_int = int(ts)
    quota_bytes = cfg["quota_bytes"]
    expires_at = cfg["expires_at"]
    iface = cfg["iface"]

    days_left = None
    try:
        exp_date = date.fromisoformat(expires_at)
        days_left = (exp_date - datetime.fromtimestamp(ts, tz=_CST_TZ).date()).days
    except ValueError:
        days_left = None

    configured = bool(cfg.get("host"))
    has_state = isinstance(state, dict) and state.get("last_raw_rx") is not None

    rx_bytes = None
    tx_bytes = None
    used_bytes = None
    remaining_bytes = None
    overage_bytes = 0
    used_pct = None
    rx_bps = None
    tx_bps = None
    total_bps = None
    last_sample_ts = None
    uptime_s = None
    reboot_count = 0
    cycle_start = None
    raw_boot_rx = None
    raw_boot_tx = None

    if has_state:
        acc_rx = _safe_nonneg_int(state.get("acc_rx_bytes"))
        acc_tx = _safe_nonneg_int(state.get("acc_tx_bytes"))
        raw_boot_rx = _safe_nonneg_int(state.get("last_raw_rx"))
        raw_boot_tx = _safe_nonneg_int(state.get("last_raw_tx"))
        rx_bytes = acc_rx + raw_boot_rx
        tx_bytes = acc_tx + raw_boot_tx
        used_bytes = rx_bytes + tx_bytes
        remaining_bytes = max(0, quota_bytes - used_bytes)
        overage_bytes = max(0, used_bytes - quota_bytes)
        used_pct = round((100.0 * used_bytes) / quota_bytes, 2) if quota_bytes > 0 else None
        rx_bps = state.get("rx_bps") if online else None
        tx_bps = state.get("tx_bps") if online else None
        if rx_bps is not None and tx_bps is not None:
            total_bps = round(float(rx_bps) + float(tx_bps), 1)
        last_sample_ts = int(state["last_sample_ts"]) if state.get("last_sample_ts") is not None else None
        uptime_s = state.get("last_uptime_s")
        reboot_count = _safe_nonneg_int(state.get("reboot_count"))
        cycle_start = state.get("cycle_start")

    stale = (not online) or (last_sample_ts is None) or ((ts - last_sample_ts) > max(NAT_TRAFFIC_POLL_SEC * 2, 600))

    return {
        "id": cfg["id"],
        "label": cfg["label"],
        "plan": cfg["plan"],
        "iface": iface,
        "source": "ssh:/proc/net/dev",
        "counting_basis": f"{iface} 收+发（双向累计，重启不丢 · SI 1000 进制）",
        "unit_base": 1000,
        "configured": configured,
        "online": bool(online),
        "stale": bool(stale),
        "error": error_msg,
        "generated_at": now_int,
        "last_sample_ts": last_sample_ts,
        "cache_ttl_s": NAT_TRAFFIC_CACHE_TTL_SEC,
        "poll_interval_s": NAT_TRAFFIC_POLL_SEC,
        "quota_bytes": quota_bytes,
        "rx_bytes": rx_bytes,
        "tx_bytes": tx_bytes,
        "used_bytes": used_bytes,
        "remaining_bytes": remaining_bytes,
        "overage_bytes": overage_bytes,
        "used_pct": used_pct,
        "rx_bps": rx_bps,
        "tx_bps": tx_bps,
        "total_bps": total_bps,
        "raw_boot_rx_bytes": raw_boot_rx,
        "raw_boot_tx_bytes": raw_boot_tx,
        "uptime_s": uptime_s,
        "reboot_count": reboot_count,
        "cycle_start": cycle_start,
        "expires_at": expires_at,
        "days_left": days_left,
    }


def _collect_nat_traffic(force=False):
    now_mono = time.monotonic()
    with _nat_state_lock:
        cached = _nat_cache["data"]
        age = now_mono - _nat_cache["at"]
        if cached is not None:
            if not force and age < NAT_TRAFFIC_CACHE_TTL_SEC:
                return cached
            if force and age < NAT_TRAFFIC_FORCE_MIN_INTERVAL_SEC:
                return cached

    if not _nat_fetch_lock.acquire(blocking=False):
        with _nat_state_lock:
            if _nat_cache["data"] is not None:
                return _nat_cache["data"]
        cfg = _read_nat_config()
        state = _load_nat_traffic_state()
        return _build_nat_traffic_response(cfg, state, online=False, error_msg="正在采样")

    try:
        now_mono = time.monotonic()
        with _nat_state_lock:
            cached = _nat_cache["data"]
            age = now_mono - _nat_cache["at"]
            if cached is not None:
                if not force and age < NAT_TRAFFIC_CACHE_TTL_SEC:
                    return cached
                if force and age < NAT_TRAFFIC_FORCE_MIN_INTERVAL_SEC:
                    return cached

        cfg = _read_nat_config()
        prev_state = _load_nat_traffic_state()
        if not cfg.get("host"):
            snap = _build_nat_traffic_response(
                cfg, prev_state, online=False, error_msg="未配置 NAT 监控主机"
            )
            with _nat_state_lock:
                _nat_cache["at"] = time.monotonic()
                _nat_cache["data"] = snap
            return snap

        sample, err = _fetch_nat_proc_counters(cfg)
        if err or sample is None:
            snap = _build_nat_traffic_response(
                cfg, prev_state, online=False, error_msg=err or "采样失败"
            )
        else:
            new_state = _apply_nat_sample(prev_state, sample, cfg)
            try:
                _save_nat_traffic_state(new_state)
            except OSError:
                pass
            snap = _build_nat_traffic_response(cfg, new_state, online=True, error_msg=None)

        with _nat_state_lock:
            _nat_cache["at"] = time.monotonic()
            _nat_cache["data"] = snap
        return snap
    finally:
        _nat_fetch_lock.release()


def _nat_traffic_loop():
    time.sleep(1.5)
    while True:
        try:
            _collect_nat_traffic(force=True)
        except Exception:
            pass
        time.sleep(max(30.0, NAT_TRAFFIC_POLL_SEC))


def run(cmd, timeout=4, env=None):
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, env=env
        ).stdout
    except Exception:
        return ""


def _read_static_sys():
    if _static_sys:
        return _static_sys
    cpu_model = None
    try:
        with open("/proc/cpuinfo") as fh:
            for line in fh:
                if line.startswith("model name"):
                    cpu_model = line.split(":", 1)[1].strip()
                    break
    except Exception:
        pass
    os_name = None
    try:
        with open("/etc/os-release") as fh:
            for line in fh:
                if line.startswith("PRETTY_NAME="):
                    os_name = line.split("=", 1)[1].strip().strip('"')
                    break
    except Exception:
        pass
    kernel = None
    try:
        kernel = os.uname().release
    except Exception:
        pass
    _static_sys.update(cpu_model=cpu_model, os_name=os_name, kernel=kernel)
    return _static_sys


def default_iface():
    try:
        with open("/proc/net/route") as fh:
            for line in fh.readlines()[1:]:
                cols = line.split()
                if len(cols) >= 2 and cols[1] == "00000000":
                    return cols[0]
    except Exception:
        pass
    try:
        with open("/proc/net/dev") as fh:
            for line in fh.readlines()[2:]:
                if ":" in line:
                    name = line.split(":", 1)[0].strip()
                    if name and name != "lo":
                        return name
    except Exception:
        pass
    return None


def net_counters(iface):
    if not iface:
        return None
    try:
        with open("/proc/net/dev") as fh:
            for line in fh:
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                if name.strip() == iface:
                    f = rest.split()
                    return int(f[0]), int(f[8])
    except Exception:
        pass
    return None


def _read_proc_stat():
    agg = None
    cores = {}
    try:
        with open("/proc/stat") as fh:
            for line in fh:
                if not line.startswith("cpu"):
                    continue
                parts = line.split()
                label = parts[0]
                nums = [int(x) for x in parts[1:9]]
                while len(nums) < 8:
                    nums.append(0)
                user, nice, system, idle, iowait, irq, softirq, steal = nums[:8]
                total = user + nice + system + idle + iowait + irq + softirq + steal
                idle_all = idle + iowait
                entry = {
                    "total": total,
                    "idle": idle_all,
                    "user": user + nice,
                    "sys": system + irq + softirq,
                    "iowait": iowait,
                }
                if label == "cpu":
                    agg = entry
                elif label[3:].isdigit():
                    cores[label] = entry
    except Exception:
        return None, {}
    return agg, cores


def _read_mem_quick():
    mem = {}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, v = line.split(":", 1)
                mem[k] = int(v.split()[0]) * 1024
    except Exception:
        pass
    return mem


def _sample_hw(iface=None, allow_brief_sleep=False):
    with _hw_lock:
        if not iface:
            iface = _last_net["iface"] or default_iface()
        agg, cores = _read_proc_stat()
        cur_net = net_counters(iface) if iface else None
        now = time.time()

        need_sleep = allow_brief_sleep and (
            (agg and _prev_cpu["total"] == 0)
            or (cur_net and _prev_net["iface"] != iface)
        )
        if need_sleep:
            if agg and _prev_cpu["total"] == 0:
                _prev_cpu.update(agg, cores=cores)
            if cur_net and _prev_net["iface"] != iface:
                _prev_net.update(at=now, rx=cur_net[0], tx=cur_net[1], iface=iface)
            time.sleep(0.35)
            agg, cores = _read_proc_stat()
            cur_net = net_counters(iface) if iface else None
            now = time.time()

        if agg:
            if _prev_cpu["total"] > 0 and agg["total"] > _prev_cpu["total"]:
                dt = agg["total"] - _prev_cpu["total"]
                d_idle = max(0, agg["idle"] - _prev_cpu["idle"])
                d_user = max(0, agg["user"] - _prev_cpu["user"])
                d_sys = max(0, agg["sys"] - _prev_cpu["sys"])
                d_io = max(0, agg["iowait"] - _prev_cpu["iowait"])
                core_pcts = []
                for name in sorted(cores, key=lambda c: int(c[3:])):
                    prev_c = _prev_cpu["cores"].get(name)
                    cur_c = cores[name]
                    if prev_c and cur_c["total"] > prev_c["total"]:
                        ct = cur_c["total"] - prev_c["total"]
                        ci = max(0, cur_c["idle"] - prev_c["idle"])
                        core_pcts.append({"core": name, "usage_pct": round(100.0 * (ct - ci) / ct, 1)})
                _last_cpu.update(
                    usage_pct=round(100.0 * (dt - d_idle) / dt, 1),
                    breakdown={
                        "user_pct": round(100.0 * d_user / dt, 1),
                        "sys_pct": round(100.0 * d_sys / dt, 1),
                        "iowait_pct": round(100.0 * d_io / dt, 1),
                        "idle_pct": round(100.0 * d_idle / dt, 1),
                    },
                    cores=core_pcts,
                )
            _prev_cpu.update(agg, cores=cores)

        if cur_net:
            if _prev_net["iface"] == iface and now - _prev_net["at"] >= 0.3:
                dt_s = now - _prev_net["at"]
                _last_net.update(
                    iface=iface,
                    rx_bps=max(0.0, (cur_net[0] - _prev_net["rx"]) / dt_s),
                    tx_bps=max(0.0, (cur_net[1] - _prev_net["tx"]) / dt_s),
                    rx_bytes=cur_net[0],
                    tx_bytes=cur_net[1],
                )
            else:
                _last_net.update(iface=iface, rx_bytes=cur_net[0], tx_bytes=cur_net[1])
            _prev_net.update(at=now, rx=cur_net[0], tx=cur_net[1], iface=iface)

        mem = _read_mem_quick()
        mem_pct = None
        if mem.get("MemTotal") and mem.get("MemAvailable") is not None:
            mem_pct = round(100.0 * (1.0 - mem["MemAvailable"] / mem["MemTotal"]), 1)
        try:
            load1 = round(os.getloadavg()[0], 2)
        except Exception:
            load1 = None

        if _last_cpu["usage_pct"] is not None or _last_net["rx_bps"] is not None:
            if not _sys_history or now - _sys_history[-1]["ts"] >= 8:
                _sys_history.append({
                    "ts": int(now),
                    "cpu_pct": _last_cpu["usage_pct"],
                    "mem_pct": mem_pct,
                    "load1": load1,
                    "rx_bps": _last_net["rx_bps"],
                    "tx_bps": _last_net["tx_bps"],
                })


def _sampler_loop():
    _sample_hw(allow_brief_sleep=False)
    time.sleep(0.4)
    _sample_hw(allow_brief_sleep=False)
    while True:
        time.sleep(10)
        try:
            _sample_hw(allow_brief_sleep=False)
        except Exception:
            pass


def traffic():
    now_tm = time.localtime()
    today_str = time.strftime("%Y-%m-%d", now_tm)
    out = {
        "iface": None, "quota_bytes": QUOTA_BYTES, "used_bytes": None,
        "month_rx": None, "month_tx": None, "today_rx": None, "today_tx": None,
        "days": [], "series_5m": [], "rate_rx_bps": None, "rate_tx_bps": None,
        "vnstat_since": None, "server_date": today_str,
        "server_tz": time.strftime("%Z", now_tm) or "UTC",
    }
    try:
        d = json.loads(run(["vnstat", "--json"]))
        ifaces = [i for i in d.get("interfaces", []) if i.get("name") != "lo"]
        if ifaces:
            i = ifaces[0]
            t = i["traffic"]
            out["iface"] = i["name"]
            c = i.get("created", {}).get("date", {})
            if c:
                out["vnstat_since"] = f"{c['year']:04d}-{c['month']:02d}-{c['day']:02d}"
            months = t.get("month") or []
            cur_month = next(
                (m for m in reversed(months)
                 if m.get("date", {}).get("year") == now_tm.tm_year
                 and m.get("date", {}).get("month") == now_tm.tm_mon),
                None,
            )
            if cur_month:
                out["month_rx"] = cur_month.get("rx")
                out["month_tx"] = cur_month.get("tx")
                if out["month_rx"] is not None and out["month_tx"] is not None:
                    out["used_bytes"] = out["month_rx"] + out["month_tx"]
            days = t.get("day") or []
            out["days"] = [
                {"date": f"{x['date']['year']:04d}-{x['date']['month']:02d}-{x['date']['day']:02d}",
                 "rx": x["rx"], "tx": x["tx"]}
                for x in days[-30:]
            ]
            today_entry = next((x for x in out["days"] if x["date"] == today_str), None)
            if today_entry:
                out["today_rx"], out["today_tx"] = today_entry["rx"], today_entry["tx"]
            out["series_5m"] = [
                {"ts": x["timestamp"], "rx": x["rx"], "tx": x["tx"]}
                for x in (t.get("fiveminute") or [])[-72:]
                if x.get("timestamp") is not None
            ]
    except Exception:
        pass

    if not out["iface"]:
        out["iface"] = default_iface()

    _sample_hw(iface=out["iface"], allow_brief_sleep=True)
    with _hw_lock:
        if _last_net["iface"] == out["iface"]:
            out["rate_rx_bps"] = _last_net["rx_bps"]
            out["rate_tx_bps"] = _last_net["tx_bps"]
    return out


def exit_info():
    import urllib.request
    now = time.time()
    ms = _exit["probe_ms"]
    probe_at = _exit["probe_at"]
    if now - _exit["probe_at"] >= 30 or ms is None:
        ms = None
        try:
            t0 = time.time()
            with socket.create_connection(("1.1.1.1", 443), timeout=3):
                ms = round((time.time() - t0) * 1000)
        except Exception:
            pass
        probe_at = now
        _exit.update(probe_at=probe_at, probe_ms=ms)

    ip = _exit["ip"]
    if now - _exit["ip_at"] >= 600 or not ip:
        ip = None
        for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
            try:
                ip = urllib.request.urlopen(url, timeout=4).read().decode().strip()
                if ip:
                    break
            except Exception:
                ip = None
        _exit.update(ip_at=now, ip=ip)

    return ip, ms, int(probe_at) if probe_at else None


def tcp_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            return True
    except Exception:
        return False


def udp_listening(port):
    hexport = f"{port:04X}"
    for f in ("/proc/net/udp", "/proc/net/udp6"):
        try:
            with open(f) as fh:
                for line in fh.readlines()[1:]:
                    local = line.split()[1]
                    if local.rsplit(":", 1)[-1] == hexport:
                        return True
        except Exception:
            pass
    return False


def _parse_systemd_ts(ts):
    if not ts:
        return None
    for fmt, utc in (("%a %Y-%m-%d %H:%M:%S UTC", True), ("%a %Y-%m-%d %H:%M:%S %Z", False)):
        try:
            tm = time.strptime(ts, fmt)
            return int(calendar.timegm(tm) if utc else time.mktime(tm))
        except Exception:
            pass
    return None


def services():
    names = [s for s, _ in SERVICES]
    env = {**os.environ, "TZ": "UTC", "LC_ALL": "C"}
    out = run(
        ["systemctl", "show", *names, "-p", "Id,LoadState,ActiveState,SubState,ActiveEnterTimestamp"],
        env=env,
    )
    blocks, cur = {}, {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if cur.get("Id"):
                blocks[cur["Id"].removesuffix(".service")] = cur
            cur = {}
        elif "=" in line:
            k, v = line.split("=", 1)
            cur[k] = v
    res = []
    for name, port in SERVICES:
        b = blocks.get(name, {})
        since = _parse_systemd_ts(b.get("ActiveEnterTimestamp", ""))
        res.append({
            "name": name, "port": port,
            "load": b.get("LoadState", "unknown"),
            "active": b.get("ActiveState", "unknown"),
            "sub": b.get("SubState", ""), "since": since,
        })
    return res


def _read_localagent_state():
    try:
        with open(LOCALAGENT_STATE_FILE) as fh:
            d = json.load(fh)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_localagent_state(last_online_at, version=""):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = LOCALAGENT_STATE_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({"last_online_at": last_online_at, "version": version}, fh)
        os.replace(tmp, LOCALAGENT_STATE_FILE)
    except Exception:
        pass


def localagent_status():
    now = time.time()
    state = _read_localagent_state()
    last_online_at = state.get("last_online_at")
    try:
        with open(LOCALAGENT_FILE) as fh:
            d = json.load(fh)
        probe_ts = int(d["ts"]) if d.get("ts") is not None else None
        bridge_ok = bool(d.get("bridge_ok"))
        comfy_ok = bool(d.get("comfy_ok"))
        version = str(d.get("bridge_version") or "")
        pid = d.get("bridge_pid")
        err = str(d.get("error") or "").strip()
        age = max(0, int(now - probe_ts)) if probe_ts is not None else None
        stale = (probe_ts is None) or (age > 180)
        online = bridge_ok and not stale
        if online:
            if not last_online_at or probe_ts - int(last_online_at) >= 15:
                _write_localagent_state(probe_ts, version)
            last_online_at = probe_ts
        return {
            "available": True,
            "online": online,
            "status": "unknown" if stale else "online" if online else "offline",
            "bridge_ok": bridge_ok,
            "comfy_ok": comfy_ok and not stale,
            "bridge_version": version,
            "bridge_pid": pid,
            "probe_at": probe_ts,
            "age_s": age,
            "last_online_at": last_online_at,
            "stale": stale,
            "error": "" if online else (f"心跳已过期（{age}s 前）" if stale and probe_ts else err),
        }
    except Exception:
        return {
            "available": False,
            "online": False,
            "status": "unknown",
            "bridge_ok": False,
            "comfy_ok": False,
            "bridge_version": "",
            "bridge_pid": None,
            "probe_at": None,
            "age_s": None,
            "last_online_at": last_online_at,
            "stale": True,
            "error": "localagent-local.json 未接入或不可读",
        }


def agents():
    ly = localagent_status()
    try:
        st = os.stat(AGENTS_FILE)
        with open(AGENTS_FILE) as fh:
            d = json.load(fh)
        raw_list = list(d.get("agents", []))
        available = True
        updated_at = int(st.st_mtime)
        company = d.get("company")
    except Exception:
        raw_list = []
        available = False
        updated_at = None
        company = None

    enriched = []
    seen_local = False
    for a in raw_list:
        item = dict(a)
        if item.get("status") in ("running", "working", "in_progress", "busy"):
            observed = _parse_ts(item.get("runtime_updated_at") or item.get("probe_at") or item.get("updated_at"))
            if not observed or not 0 <= time.time() - observed <= ACTIVITY_TTL:
                item.update(status="unknown", task="运行回报缺失或已过期")
        if item.get("id") == "localagent-local":
            seen_local = True
            _apply_localagent_fields(item, ly)
        enriched.append(item)

    if not seen_local and ly["available"]:
        item = {"id": "localagent-local", "name": "本机LocalAgent", "role": "GPU dsh 本地执行", "source": "本机心跳 · LocalAgent主动推送"}
        _apply_localagent_fields(item, ly)
        enriched.append(item)

    return {
        "available": available or ly["available"],
        "updated_at": updated_at,
        "company": company or "Owner Agent 办公室",
        "list": enriched,
    }, ly


def _apply_localagent_fields(item, ly):
    comfy_lbl = "ComfyUI在线" if ly["comfy_ok"] else "ComfyUI未运行"
    item["online"] = ly["online"]
    item["probe_at"] = ly["probe_at"]
    item["last_online_at"] = ly["last_online_at"]
    item["updated_at"] = ly["probe_at"]
    item["comfy_ok"] = ly["comfy_ok"]
    item["stale"] = ly["stale"]
    if ly["online"]:
        item["status"] = "online"
        ver = f" v{ly['bridge_version']}" if ly["bridge_version"] else ""
        item["task"] = f"本机桥在线{ver} · {comfy_lbl}"
        item["error"] = ""
    elif not ly["available"]:
        item["status"] = "unknown"
        item["task"] = "状态推送未接入"
        item["error"] = ly["error"]
    elif ly["stale"]:
        item["status"] = "unknown"
        age_txt = f"{ly['age_s']}s 前" if ly["age_s"] is not None else "未知"
        item["task"] = f"未知 · 心跳已过期（{age_txt}）"
        item["error"] = ly["error"] or "push stale"
    else:
        item["status"] = "offline"
        item["task"] = f"本机桥离线（100.64.0.10:3081 不通） · {comfy_lbl}"
        item["error"] = ly["error"]


def system():
    mem = _read_mem_quick()
    try:
        sv = os.statvfs("/")
        disk = {"total": sv.f_blocks * sv.f_frsize, "free": sv.f_bavail * sv.f_frsize}
    except Exception:
        disk = {"total": None, "free": None}
    try:
        with open("/proc/uptime") as fh:
            uptime = float(fh.read().split()[0])
    except Exception:
        uptime = None
    tcp_inuse = None
    tcp_tw = None
    udp_inuse = None
    try:
        with open("/proc/net/sockstat") as fh:
            for line in fh:
                parts = line.split()
                if line.startswith("TCP:"):
                    if "inuse" in parts:
                        tcp_inuse = int(parts[parts.index("inuse") + 1])
                    if "tw" in parts:
                        tcp_tw = int(parts[parts.index("tw") + 1])
                elif line.startswith("UDP:") and "inuse" in parts:
                    udp_inuse = int(parts[parts.index("inuse") + 1])
    except Exception:
        pass

    st = _read_static_sys()
    with _hw_lock:
        cpu_usage_pct = _last_cpu["usage_pct"]
        cpu_breakdown = _last_cpu["breakdown"]
        cpu_cores = list(_last_cpu["cores"])
        net_snap = dict(_last_net)
        history = list(_sys_history)

    return {
        "hostname": socket.gethostname(),
        "uptime_s": uptime,
        "load": list(os.getloadavg()),
        "cpu": os.cpu_count(),
        "cpu_usage_pct": cpu_usage_pct,
        "cpu_breakdown": cpu_breakdown,
        "cpu_cores": cpu_cores,
        "cpu_model": st.get("cpu_model"),
        "os_name": st.get("os_name"),
        "kernel": st.get("kernel"),
        "mem_total": mem.get("MemTotal"),
        "mem_avail": mem.get("MemAvailable"),
        "mem_buffers": mem.get("Buffers"),
        "mem_cached": mem.get("Cached"),
        "swap_total": mem.get("SwapTotal"),
        "swap_free": mem.get("SwapFree"),
        "disk": disk,
        "tcp_inuse": tcp_inuse,
        "tcp_tw": tcp_tw,
        "udp_inuse": udp_inuse,
        "net": net_snap,
        "history": history,
    }


# ---------------- Ensemble Tasks (delegated to TaskEngine) ----------------

_task_engine_lock = threading.Lock()
_task_engine = None


def set_task_engine(engine):
    global _task_engine
    with _task_engine_lock:
        _task_engine = engine


def _get_task_engine():
    global _task_engine
    with _task_engine_lock:
        if (
            _task_engine is None
            or _task_engine.data_dir != DATA_DIR
            or _task_engine.tasks_file != TASKS_FILE
            or _task_engine.events_db != EVENTS_DB
            or _task_engine.audit_log != TASK_AUDIT_LOG
            or _task_engine.worker_token_file != LOCALAGENT_HEARTBEAT_TOKEN_FILE
            or _task_engine.muse_token_file != MUSE_TOKEN_FILE
        ):
            _task_engine = TaskEngine(
                data_dir=DATA_DIR,
                tasks_file=TASKS_FILE,
                events_db=EVENTS_DB,
                audit_log=TASK_AUDIT_LOG,
                worker_token_file=LOCALAGENT_HEARTBEAT_TOKEN_FILE,
                muse_token_file=MUSE_TOKEN_FILE,
            )
        return _task_engine


def read_tasks(since_rev=None):
    """Read /var/lib/concerto-console/tasks.json dynamically via TaskEngine."""
    return _get_task_engine().read_tasks(since_rev=since_rev)


# ---------------- Concerto Ensemble (Registry + Bus + Orchestrator) ----------------

_ensemble_lock = threading.Lock()
_registry = None
_marketplace_store = None
_bus = EventBus()
_orchestrator = None
_sse_lock = threading.Lock()
_sse_active_conns = 0


def _get_bus():
    return _bus


def _get_registry():
    global _registry
    with _ensemble_lock:
        if _registry is None or _registry.data_dir != DATA_DIR:
            _registry = Registry(DATA_DIR)
        return _registry


def _get_marketplace():
    global _marketplace_store
    target_path = os.path.join(DATA_DIR, "marketplace.json")
    with _ensemble_lock:
        if _marketplace_store is None or _marketplace_store.path != target_path:
            _marketplace_store = MarketplaceStore(target_path)
        return _marketplace_store


def _get_orchestrator():
    global _orchestrator
    reg = _get_registry()
    eng = _get_task_engine()
    pub = os.environ.get("CONCERTO_PUBLIC_URL", CONCERTO_PUBLIC_URL).rstrip("/")
    with _ensemble_lock:
        if (
            _orchestrator is None
            or _orchestrator.registry is not reg
            or _orchestrator.engine is not eng
            or _orchestrator.public_url != pub
        ):
            _orchestrator = EnsembleOrchestrator(reg, eng, _bus, public_url=pub)
        return _orchestrator


def _detect_image_magic(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None, None


def _render_join_doc(inv, raw_token, base_url):
    exp_str = datetime.fromtimestamp(int(inv["expires_at"]), tz=_CST_TZ).strftime("%Y-%m-%d %H:%M CST")
    try:
        with open(_JOIN_TEMPLATE_PATH, "r", encoding="utf-8") as fh:
            tpl = fh.read()
    except OSError:
        tpl = (
            "# Concerto 合奏接入\n\n"
            "POST {BASE}/agent-api/register with invite `{INVITE}` (preset `{PRESET}`).\n"
            "Runner: {BASE}/agent-api/runner.py\n"
        )
    return (
        tpl.replace("{BASE}", base_url)
        .replace("{INVITE}", raw_token)
        .replace("{PRESET}", inv.get("preset_kind") or "generic")
        .replace("{LABEL}", inv.get("label") or "无备注")
        .replace("{EXPIRES_AT}", exp_str)
    )



# ---------------- Notes SQLite Store ----------------

def _ensure_notes_db():
    global _notes_ready
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(NOTES_DB, timeout=5.0)
    conn.row_factory = sqlite3.Row
    if not _notes_ready:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                tag TEXT NOT NULL DEFAULT '',
                pinned INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )"""
        )
        conn.commit()
        _notes_ready = True
    return conn


def _row_to_note(r):
    return {
        "id": r["id"],
        "content": r["content"],
        "tag": r["tag"],
        "pinned": bool(r["pinned"]),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def list_notes(q="", tag=""):
    with _notes_lock:
        try:
            conn = _ensure_notes_db()
        except Exception as e:
            return {"notes": [], "total": 0, "tags": [], "error": str(e)}
        try:
            clauses, params = [], []
            if q:
                clauses.append("content LIKE ?")
                params.append(f"%{q}%")
            if tag:
                clauses.append("tag = ?")
                params.append(tag)
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = conn.execute(
                f"SELECT id, content, tag, pinned, created_at, updated_at FROM notes{where} "
                "ORDER BY pinned DESC, created_at DESC, id DESC",
                params,
            ).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
            tag_rows = conn.execute(
                "SELECT DISTINCT tag FROM notes WHERE tag != '' ORDER BY tag ASC"
            ).fetchall()
            return {
                "notes": [_row_to_note(r) for r in rows],
                "total": total,
                "tags": [r["tag"] for r in tag_rows],
            }
        finally:
            conn.close()


def create_note(content, tag=""):
    text = str(content or "").strip()
    if not text:
        return None, (400, "笔记内容不能为空")
    if len(text) > MAX_NOTE_CHARS:
        return None, (400, f"单条笔记不能超过 {MAX_NOTE_CHARS} 字")
    clean_tag = str(tag or "").strip()[:32]
    now = int(time.time())
    with _notes_lock:
        conn = _ensure_notes_db()
        try:
            cur = conn.execute(
                "INSERT INTO notes (content, tag, pinned, created_at, updated_at) VALUES (?, ?, 0, ?, ?)",
                (text, clean_tag, now, now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT id, content, tag, pinned, created_at, updated_at FROM notes WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
            return _row_to_note(row), None
        finally:
            conn.close()


def update_note(note_id, fields):
    with _notes_lock:
        conn = _ensure_notes_db()
        try:
            row = conn.execute(
                "SELECT id, content, tag, pinned, created_at, updated_at FROM notes WHERE id = ?",
                (note_id,),
            ).fetchone()
            if not row:
                return None, (404, "笔记不存在")
            content = row["content"]
            tag = row["tag"]
            pinned = row["pinned"]
            if "content" in fields:
                text = str(fields["content"] or "").strip()
                if not text:
                    return None, (400, "笔记内容不能为空")
                if len(text) > MAX_NOTE_CHARS:
                    return None, (400, f"单条笔记不能超过 {MAX_NOTE_CHARS} 字")
                content = text
            if "tag" in fields:
                tag = str(fields["tag"] or "").strip()[:32]
            if "pinned" in fields:
                pinned = 1 if fields["pinned"] else 0
            now = int(time.time())
            conn.execute(
                "UPDATE notes SET content = ?, tag = ?, pinned = ?, updated_at = ? WHERE id = ?",
                (content, tag, pinned, now, note_id),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT id, content, tag, pinned, created_at, updated_at FROM notes WHERE id = ?",
                (note_id,),
            ).fetchone()
            return _row_to_note(updated), None
        finally:
            conn.close()


def delete_note(note_id):
    with _notes_lock:
        conn = _ensure_notes_db()
        try:
            cur = conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            conn.commit()
            if cur.rowcount == 0:
                return False
            return True
        finally:
            conn.close()


def notes_count():
    with _notes_lock:
        if not os.path.exists(NOTES_DB):
            return 0
        try:
            conn = _ensure_notes_db()
            try:
                return int(conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0])
            finally:
                conn.close()
        except Exception:
            return None


# ---------------- Shared Files (/srv/share) ----------------

def _ensure_share_root():
    if not os.path.isdir(SHARE_ROOT):
        os.makedirs(SHARE_ROOT, exist_ok=True)


def safe_share_path(rel_path):
    """Resolve rel_path strictly inside SHARE_ROOT, rejecting traversal and external symlinks."""
    _ensure_share_root()
    raw = str(rel_path or "").replace("\\", "/").strip()
    if "\x00" in raw:
        raise PermissionError("非法空字符路径")
    parts = [p for p in raw.split("/") if p]
    for p in parts:
        if p in (".", ".."):
            raise PermissionError("禁止路径穿越")
    joined = os.path.join(SHARE_ROOT, *parts) if parts else SHARE_ROOT
    resolved = os.path.realpath(joined)
    if resolved != SHARE_ROOT and not resolved.startswith(SHARE_ROOT + os.sep):
        raise PermissionError("禁止访问根目录之外的路径")
    clean_rel = "/".join(parts)
    return resolved, clean_rel


def validate_entry_name(name):
    s = str(name or "").strip()
    if not s or s in (".", ".."):
        raise ValueError("名称不能为空或为 . / ..")
    if "/" in s or "\\" in s or "\x00" in s or any(ord(ch) < 32 for ch in s):
        raise ValueError("文件名包含非法字符")
    if s.startswith(".upload-") and s.endswith(".tmp"):
        raise ValueError("保留临时文件名")
    if len(s.encode("utf-8")) > 200:
        raise ValueError("文件名过长")
    return s


def list_share_dir(rel_path=""):
    resolved, clean_rel = safe_share_path(rel_path)
    if not os.path.exists(resolved):
        raise FileNotFoundError("目录不存在")
    if not os.path.isdir(resolved):
        raise NotADirectoryError("目标不是目录")
    entries = []
    with os.scandir(resolved) as it:
        for entry in it:
            if entry.name.startswith(".upload-") and entry.name.endswith(".tmp"):
                continue
            try:
                target_real = os.path.realpath(entry.path)
                if target_real != SHARE_ROOT and not target_real.startswith(SHARE_ROOT + os.sep):
                    continue
                is_dir = entry.is_dir(follow_symlinks=True)
                st = entry.stat(follow_symlinks=True)
                mime, _ = mimetypes.guess_type(entry.name)
                rel_child = f"{clean_rel}/{entry.name}" if clean_rel else entry.name
                entries.append({
                    "name": entry.name,
                    "path": rel_child,
                    "is_dir": is_dir,
                    "size": 0 if is_dir else st.st_size,
                    "mtime": int(st.st_mtime),
                    "mime": "inode/directory" if is_dir else (mime or "application/octet-stream"),
                })
            except OSError:
                continue
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    parent = "/".join(clean_rel.split("/")[:-1]) if clean_rel else ""
    try:
        sv = os.statvfs(SHARE_ROOT)
        disk = {"total": sv.f_blocks * sv.f_frsize, "free": sv.f_bavail * sv.f_frsize}
    except Exception:
        disk = {"total": None, "free": None}
    return {
        "root": "/srv/share",
        "path": clean_rel,
        "parent": parent,
        "entries": entries,
        "disk": disk,
    }


def share_root_count():
    try:
        _ensure_share_root()
        cnt = 0
        with os.scandir(SHARE_ROOT) as it:
            for entry in it:
                if entry.name.startswith(".upload-") and entry.name.endswith(".tmp"):
                    continue
                cnt += 1
        return cnt
    except Exception:
        return None


def _current_user(headers):
    cookie = headers.get("Cookie", "")
    for item in cookie.split(";"):
        part = item.strip()
        if part.startswith("sso=") and "." in part[4:]:
            raw = part[4:].split(".", 1)[0]
            try:
                pad = "=" * ((4 - len(raw) % 4) % 4)
                data = json.loads(base64.urlsafe_b64decode(raw + pad))
                if data.get("u"):
                    return str(data["u"])
            except Exception:
                pass
    return "owner"


def collect(user="owner"):
    now = time.time()
    with _cache_lock:
        if _cache["data"] and now - _cache["at"] < 5:
            snap = dict(_cache["data"])
            snap["user"] = user
            snap["counts"] = {"notes": notes_count(), "files": share_root_count()}
            return snap
    ip, ms, probe_at = exit_info()
    svc = services()
    sing = next((s for s in svc if s["name"] == "sing-box"), {})
    ag, ly = agents()
    data = {
        "generated_at": int(now),
        "user": user,
        "traffic": traffic(),
        "nodes": [
            {"id": "reality", "name": "VLESS · Reality", "port": 443, "proto": "tcp",
             "listening": tcp_open(443), "service_active": sing.get("active"),
             "service_load": sing.get("load"), "exit_ip": ip, "probe_ms": ms, "probe_at": probe_at},
            {"id": "hy2", "name": "Hysteria2", "port": 8443, "proto": "udp",
             "listening": udp_listening(8443), "service_active": sing.get("active"),
             "service_load": sing.get("load"), "exit_ip": ip, "probe_ms": ms, "probe_at": probe_at},
        ],
        "agents": ag,
        "localagent": ly,
        "services": svc,
        "system": system(),
        "counts": {"notes": notes_count(), "files": share_root_count()},
    }
    with _cache_lock:
        _cache.update(at=now, data=data)
    return data


# ---------------- Event queue & task mutations live in server/task_engine.py ----------------


# ---------------- HTTP Handler ----------------

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self, max_bytes=MAX_JSON_BYTES):
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return None, (411, "缺少 Content-Length")
        try:
            length = int(raw_len)
        except ValueError:
            return None, (400, "无效的 Content-Length")
        if length < 0 or length > max_bytes:
            return None, (413, "请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            return None, (400, "JSON 格式错误")
        if not isinstance(data, dict):
            return None, (400, "请求体必须为 JSON 对象")
        return data, None

    def _require_owner_sso(self, path, audit_forbidden_verify=False):
        """Strict Owner SSO check for verify/approve/pause endpoints."""
        ctx = _cookie_ctx(self.headers, self.client_address[0])
        if TaskEngine.auth_owner(ctx):
            _touch_device(ctx, path)
            return ctx
        eng = _get_task_engine()
        token_role = eng.auth_token_role(self.headers)
        if token_role:
            if audit_forbidden_verify:
                eng._append_audit(
                    event_id="",
                    task_id=unquote(path.split("/")[3]) if len(path.split("/")) > 3 else None,
                    event_type="task.verified",
                    actor_role=token_role,
                    source="token-endpoint",
                    outcome="security_violation",
                    reason="token-only attempt on SSO-only verify endpoint",
                )
            self._send_json(403, {"error": "仅 Owner 本人 SSO 可执行此操作", "code": "FORBIDDEN_VERIFIER"})
            return None
        self._send_json(401, {"error": "需要有效 Owner SSO 会话"})
        return None

    def _handle_events_get(self, qs):
        eng = _get_task_engine()
        role = eng.auth_token_role(self.headers)
        if role not in ("muse", "worker"):
            self._send_json(401, {"error": "bad localagent token"})
            return
        status = (qs.get("status") or ["pending"])[0]
        limit = (qs.get("limit") or ["50"])[0]
        claim_raw = str((qs.get("claim") or ["0"])[0]).strip().lower()
        claim = claim_raw in ("1", "true", "yes")
        consumer = (qs.get("consumer") or qs.get("consumerId") or [""])[0]
        lease_sec = (qs.get("lease_sec") or qs.get("leaseSec") or ["180"])[0]
        code, payload = eng.get_events(
            status=status,
            limit=limit,
            claim=claim,
            consumer=consumer,
            lease_sec=lease_sec,
        )
        self._send_json(code, payload)

    def _handle_event_post(self):
        eng = _get_task_engine()
        role = eng.auth_token_role(self.headers)
        if role not in ("muse", "worker"):
            self._send_json(401, {"error": "bad localagent token"})
            return
        data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        code, payload = eng.ingest_event(data, actor_role=role)
        if code == 200 and payload.get("taskUpdated") and not payload.get("duplicate"):
            _get_bus().publish("tasks")
            _get_bus().publish("agents")
            if role == "worker":
                tid = payload["taskId"]
                task = next((row for row in eng.read_tasks()["tasks"] if row["id"] == tid), None)
                if task:
                    source = {"name": task["assignee"]}
                    kind = EVENT_TYPE_ALIASES.get(data.get("eventType") or data.get("event_type"))
                    payload["watcher"] = _get_orchestrator().on_task_event(source, tid, kind, task["summary"])
        self._send_json(code, payload)

    def _handle_events_ack(self):
        eng = _get_task_engine()
        role = eng.auth_token_role(self.headers)
        if role not in ("muse", "worker"):
            self._send_json(401, {"error": "bad localagent token"})
            return
        data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        ids = data.get("eventIds")
        if ids is None and "eventId" in data:
            ids = [data.get("eventId")]
        code, payload = eng.ack_events(ids)
        self._send_json(code, payload)

    def _handle_task_dispatch(self, path):
        eng = _get_task_engine()
        ctx = _cookie_ctx(self.headers, self.client_address[0])
        if TaskEngine.auth_owner(ctx):
            _touch_device(ctx, path)
            role = "owner"
        else:
            role = eng.auth_token_role(self.headers)
            if role is None:
                self._send_json(401, {"error": "需要有效 Muse token 或 Owner SSO 会话"})
                return
            if role != "muse":
                self._send_json(403, {"error": f"角色 {role} 无权派单", "code": "FORBIDDEN_ACTOR"})
                return
        data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        code, payload = eng.dispatch_task(data, actor_role=role)
        if code == 200:
            _get_bus().publish("tasks")
        self._send_json(code, payload)

    def _handle_task_verify(self, path, task_id):
        if not self._require_owner_sso(path, audit_forbidden_verify=True):
            return
        data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        code, payload = _get_task_engine().owner_verify(task_id, data.get("action", "verify"), data)
        if code == 200:
            _get_bus().publish("tasks")
        self._send_json(code, payload)

    def _handle_task_approve(self, path, task_id):
        if not self._require_owner_sso(path):
            return
        data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        code, payload = _get_task_engine().owner_approve(
            task_id,
            data.get("prompt_id") or data.get("promptId"),
            data.get("option_id") or data.get("optionId"),
            note=data.get("note", ""),
            expected_revision=data.get("expected_revision"),
        )
        if code == 200:
            _get_bus().publish("tasks")
        self._send_json(code, payload)

    def _handle_task_pause(self, path, task_id):
        if not self._require_owner_sso(path):
            return
        data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        code, payload = _get_task_engine().owner_pause(
            task_id,
            action=data.get("action", "pause"),
            reason=data.get("reason", ""),
            expected_revision=data.get("expected_revision"),
        )
        if code == 200:
            _get_bus().publish("tasks")
        self._send_json(code, payload)

    def _handle_logout(self):
        self.send_response(302)
        self.send_header(
            "Set-Cookie",
            "sso=; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Path=/; Domain=.example.com; HttpOnly; Secure; SameSite=Lax",
        )
        self.send_header(
            "Set-Cookie",
            "sso=; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Path=/; HttpOnly; Secure; SameSite=Lax",
        )
        self.send_header("Location", "/sso/login?next=/")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle_localagent_heartbeat(self):
        """PC bridge heartbeat push (replaces container probe, 2026-12-26).

        Auth: X-LocalAgent-Token / X-Worker-Token header vs token file; nginx exempts
        only this exact path from SSO. Returns pending_commands for PC bridge.
        """
        eng = _get_task_engine()
        if eng.auth_token_role(self.headers) not in ("worker", "muse"):
            self._send_json(401, {"error": "bad heartbeat token"})
            return
        data, err = self._read_json()
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        payload = {
            "ts": int(time.time()),
            "bridge_ok": bool(data.get("bridge_ok", True)),
            "bridge_version": str(data.get("bridge_version") or "")[:32],
            "bridge_pid": data.get("bridge_pid"),
            "comfy_ok": bool(data.get("comfy_ok", False)),
            "error": str(data.get("error") or "")[:200],
            "source": "pc-heartbeat",
        }
        try:
            os.makedirs(os.path.dirname(LOCALAGENT_FILE), exist_ok=True)
            tmp = LOCALAGENT_FILE + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp, LOCALAGENT_FILE)
        except Exception as e:
            self._send_json(500, {"error": str(e)})
            return
        ack_cmd_ids = data.get("ack_command_ids") or data.get("ackCommandIds") or []
        pending_commands = eng.pop_pending_commands(target="pc-bridge", ack_ids=ack_cmd_ids)
        self._send_json(200, {"ok": True, "ts": payload["ts"], "pending_commands": pending_commands})

    def _proxy_bot(self, method, path):
        """Proxy /api/bot/* to 云LocalAgent bot service (127.0.0.1:18111), SSO already gated by nginx."""
        import urllib.error
        import urllib.request

        body = None
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 8192:
                self._send_json(413, {"error": "请求体大小不合法"})
                return
            body = self.rfile.read(length)
        req = urllib.request.Request(
            f"http://127.0.0.1:18111{path}",
            data=body,
            method=method,
            headers={
                "Content-Type": "application/json",
                "X-Real-IP": self.headers.get("X-Real-IP") or self.client_address[0],
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=130) as resp:
                self._send_json(resp.status, json.loads(resp.read().decode("utf-8")))
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode("utf-8"))
            except Exception:
                payload = {"error": f"云LocalAgent bot 返回 HTTP {e.code}"}
            self._send_json(e.code, payload)
        except Exception:
            self._send_json(502, {"error": "云LocalAgent bot 服务未响应"})

    def _send_text(self, code, text, content_type="text/plain; charset=utf-8"):
        raw = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _public_base_url(self):
        return os.environ.get("CONCERTO_PUBLIC_URL", CONCERTO_PUBLIC_URL).rstrip("/")

    def _auth_bearer_agent(self, require_active=True, require_scope=None):
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.lower().startswith("bearer "):
            self._send_json(401, {"error": "缺少 Agent Bearer Token", "code": "UNAUTHORIZED"})
            return None
        tok = auth[7:].strip()
        agent = _get_registry().auth_agent(tok)
        if not agent:
            self._send_json(401, {"error": "Agent Token 无效或成员已被禁用", "code": "UNAUTHORIZED"})
            return None
        if require_active and agent["status"] != "active":
            self._send_json(403, {"error": "成员待维护者审批，暂不可调用业务接口", "code": "PENDING_APPROVAL"})
            return None
        if is_muse(agent) and (require_scope in ("chat:read", "chat:post") or self.path.startswith("/agent-api/inbox")):
            self._send_json(403, {"error": "Muse 不加入合奏频道"})
            return None
        if require_scope and require_scope not in (agent.get("scopes") or []):
            self._send_json(403, {"error": f"缺少权限 scope: {require_scope}", "code": "FORBIDDEN_SCOPE"})
            return None
        return agent

    def _handle_join_get(self, raw_token, qs):
        reg = _get_registry()
        inv, err = reg.peek_invite(raw_token)
        want_json = (qs.get("format") or [""])[0].strip().lower() == "json"
        if err or not inv:
            if want_json:
                self._send_json(410, {"error": "邀请链接无效、已过期或已使用", "code": err or "INVALID_INVITE"})
            else:
                self._send_text(
                    410,
                    "# 邀请链接已失效\n\n该一次性邀请链接不存在、已过期、已被使用或已撤销。请联系维护者重新生成。\n",
                    "text/markdown; charset=utf-8",
                )
            return
        base_url = self._public_base_url()
        if want_json:
            self._send_json(
                200,
                {
                    "base": base_url,
                    "invite": raw_token,
                    "preset": inv.get("preset_kind") or "generic",
                    "label": inv.get("label") or "",
                    "expires_at": inv["expires_at"],
                    "register_url": f"{base_url}/agent-api/register",
                    "runner_url": f"{base_url}/agent-api/runner.py",
                    "endpoints": {
                        "me": f"{base_url}/agent-api/me",
                        "inbox": f"{base_url}/agent-api/inbox",
                        "inbox_ack": f"{base_url}/agent-api/inbox/ack",
                        "tasks": f"{base_url}/agent-api/tasks",
                        "messages": f"{base_url}/agent-api/messages",
                    },
                },
            )
            return
        doc = _render_join_doc(inv, raw_token, base_url)
        self._send_text(200, doc, "text/markdown; charset=utf-8")

    def _handle_agent_api_get(self, path, qs):
        if path.startswith("/agent-api/media/"):
            if self._auth_bearer_agent(require_scope="chat:read"):
                chat_media.serve(self, DATA_DIR, path[len("/agent-api/media/"):])
            return
        if path == "/agent-api/runner.py":
            try:
                with open(_RUNNER_SCRIPT_PATH, "r", encoding="utf-8") as fh:
                    code_txt = fh.read()
                self._send_text(200, code_txt, "text/x-python; charset=utf-8")
            except OSError:
                self._send_json(404, {"error": "runner script missing"})
            return

        if path == "/agent-api/me":
            agent = self._auth_bearer_agent(require_active=False)
            if not agent:
                return
            self._send_json(200, {"agent": agent})
            return

        if path == "/agent-api/inbox":
            agent = self._auth_bearer_agent(require_active=True)
            if not agent:
                return
            try:
                wait_sec = max(0, min(int((qs.get("wait") or ["0"])[0]), 25))
            except ValueError:
                wait_sec = 0
            try:
                limit = max(1, min(int((qs.get("limit") or ["10"])[0]), 50))
            except ValueError:
                limit = 10
            reg = _get_registry()
            bus = _get_bus()
            deadline = time.time() + wait_sec
            items = reg.pull_inbox(agent["id"], limit=limit)
            seq = bus.seq
            while not items and time.time() < deadline:
                rem = max(0.05, min(2.0, deadline - time.time()))
                seq, _ = bus.wait(seq, timeout=rem)
                items = reg.pull_inbox(agent["id"], limit=limit)
            if items:
                bus.publish("agents")
            self._send_json(200, {"items": items})
            return

        if path == "/agent-api/tasks":
            agent = self._auth_bearer_agent(require_active=True, require_scope="tasks:read")
            if not agent:
                return
            snap = read_tasks()
            tasks = [t for t in (snap.get("tasks") or []) if not t.get("hidden")]
            mine = str((qs.get("mine") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
            if mine:
                nm = agent["name"].strip().lower()
                tasks = [t for t in tasks if str(t.get("assignee") or "").strip().lower() == nm]
            self._send_json(200, {"revision": snap.get("revision", 0), "tasks": tasks, "total": len(tasks)})
            return

        if path == "/agent-api/messages":
            agent = self._auth_bearer_agent(require_active=True, require_scope="chat:read")
            if not agent:
                return
            ch = (qs.get("channel") or ["lobby"])[0]
            since_id = (qs.get("since_id") or ["0"])[0]
            limit = (qs.get("limit") or ["100"])[0]
            msgs = _get_registry().list_messages(channel=ch, since_id=since_id, limit=limit)
            self._send_json(200, {"channel": ch, "messages": msgs})
            return

        self._send_json(404, {"error": "Not found"})

    def _handle_agent_api_post(self, path):
        if path == "/agent-api/register":
            orch = _get_orchestrator()
            ip = _client_ip(self.headers, self.client_address[0])
            allowed, retry_after = orch.check_register_rate(ip)
            if not allowed:
                self._send_json(429, {"error": f"注册请求过于频繁，请 {retry_after} 秒后再试", "code": "RATE_LIMITED"})
                return
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            agent, raw_token, reg_err = _get_registry().register_agent(
                raw_invite=data.get("invite"),
                name=data.get("name"),
                kind=data.get("kind") or "generic",
                description=data.get("description") or "",
                capabilities=data.get("capabilities") or [],
                wake_url=data.get("wake_url") or "",
            )
            if reg_err:
                self._send_json(reg_err[0], {"error": reg_err[2], "code": reg_err[1]})
                return
            _get_bus().publish("agents")
            self._send_json(
                201,
                {
                    "agent_id": agent["id"],
                    "name": agent["name"],
                    "token": raw_token,
                    "status": agent["status"],
                },
            )
            return

        if path == "/agent-api/inbox/ack":
            agent = self._auth_bearer_agent(require_active=True)
            if not agent:
                return
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            ids = data.get("ids") if isinstance(data.get("ids"), list) else []
            acked = _get_registry().ack_inbox(agent["id"], ids)
            _get_bus().publish("agents")
            self._send_json(200, {"ok": True, "acked": acked})
            return

        if path == "/agent-api/messages":
            agent = self._auth_bearer_agent(require_active=True, require_scope="chat:post")
            if not agent:
                return
            orch = _get_orchestrator()
            allowed, retry_after = orch.check_chat_rate(agent["id"])
            if not allowed:
                self._send_json(429, {"error": f"发言超过频次上限，请 {retry_after} 秒后再试", "code": "RATE_LIMITED"})
                return
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            hop = 0
            reply_to = data.get("reply_to_inbox")
            if reply_to is not None:
                item = _get_registry().get_inbox_item(reply_to, agent_id=agent["id"])
                if item:
                    hop = int(item.get("hop") or 0)
            ch = str(data.get("channel") or "lobby").strip() or "lobby"
            msg, woken, m_err = orch.handle_new_message(
                channel=ch,
                author_kind="agent",
                author_id=agent["id"],
                author_name=agent["name"],
                body=data.get("body") or "",
                hop=hop,
            )
            if m_err:
                self._send_json(m_err[0], {"error": m_err[2], "code": m_err[1]})
                return
            self._send_json(201, {"message": msg, "woken": woken})
            return

        m_act = re.fullmatch(r"/agent-api/tasks/([^/]+)/(claim|progress|complete|blocked|started|idle)", path)
        if m_act or path == "/agent-api/status":
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            state = str(data.get("status", ""))
            tid = unquote(m_act[1]) if m_act else str(data.get("task_id") or "")
            act = m_act[2] if m_act else {"running": "started", "idle": "idle", "done": "complete",
                                        "blocked": "blocked"}.get(state)
            if (not act or (not m_act and not str(data.get("summary") or "").strip())
                    or not isinstance(data.get("summary", ""), str)
                    or not isinstance(data.get("blocker", ""), str)):
                self._send_json(400, {"error": "需提交 running / idle / blocked / done 和一句话 summary"})
                return
            scope = {"claim": "tasks:claim", "complete": "tasks:complete"}.get(act, "tasks:progress")
            agent = self._auth_bearer_agent(require_scope=scope)
            if not agent:
                return
            summary = one_line(data.get("summary"))
            blocker = one_line(data.get("blocker"))
            if not tid:
                report = save_report(_get_registry(), agent, state, summary, blocker)
                _get_bus().publish("agents")
                watcher = None
                if state in ("blocked", "done") and not is_muse(agent):
                    watcher = _get_orchestrator().notify_watcher(agent, f"{agent['name']} · {state} · {blocker or summary}")
                self._send_json(200, {"activity": report, "watcher": watcher})
                return
            if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", tid):
                self._send_json(400, {"error": "无效的任务 ID"})
                return
            etype = {"claim": "task.accepted", "complete": "task.submitted"}.get(act, "task." + act)
            eng = _get_task_engine()
            snap = eng.read_tasks()
            target_task = None
            for t in snap.get("tasks") or []:
                if str(t.get("id")) == tid:
                    target_task = t
                    break
            if target_task is None:
                self._send_json(404, {"error": f"任务 {tid} 不存在", "code": "TASK_NOT_FOUND"})
                return
            if str(target_task.get("assignee") or "").strip().lower() != agent["name"].strip().lower():
                self._send_json(403, {"error": "仅能操作指派给自己的任务", "code": "NOT_ASSIGNEE"})
                return
            ident = data.get("event_id")
            if ident is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{1,80}", str(ident)):
                self._send_json(400, {"error": "event_id 格式错误"})
                return
            eid = f"{agent['id']}_{ident if ident is not None else uuid.uuid4().hex}"
            ev = {
                "eventId": eid,
                "eventType": etype,
                "taskId": tid,
                "source": agent["name"],
                "summary": summary,
                "blocker": blocker,
            }
            for opt_k in ("attempt", "occurred_at", "artifacts", "evidence_url", "evidence_label", "no_artifact_reason", "note", "tools", "expected_revision"):
                if opt_k in data and data[opt_k] is not None:
                    ev[opt_k] = data[opt_k]
            code, payload = eng.ingest_event(ev, actor_role="worker")
            if code == 200 and payload.get("taskUpdated") and not payload.get("duplicate"):
                payload["watcher"] = _get_orchestrator().on_task_event(agent, tid, etype, (blocker or summary) if act == "blocked" else summary)
            self._send_json(code, payload)
            return

        if path == "/agent-api/marketplace/event":
            actor = _get_task_engine().auth_token_role(self.headers)
            if not actor:
                agent = self._auth_bearer_agent(require_scope="tasks:progress")
                if not agent:
                    return
                actor = agent["name"]
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            try:
                code, resp = _get_marketplace().handle_bot_event(data, actor=actor)
            except (OSError, ValueError, TypeError):
                self._send_json(503, {"error": "办公室存档不可用，未完成写入"})
                return
            if code in (200, 201):
                _get_bus().publish("marketplace")
            self._send_json(code, resp)
            return

        self._send_json(404, {"error": "Not found"})

    def _handle_marketplace_get(self, path, ctx):
        if not ctx:
            self._send_json(401, {"error": "需要有效 SSO 会话"})
            return
        if path == "/api/marketplace":
            self._send_json(200, _get_marketplace().get_snapshot())
            return
        self._send_json(404, {"error": "Not found"})

    def _handle_marketplace_post(self, path):
        ctx = _cookie_ctx(self.headers, self.client_address[0])
        if not ctx:
            self._send_json(401, {"error": "需要有效 SSO 会话"})
            return
        actor = ctx.get("user") or "owner"
        data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        store = _get_marketplace()

        if path == "/api/marketplace/orders":
            code, resp = store.upsert_order(data, actor=actor)
        elif path == "/api/marketplace/alerts":
            code, resp = store.raise_alert(data, actor=actor)
        else:
            m_ord = re.fullmatch(r"/api/marketplace/orders/([^/]+)/stage", path)
            m_st = re.fullmatch(r"/api/marketplace/stations/([^/]+)", path)
            m_al = re.fullmatch(r"/api/marketplace/alerts/([^/]+)/ack", path)
            if m_ord:
                payload = dict(data) if isinstance(data, dict) else {}
                payload["order_id"] = unquote(m_ord.group(1))
                code, resp = store.upsert_order(payload, actor=actor)
            elif m_st:
                code, resp = store.update_station(unquote(m_st.group(1)), data, actor=actor)
            elif m_al:
                code, resp = store.ack_alert(unquote(m_al.group(1)), actor=actor)
            else:
                self._send_json(404, {"error": "Not found"})
                return

        if code in (200, 201):
            _get_bus().publish("marketplace")
        self._send_json(code, resp)

    def _handle_sse_stream(self):
        global _sse_active_conns
        ctx = _cookie_ctx(self.headers, self.client_address[0])
        if not ctx:
            self._send_json(401, {"error": "需要有效 SSO 会话"})
            return
        with _sse_lock:
            if _sse_active_conns >= MAX_SSE_CONNS:
                self._send_json(503, {"error": "SSE 连接数已达上限"})
                return
            _sse_active_conns += 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            bus = _get_bus()
            seq = bus.seq
            try:
                last_mtime = os.stat(TASKS_FILE).st_mtime_ns if os.path.exists(TASKS_FILE) else 0
            except OSError:
                last_mtime = 0
            self.wfile.write(b'event: hello\ndata: {"ok":true}\n\n')
            self.wfile.flush()
            last_ping = time.time()

            while True:
                new_seq, kinds = bus.wait(seq, timeout=2.0)
                emitted = set()
                if new_seq > seq:
                    seq = new_seq
                    for k in kinds:
                        if k in ("tasks", "chat", "agents", "marketplace") and k not in emitted:
                            emitted.add(k)
                            msg = f'event: {k}\ndata: {{"seq":{seq}}}\n\n'.encode("utf-8")
                            self.wfile.write(msg)
                            self.wfile.flush()
                try:
                    cur_mtime = os.stat(TASKS_FILE).st_mtime_ns if os.path.exists(TASKS_FILE) else 0
                except OSError:
                    cur_mtime = 0
                if cur_mtime != last_mtime:
                    last_mtime = cur_mtime
                    if "tasks" not in emitted:
                        self.wfile.write(f'event: tasks\ndata: {{"seq":{seq}}}\n\n'.encode("utf-8"))
                        self.wfile.flush()
                now = time.time()
                if now - last_ping >= 15.0:
                    last_ping = now
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with _sse_lock:
                _sse_active_conns = max(0, _sse_active_conns - 1)

    def _handle_owner_ensemble_get(self, path, qs, ctx):
        if not ctx:
            self._send_json(401, {"error": "需要有效 SSO 会话"})
            return
        _touch_device(ctx, path)
        reg = _get_registry()

        if path == "/api/agents":
            self._send_json(200, roster(reg, read_tasks()["tasks"]))
            return

        if path == "/api/agents/invites":
            self._send_json(200, {"invites": reg.list_invites()})
            return

        m_av = re.fullmatch(r"/api/agents/(ag_[a-f0-9]{8})/avatar", path)
        if m_av:
            aid = m_av.group(1)
            av_dir = os.path.join(DATA_DIR, "avatars")
            for ext, mime in (("png", "image/png"), ("jpg", "image/jpeg"), ("webp", "image/webp")):
                fp = os.path.join(av_dir, f"{aid}.{ext}")
                if os.path.isfile(fp):
                    with open(fp, "rb") as fh:
                        raw = fh.read()
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Cache-Control", "private, max-age=3600")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
            self._send_json(404, {"error": "头像不存在"})
            return

        if path == "/api/settings/project-brief":
            self._send_json(200, {"project_brief": reg.get_setting("project_brief", "")})
            return

        if path.startswith("/api/chat/media/"):
            chat_media.serve(self, DATA_DIR, path[len("/api/chat/media/"):])
            return
        if path == "/api/chat/channels":
            snap = read_tasks()
            channels = reg.list_channels(tasks_list=snap.get("tasks") or [])
            self._send_json(200, {"channels": channels})
            return

        if path == "/api/chat/messages":
            ch = (qs.get("channel") or ["lobby"])[0]
            since_id = (qs.get("since_id") or ["0"])[0]
            limit = (qs.get("limit") or ["100"])[0]
            msgs = reg.list_messages(channel=ch, since_id=since_id, limit=limit)
            self._send_json(200, {"channel": ch, "messages": msgs})
            return

        self._send_json(404, {"error": "Not found"})

    def _handle_owner_ensemble_post(self, path):
        ctx = _cookie_ctx(self.headers, self.client_address[0])
        if not ctx:
            self._send_json(401, {"error": "需要有效 SSO 会话"})
            return
        _touch_device(ctx, path)
        reg = _get_registry()
        orch = _get_orchestrator()

        if path == "/api/agents/watcher":
            data, err = self._read_json(512)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            ident = data.get("agent_id")
            agent = reg.resolve_agent(ident) if isinstance(ident, str) and ident else None
            if ident != "" and (not agent or not can_chat(agent)):
                self._send_json(400, {"error": "请选择已激活且有频道读取权限的维护者"})
                return
            reg.set_setting("watcher", agent["id"] if agent else "")
            _get_bus().publish("agents")
            self._send_json(200, {"ok": True})
            return

        if path == "/api/chat/media":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= chat_media.MAX_SIZE:
                    self._send_json(413, {"error": "单个附件必须在 24 MiB 以内"})
                    return
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("上传未完成")
                self._send_json(201, chat_media.store(DATA_DIR, raw))
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if path == "/api/agents/invites":
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            inv = reg.create_invite(
                label=data.get("label") or "",
                preset_kind=data.get("preset_kind") or "generic",
                ttl_hours=data.get("ttl_hours", 24),
            )
            url = f"{self._public_base_url()}/join/{inv['token']}"
            paste_text = f"请阅读并严格按说明接入 Concerto 合奏：{url}"
            _get_bus().publish("agents")
            self._send_json(
                201,
                {
                    "token_id": inv["token_id"],
                    "url": url,
                    "paste_text": paste_text,
                    "label": inv["label"],
                    "preset_kind": inv["preset_kind"],
                    "expires_at": inv["expires_at"],
                },
            )
            return

        m_rev = re.fullmatch(r"/api/agents/invites/([a-f0-9]{12})/revoke", path)
        if m_rev:
            ok = reg.revoke_invite(m_rev.group(1))
            if not ok:
                self._send_json(404, {"error": "邀请不存在或已使用"})
                return
            _get_bus().publish("agents")
            self._send_json(200, {"ok": True})
            return

        m_av = re.fullmatch(r"/api/agents/(ag_[a-f0-9]{8})/avatar", path)
        if m_av:
            aid = m_av.group(1)
            if not reg.get_agent(aid):
                self._send_json(404, {"error": "成员不存在"})
                return
            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype:
                data, err = self._read_json(int(MAX_AVATAR_BYTES * 1.45))
                if err:
                    self._send_json(err[0], {"error": err[1]})
                    return
                b64 = str(data.get("data_base64") or "")
                if "," in b64 and b64.startswith("data:"):
                    b64 = b64.split(",", 1)[1]
                try:
                    raw = base64.b64decode(b64, validate=True)
                except Exception:
                    self._send_json(400, {"error": "无效的 base64 图片数据"})
                    return
            else:
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_json(400, {"error": "无效的 Content-Length"})
                    return
                if length <= 0 or length > MAX_AVATAR_BYTES:
                    self._send_json(413, {"error": "头像大小需在 1B–1MB 之间"})
                    return
                raw = self.rfile.read(length)
            if len(raw) > MAX_AVATAR_BYTES:
                self._send_json(413, {"error": "头像超过 1MB 上限"})
                return
            ext, _ = _detect_image_magic(raw)
            if not ext:
                self._send_json(400, {"error": "仅支持 PNG / JPEG / WebP 图片"})
                return
            av_dir = os.path.join(DATA_DIR, "avatars")
            os.makedirs(av_dir, exist_ok=True)
            for old_ext in ("png", "jpg", "webp"):
                old_p = os.path.join(av_dir, f"{aid}.{old_ext}")
                if old_ext != ext and os.path.exists(old_p):
                    try:
                        os.unlink(old_p)
                    except OSError:
                        pass
            dst = os.path.join(av_dir, f"{aid}.{ext}")
            tmp = dst + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(raw)
            os.replace(tmp, dst)
            avatar_url = f"/api/agents/{aid}/avatar?v={int(time.time())}"
            updated, uerr = reg.update_agent(aid, avatar=avatar_url)
            if uerr:
                self._send_json(uerr[0], {"error": uerr[2]})
                return
            _get_bus().publish("agents")
            self._send_json(200, {"agent": updated, "avatar": avatar_url})
            return

        m_ag_act = re.fullmatch(r"/api/agents/(ag_[a-f0-9]{8})/(approve|disable|rotate-token)", path)
        if m_ag_act:
            aid, act = m_ag_act.group(1), m_ag_act.group(2)
            if act == "approve":
                data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
                if err:
                    self._send_json(err[0], {"error": err[1]})
                    return
                allowed_keys = ("name", "kind", "description", "avatar", "role", "capabilities", "scopes", "memory_mode", "persona", "wake_method", "wake_url")
                overrides = {k: data[k] for k in allowed_keys if k in data}
                ag, uerr = reg.approve_agent(aid, **overrides)
                if uerr:
                    self._send_json(uerr[0], {"error": uerr[2], "code": uerr[1]})
                    return
                _get_bus().publish("agents")
                self._send_json(200, {"agent": ag})
                return
            if act == "disable":
                ag, uerr = reg.disable_agent(aid)
                if uerr:
                    self._send_json(uerr[0], {"error": uerr[2], "code": uerr[1]})
                    return
                _get_bus().publish("agents")
                self._send_json(200, {"agent": ag})
                return
            ag, raw_tok, uerr = reg.rotate_token(aid)
            if uerr:
                self._send_json(uerr[0], {"error": uerr[2], "code": uerr[1]})
                return
            _get_bus().publish("agents")
            self._send_json(200, {"agent": ag, "token": raw_tok})
            return

        m_ag_upd = re.fullmatch(r"/api/agents/(ag_[a-f0-9]{8})", path)
        if m_ag_upd:
            aid = m_ag_upd.group(1)
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            allowed_keys = ("name", "kind", "description", "avatar", "role", "capabilities", "scopes", "memory_mode", "persona", "wake_method", "wake_url", "status")
            fields = {k: data[k] for k in allowed_keys if k in data}
            ag, uerr = reg.update_agent(aid, **fields)
            if uerr:
                self._send_json(uerr[0], {"error": uerr[2], "code": uerr[1]})
                return
            _get_bus().publish("agents")
            self._send_json(200, {"agent": ag})
            return

        if path == "/api/settings/project-brief":
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            brief = str(data.get("project_brief") or "")[:20000]
            reg.set_setting("project_brief", brief)
            _get_bus().publish("agents")
            self._send_json(200, {"project_brief": brief})
            return

        if path == "/api/chat/messages":
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            ch = str(data.get("channel") or "lobby").strip() or "lobby"
            keys = data.get("attachments", [])
            if not isinstance(keys, list) or len(keys) > 4:
                self._send_json(400, {"error": "每条消息最多四个附件"})
                return
            try:
                media = [chat_media.resolve(DATA_DIR, key)[1] for key in keys]
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            msg, woken, m_err = orch.handle_new_message(
                channel=ch,
                attachments=media,
                author_kind="owner",
                author_id="owner",
                author_name="Owner",
                body=data.get("body") or ("[附件]" if media else ""),
                hop=0,
            )
            if m_err:
                self._send_json(m_err[0], {"error": m_err[2], "code": m_err[1]})
                return
            self._send_json(201, {"message": msg, "woken": woken})
            return

        m_asgn = re.fullmatch(r"/api/tasks/([^/]+)/assign", path)
        if m_asgn:
            tid = unquote(m_asgn.group(1))
            if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", tid):
                self._send_json(400, {"error": "无效的任务 ID"})
                return
            data, err = self._read_json(MAX_LOCALAGENT_EVENT_BYTES)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            aid = data.get("agent_id") or data.get("agent")
            agent = reg.resolve_agent(aid)
            if not agent:
                self._send_json(404, {"error": "目标成员不存在"})
                return
            if agent["status"] != "active":
                self._send_json(409, {"error": f"成员 {agent['name']} 尚未批准激活", "code": "AGENT_NOT_ACTIVE"})
                return
            code, resp = orch.assign_task_to_agent(
                tid,
                agent,
                title_override=data.get("title"),
                extra=data,
            )
            self._send_json(code, resp)
            return

        self._send_json(404, {"error": "Not found"})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        # Public & Agent-Token routes MUST dispatch before Owner routes
        if path.startswith("/join/"):
            raw_token = unquote(path[len("/join/"):]).strip("/")
            self._handle_join_get(raw_token, qs)
            return
        if path.startswith("/agent-api/"):
            self._handle_agent_api_get(path, qs)
            return
        if path == "/api/triggers":
            if self._require_owner_sso(path):
                self._send_json(200, {"triggers": _get_registry().latest_triggers()})
            return
        if path == "/api/opsbridge":
            if self._require_owner_sso(path):
                self._send_json(200, get_opsbridge())
            return
        if path == "/api/quota":
            if self._require_owner_sso(path):
                self._send_json(200, get_quota((qs.get("limit") or ["60"])[0]))
            return
        if path == "/api/stream":
            self._handle_sse_stream()
            return

        ctx = _cookie_ctx(self.headers, self.client_address[0])

        if path == "/api/marketplace" or path.startswith("/api/marketplace/"):
            try:
                self._handle_marketplace_get(path, ctx)
            except (OSError, ValueError, TypeError):
                self._send_json(503, {"error": "办公室存档不可读，状态未知"})
            return

        if (
            path == "/api/agents"
            or path.startswith("/api/agents/")
            or path == "/api/settings/project-brief"
            or path.startswith("/api/chat/")
        ):
            self._handle_owner_ensemble_get(path, qs, ctx)
            return

        if path in ("/api/devices", "/api/login-log"):
            if not ctx:
                self._send_json(401, {"error": "需要有效 SSO 会话"})
                return
            _touch_device(ctx, path)
            if path == "/api/devices":
                self._send_json(200, _devices_response(ctx, (qs.get("scope") or ["all"])[0]))
            else:
                self._send_json(200, _login_log_response(qs))
            return
        if path in ("/api/clash/devices", "/api/clash/known-devices"):
            if not ctx:
                self._send_json(401, {"error": "需要有效 SSO 会话"})
                return
            _touch_device(ctx, path)
            if path == "/api/clash/devices":
                force = (qs.get("refresh") or ["0"])[0] == "1"
                self._send_json(200, _collect_clash_devices(force=force))
            else:
                store = _load_clash_known_store()
                self._send_json(200, {"devices": store["devices"], "updated_at": store["updated_at"]})
            return
        if path == "/api/nat/traffic":
            if not ctx:
                self._send_json(401, {"error": "需要有效 SSO 会话"})
                return
            _touch_device(ctx, path)
            force = (qs.get("refresh") or ["0"])[0] == "1"
            self._send_json(200, _collect_nat_traffic(force=force))
            return
        if path.startswith('/api/') and path != '/api/localagent/heartbeat' and ctx:
            _touch_device(ctx, path)

        if path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return

        if path == "/api/status":
            self._send_json(200, collect(_current_user(self.headers)))
            return

        if path == "/api/tasks":
            since_rev_raw = (qs.get("since_rev") or [None])[0]
            self._send_json(200, read_tasks(since_rev=since_rev_raw))
            return

        if path in ("/api/localagent/events", "/api/events"):
            self._handle_events_get(qs)
            return

        if path.startswith("/api/bot/"):
            self._proxy_bot("GET", path)
            return

        if path == "/api/logout":
            self._handle_logout()
            return

        if path == "/api/notes":
            q = (qs.get("q") or [""])[0].strip()
            tag = (qs.get("tag") or [""])[0].strip()
            self._send_json(200, list_notes(q=q, tag=tag))
            return

        if path == "/api/files":
            rel = unquote((qs.get("path") or [""])[0])
            try:
                self._send_json(200, list_share_dir(rel))
            except PermissionError as e:
                self._send_json(403, {"error": str(e)})
            except FileNotFoundError as e:
                self._send_json(404, {"error": str(e)})
            except NotADirectoryError as e:
                self._send_json(400, {"error": str(e)})
            return

        if path == "/api/files/download":
            rel = unquote((qs.get("path") or [""])[0])
            inline = (qs.get("inline") or ["0"])[0] == "1"
            try:
                resolved, _ = safe_share_path(rel)
                if resolved == SHARE_ROOT or not os.path.exists(resolved):
                    self._send_json(404, {"error": "文件不存在"})
                    return
                if not os.path.isfile(resolved):
                    self._send_json(400, {"error": "不支持直接下载目录"})
                    return
                size = os.path.getsize(resolved)
                fname = os.path.basename(resolved)
                mime, _ = mimetypes.guess_type(fname)
                allow_inline = inline and (mime in SAFE_INLINE_MIMES) and size <= 4 * 1024 * 1024
                if allow_inline:
                    ctype = f"{mime}; charset=utf-8" if mime.startswith("text/") or mime == "application/json" else mime
                    disp = "inline"
                else:
                    ctype = "application/octet-stream"
                    ascii_name = re.sub(r'[^A-Za-z0-9._-]', "_", fname) or "download"
                    disp = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(fname)}'
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", disp)
                self.send_header("Content-Length", str(size))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(resolved, "rb") as fh:
                    while True:
                        chunk = fh.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except PermissionError as e:
                self._send_json(403, {"error": str(e)})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/quota/report":
            expected = read_secret()
            supplied = self.headers.get("X-Quota-Secret", "")
            if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
                self._send_json(401, {"error": "额度上报鉴权失败"})
                return
            data, err = self._read_json(1024)
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            try:
                record = report_official(data)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            self._send_json(201, {"record": record})
            return

        # Agent-Token / public register routes MUST dispatch before Owner routes
        if path.startswith("/agent-api/"):
            self._handle_agent_api_post(path)
            return

        if path == "/api/marketplace" or path.startswith("/api/marketplace/"):
            try:
                self._handle_marketplace_post(path)
            except (OSError, ValueError, TypeError):
                self._send_json(503, {"error": "办公室存档不可用，未完成写入"})
            return

        if (
            path == "/api/agents/invites"
            or path.startswith("/api/agents/")
            or path == "/api/settings/project-brief"
            or path.startswith("/api/chat/")
            or re.fullmatch(r"/api/tasks/[^/]+/assign", path)
        ):
            self._handle_owner_ensemble_post(path)
            return

        if path == "/api/logout":
            self._handle_logout()
            return

        if path == "/api/localagent/heartbeat":
            self._handle_localagent_heartbeat()
            return

        if path in ("/api/localagent/event", "/api/events"):
            self._handle_event_post()
            return

        if path in ("/api/localagent/events/ack", "/api/events/ack"):
            self._handle_events_ack()
            return

        if path == "/api/tasks":
            self._handle_task_dispatch(path)
            return

        m_task = re.fullmatch(r"/api/tasks/([^/]+)/(verify|approve|pause)", path)
        if m_task:
            tid = unquote(m_task.group(1))
            if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", tid):
                self._send_json(400, {"error": "无效的任务 ID"})
                return
            action = m_task.group(2)
            if action == "verify":
                self._handle_task_verify(path, tid)
            elif action == "approve":
                self._handle_task_approve(path, tid)
            else:
                self._handle_task_pause(path, tid)
            return

        if path.startswith("/api/bot/"):
            self._proxy_bot("POST", path)
            return

        if path == "/api/clash/known-devices":
            if not self._require_owner_sso(path):
                return
            data, err = self._read_json()
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            entry, c_err = _create_clash_known_device(data)
            if c_err:
                self._send_json(c_err[0], {"error": c_err[1]})
                return
            self._send_json(201, {"device": entry})
            return

        if path == "/api/notes":
            data, err = self._read_json()
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            note, n_err = create_note(data.get("content"), data.get("tag", ""))
            if n_err:
                self._send_json(n_err[0], {"error": n_err[1]})
                return
            self._send_json(201, {"note": note})
            return

        if path == "/api/files/mkdir":
            data, err = self._read_json()
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            try:
                parent_dir, parent_rel = safe_share_path(data.get("dir", ""))
                if not os.path.isdir(parent_dir):
                    self._send_json(404, {"error": "父目录不存在"})
                    return
                name = validate_entry_name(data.get("name", ""))
                target, target_rel = safe_share_path(f"{parent_rel}/{name}" if parent_rel else name)
                if os.path.exists(target):
                    self._send_json(409, {"error": "同名文件或目录已存在"})
                    return
                os.mkdir(target)
                self._send_json(201, {"dir": {"name": name, "path": target_rel, "is_dir": True}})
            except PermissionError as e:
                self._send_json(403, {"error": str(e)})
            except ValueError as e:
                self._send_json(400, {"error": str(e)})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        if path == "/api/files/upload":
            dir_rel = unquote((qs.get("dir") or [""])[0])
            raw_name = unquote((qs.get("name") or [""])[0])
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(411, {"error": "缺少 Content-Length"})
                return
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(400, {"error": "无效的 Content-Length"})
                return
            if length < 0 or length > MAX_UPLOAD_BYTES:
                self._send_json(413, {"error": f"文件大小超过上限（{MAX_UPLOAD_BYTES // (1024 * 1024)} MB）"})
                return
            tmp_path = None
            try:
                parent_dir, parent_rel = safe_share_path(dir_rel)
                if not os.path.isdir(parent_dir):
                    self._send_json(404, {"error": "目标目录不存在"})
                    return
                name = validate_entry_name(raw_name)
                target, target_rel = safe_share_path(f"{parent_rel}/{name}" if parent_rel else name)
                if os.path.isdir(target):
                    self._send_json(409, {"error": "同名目录已存在"})
                    return
                tmp_name = f".upload-{os.getpid()}-{threading.get_ident()}-{int(time.time() * 1000)}.tmp"
                tmp_path = os.path.join(parent_dir, tmp_name)
                remaining = length
                with open(tmp_path, "wb") as fh:
                    while remaining > 0:
                        chunk = self.rfile.read(min(65536, remaining))
                        if not chunk:
                            raise IOError("上传连接中断")
                        fh.write(chunk)
                        remaining -= len(chunk)
                os.replace(tmp_path, target)
                tmp_path = None
                st = os.stat(target)
                self._send_json(201, {
                    "file": {
                        "name": name,
                        "path": target_rel,
                        "is_dir": False,
                        "size": st.st_size,
                        "mtime": int(st.st_mtime),
                    }
                })
            except PermissionError as e:
                self._send_json(403, {"error": str(e)})
            except ValueError as e:
                self._send_json(400, {"error": str(e)})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            return

        self._send_json(404, {"error": "Not found"})

    def do_PATCH(self):
        parsed = urlparse(self.path)
        m_clash = re.fullmatch(r"/api/clash/known-devices/([A-Za-z0-9._-]{1,64})", parsed.path)
        if m_clash:
            if not self._require_owner_sso(parsed.path):
                return
            data, err = self._read_json()
            if err:
                self._send_json(err[0], {"error": err[1]})
                return
            entry, u_err = _update_clash_known_device(m_clash.group(1), data)
            if u_err:
                self._send_json(u_err[0], {"error": u_err[1]})
                return
            self._send_json(200, {"device": entry})
            return
        m = re.fullmatch(r"/api/notes/(\d+)", parsed.path)
        if not m:
            self._send_json(404, {"error": "Not found"})
            return
        data, err = self._read_json()
        if err:
            self._send_json(err[0], {"error": err[1]})
            return
        note, n_err = update_note(int(m.group(1)), data)
        if n_err:
            self._send_json(n_err[0], {"error": n_err[1]})
            return
        self._send_json(200, {"note": note})

    def do_DELETE(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        m_clash = re.fullmatch(r"/api/clash/known-devices/([A-Za-z0-9._-]{1,64})", parsed.path)
        if m_clash:
            if not self._require_owner_sso(parsed.path):
                return
            dev_id = m_clash.group(1)
            if not _delete_clash_known_device(dev_id):
                self._send_json(404, {"error": "已知设备不存在"})
                return
            self._send_json(200, {"deleted": dev_id})
            return

        m = re.fullmatch(r"/api/notes/(\d+)", parsed.path)
        if m:
            note_id = int(m.group(1))
            if not delete_note(note_id):
                self._send_json(404, {"error": "笔记不存在"})
                return
            self._send_json(200, {"deleted": note_id})
            return

        if parsed.path == "/api/files":
            rel = unquote((qs.get("path") or [""])[0])
            try:
                resolved, clean_rel = safe_share_path(rel)
                if not clean_rel or resolved == SHARE_ROOT:
                    self._send_json(403, {"error": "禁止删除共享根目录"})
                    return
                if not os.path.lexists(resolved):
                    self._send_json(404, {"error": "目标不存在"})
                    return
                if os.path.isdir(resolved) and not os.path.islink(resolved):
                    try:
                        os.rmdir(resolved)
                    except OSError:
                        self._send_json(409, {"error": "文件夹非空，请先删除内部文件"})
                        return
                else:
                    os.unlink(resolved)
                self._send_json(200, {"deleted": clean_rel})
            except PermissionError as e:
                self._send_json(403, {"error": str(e)})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        self._send_json(404, {"error": "Not found"})

    def log_message(self, *a):
        pass


def create_server(host="127.0.0.1", port=PORT, start_sampler=True):
    if start_sampler:
        t = threading.Thread(target=_sampler_loop, daemon=True)
        t.start()
        t_nat = threading.Thread(target=_nat_traffic_loop, daemon=True)
        t_nat.start()
    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    return srv


if __name__ == "__main__":
    create_server("127.0.0.1", PORT, start_sampler=True).serve_forever()
