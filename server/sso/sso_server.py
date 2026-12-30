#!/usr/bin/env python3
import base64
import hashlib
import hmac
import html
import json
import secrets
import threading
import time
import urllib.request
import ipaddress
import os
import re
import signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

CONFIG = os.environ.get('SSO_CONFIG', '/etc/sso/config.json')
SSO_PORT = int(os.environ.get('SSO_PORT', '19090'))
SSO_COOKIE_DOMAIN = os.environ.get('SSO_COOKIE_DOMAIN', '').strip().lower()
RATE_LIMIT = 10
RATE_WINDOW = 300
FAILURE_DELAY = 0.75
STATE_TTL = 600
LOCK = threading.Lock()
with open(CONFIG) as f:
    C = json.load(f)
RATE = {}
STATES = {}
STATE_DIR = os.environ.get('SSO_STATE_DIR', '/var/lib/sso')
SESSIONS_FILE = os.path.join(STATE_DIR, 'sessions.json')
LOGIN_LOG = os.path.join(STATE_DIR, 'login.log.jsonl')
LOG_MAX_BYTES = int(os.environ.get('SSO_LOG_MAX_BYTES', '5242880'))
LOG_BACKUPS = 5
SESSION_LOCK = threading.RLock()
SESSIONS = {}

def _client_ip(handler):
    peer = handler.client_address[0]
    if peer in ('127.0.0.1', '::1'):
        for hdr in ('X-Forwarded-For', 'X-Real-IP'):
            raw = (handler.headers.get(hdr) or '').strip()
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

def _clean_ua(value):
    value = re.sub(r'[\x00-\x1f\x7f]', '', value or '')
    value = re.sub(r'(?i)(bearer\s+|token=|sso=)[^; ]+', '[redacted]', value)
    return value[:256]

def _ua_short(ua):
    low = ua.lower()
    if 'curl/' in low:
        m = re.search(r'curl/(\\d+(?:\\.\\d+)?)', ua, re.I); return ('CLI · curl ' + m.group(1) if m else 'CLI · curl', 'cli')
    if any(x in low for x in ('bot','spider','crawler')): return ('Bot / 抓取器','bot')
    if 'ipad' in low: osn, typ = 'iPadOS','tablet'
    elif 'iphone' in low: osn, typ = 'iOS','mobile'
    elif 'android' in low: osn, typ = 'Android', ('mobile' if 'mobile' in low else 'tablet')
    elif 'windows nt' in low: osn, typ = 'Windows','desktop'
    elif 'mac os x' in low or 'macintosh' in low: osn, typ = 'macOS','desktop'
    elif 'linux' in low: osn, typ = 'Linux','desktop'
    else: osn, typ = '', 'unknown'
    if re.search(r'Edg[AiOS]*/(\\d+)', ua): br = 'Edge ' + re.search(r'Edg[AiOS]*/(\\d+)', ua).group(1)
    elif re.search(r'OPR/(\\d+)', ua): br = 'Opera ' + re.search(r'OPR/(\\d+)', ua).group(1)
    elif re.search(r'(?:Firefox|FxiOS)/(\\d+)', ua): br = 'Firefox ' + re.search(r'(?:Firefox|FxiOS)/(\\d+)', ua).group(1)
    elif re.search(r'(?:Chrome|CriOS)/(\\d+)', ua): br = 'Chrome ' + re.search(r'(?:Chrome|CriOS)/(\\d+)', ua).group(1)
    elif re.search(r'Version/(\\d+(?:\\.\\d+)?).*Safari', ua): br = 'Safari ' + re.search(r'Version/(\\d+(?:\\.\\d+)?)', ua).group(1)
    elif 'safari/' in low: br = 'Safari'
    else: br = ''
    return (' · '.join(x for x in (osn, br) if x) or '未知设备', typ)

def _sid_from_cookie(value):
    try:
        raw, sig = value.split('.', 1); data = json.loads(base64.urlsafe_b64decode(raw + '==='))
        return data, data.get('sid') or ('lg' + hashlib.sha256(('wc-sso-sid-v1:' + sig).encode()).hexdigest()[:14])
    except Exception: return {}, None

def _save_sessions():
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True); os.chmod(STATE_DIR, 0o700)
    now = int(time.time())
    for sid, ent in list(SESSIONS.items()):
        if ent.get('expires_at', 0) <= now or (ent.get('revoked_at') or 0) < now - 86400: SESSIONS.pop(sid, None)
    tmp = SESSIONS_FILE + '.tmp'
    fd = os.open(tmp, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f: json.dump({'version':1,'updated_at':now,'sessions':SESSIONS}, f, ensure_ascii=False)
    os.chmod(tmp, 0o600); os.replace(tmp, SESSIONS_FILE); os.chmod(SESSIONS_FILE, 0o600)

def _load_sessions():
    try:
        with open(SESSIONS_FILE) as f: SESSIONS.update(json.load(f).get('sessions', {}))
    except Exception: pass

def _append_log(entry):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True); os.chmod(STATE_DIR, 0o700)
    with SESSION_LOCK:
        try:
            if os.path.exists(LOGIN_LOG) and os.path.getsize(LOGIN_LOG) >= LOG_MAX_BYTES:
                for i in range(LOG_BACKUPS, 0, -1):
                    src = LOGIN_LOG + ('.%d' % i if i > 1 else '')
                    dst = LOGIN_LOG + '.%d' % (i + 1)
                    if os.path.exists(src):
                        if i == LOG_BACKUPS: os.unlink(src)
                        else: os.replace(src, dst)
                os.replace(LOGIN_LOG, LOGIN_LOG + '.1')
            fd = os.open(LOGIN_LOG, os.O_WRONLY|os.O_CREAT|os.O_APPEND, 0o600)
            with os.fdopen(fd, 'a') as f: f.write(json.dumps(entry, ensure_ascii=False, separators=(',', ':')) + '\n')
            os.chmod(LOGIN_LOG, 0o600)
        except Exception: pass

def _audit(handler, event, result, account, reason_code, reason, sid=None):
    ua = _clean_ua(handler.headers.get('User-Agent','')); short, typ = _ua_short(ua)
    _append_log({'ts':int(time.time()),'event':event,'result':result,'account':account,'ip':_client_ip(handler),'ua':ua,'ua_short':short,'device_type':typ,'reason_code':reason_code,'reason':reason,'sid':sid,'host':(handler.headers.get('Host') or '')[:128]})


def valid_next(value):
    return value if value.startswith('/') and not value.startswith('//') and not value.startswith('/\\') else '/'


def hash_pw(password):
    salt = bytes.fromhex(C['salt'])
    return hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 210000)


def valid_cookie(value):
    try:
        raw, signature = value.split('.', 1)
        expected = hmac.new(bytes.fromhex(C['secret']), raw.encode(), hashlib.sha256).hexdigest()
        data = json.loads(base64.urlsafe_b64decode(raw + '==='))
        return hmac.compare_digest(signature, expected) and data.get('u') == 'owner' and data.get('exp', 0) > int(time.time())
    except Exception:
        return False


def make_cookie():
    raw = base64.urlsafe_b64encode(json.dumps({'u': 'owner', 'exp': int(time.time()) + 2592000, 'iat': int(time.time()), 'sid': secrets.token_hex(8)}, separators=(',', ':')).encode()).decode().rstrip('=')
    return raw + '.' + hmac.new(bytes.fromhex(C['secret']), raw.encode(), hashlib.sha256).hexdigest()


def cookie_attributes(host):
    hostname = (host or '').split(':', 1)[0].lower().rstrip('.')
    if SSO_COOKIE_DOMAIN:
        dom = SSO_COOKIE_DOMAIN.lstrip('.')
        if hostname == dom or hostname.endswith('.' + dom):
            return f'Max-Age=2592000; HttpOnly; Domain=.{dom}; Path=/; Secure; SameSite=Lax'
    if hostname == 'example.com' or hostname.endswith('.example.com'):
        return 'Max-Age=2592000; HttpOnly; Domain=.example.com; Path=/; Secure; SameSite=Lax'
    return 'Max-Age=2592000; HttpOnly; Path=/; SameSite=Lax'


def login_page(next_path='/', message='', locked_seconds=0):
    next_path = valid_next(next_path)
    safe_next = html.escape(next_path, quote=True)
    alert = ''
    if locked_seconds:
        alert = '<div class="alert" role="alert">尝试次数较多，请在 <strong>%d</strong> 秒后再试。</div>' % locked_seconds
    elif message:
        alert = '<div class="alert" role="alert">%s</div>' % html.escape(message)
    google = ('<a class="google" href="/sso/google?next=%s">使用 Google 登录</a>' % safe_next
              if C.get('google_client_id') and C.get('google_client_secret')
              else '')
    return '''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#080d1a">
<title>Concerto 合奏 · 登录</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg?v=fox-transparent">
<link rel="icon" type="image/png" sizes="64x64" href="/favicon.png?v=fox-transparent">
<style>
:root{
  color-scheme:dark;
  --bg-deep:#070b16;
  --bg-mid:#0d152a;
  --bg-glow:#18264a;
  --card-bg:rgba(13,20,40,0.78);
  --card-border:rgba(218,228,255,0.14);
  --ink:#f1f5ff;
  --ink-silver:#b9c6e4;
  --ink-muted:#8a98ba;
  --amber:#f5b55e;
  --amber-soft:#ffd694;
  --star-blue:#9dd2ff;
  --input-bg:rgba(6,10,22,0.68);
  --input-border:rgba(206,219,255,0.16);
  --danger-bg:rgba(168,42,74,0.22);
  --danger-border:rgba(255,148,172,0.34);
  --danger-ink:#ffd9e1;
}
*{box-sizing:border-box}
html,body{height:100%}
body{
  margin:0;
  min-height:100vh;
  min-height:100dvh;
  display:grid;
  place-items:center;
  padding:24px 18px;
  color:var(--ink);
  font-family:"Inter",system-ui,-apple-system,"PingFang SC","Segoe UI",sans-serif;
  background:
    radial-gradient(640px 420px at 18% 14%,rgba(157,210,255,0.13),transparent 65%),
    radial-gradient(520px 360px at 82% 18%,rgba(245,181,94,0.12),transparent 65%),
    radial-gradient(760px 520px at 50% 92%,rgba(34,52,102,0.38),transparent 70%),
    linear-gradient(160deg,var(--bg-deep) 0%,var(--bg-mid) 52%,#0a1022 100%);
  position:relative;
  overflow-x:hidden;
}
body::before{
  content:"";
  position:fixed;
  inset:0;
  pointer-events:none;
  opacity:0.78;
  background-image:
    radial-gradient(1.5px 1.5px at 12% 18%,#ffffff,transparent),
    radial-gradient(1.2px 1.2px at 26% 72%,#dbe7ff,transparent),
    radial-gradient(1.8px 1.8px at 38% 28%,var(--amber-soft),transparent),
    radial-gradient(1px 1px at 54% 12%,#eef4ff,transparent),
    radial-gradient(1.5px 1.5px at 68% 64%,#cfe3ff,transparent),
    radial-gradient(2px 2px at 79% 22%,var(--amber),transparent),
    radial-gradient(1.2px 1.2px at 88% 48%,#ffffff,transparent),
    radial-gradient(1px 1px at 19% 46%,#c7d8ff,transparent),
    radial-gradient(1.4px 1.4px at 8% 82%,var(--amber-soft),transparent),
    radial-gradient(1.2px 1.2px at 47% 84%,#dbe7ff,transparent),
    radial-gradient(1.6px 1.6px at 91% 79%,#d8e6ff,transparent),
    radial-gradient(1px 1px at 62% 39%,#ffffff,transparent);
}
.shell{
  position:relative;
  width:min(100%,416px);
  z-index:1;
}
.halo{
  position:absolute;
  inset:-28px -20px auto;
  height:180px;
  background:radial-gradient(ellipse at center,rgba(245,181,94,0.16) 0%,rgba(157,210,255,0.10) 42%,transparent 72%);
  filter:blur(18px);
  pointer-events:none;
}
.card{
  position:relative;
  padding:40px 34px 34px;
  border-radius:26px;
  border:1px solid var(--card-border);
  background:linear-gradient(180deg,rgba(20,30,58,0.82) 0%,var(--card-bg) 100%);
  backdrop-filter:blur(20px);
  -webkit-backdrop-filter:blur(20px);
  box-shadow:
    0 28px 80px rgba(0,0,0,0.52),
    0 2px 18px rgba(8,13,26,0.6),
    inset 0 1px 0 rgba(255,244,218,0.14);
}
.brand{
  display:flex;
  flex-direction:column;
  align-items:center;
  text-align:center;
  margin-bottom:28px;
}
.emblem{
  width:72px;
  height:72px;
  border-radius:22px;
  display:grid;
  place-items:center;
  margin-bottom:18px;
  background:
    radial-gradient(circle at 50% 35%,rgba(245,181,94,0.28),rgba(157,210,255,0.08) 65%,transparent 100%),
    rgba(9,14,28,0.72);
  border:1px solid rgba(255,222,168,0.28);
  box-shadow:
    0 12px 32px rgba(0,0,0,0.38),
    0 0 28px rgba(245,181,94,0.18),
    inset 0 1px 0 rgba(255,255,255,0.2);
}
.emblem img{
  width:52px;
  height:52px;
  display:block;
  filter:drop-shadow(0 4px 12px rgba(245,181,94,0.28));
}
.star-dot{
  display:inline-flex;
  align-items:center;
  gap:8px;
  margin-bottom:6px;
  font-size:11px;
  letter-spacing:0.16em;
  text-transform:uppercase;
  color:var(--amber-soft);
  opacity:0.88;
}
.star-dot::before,.star-dot::after{
  content:"";
  width:18px;
  height:1px;
  background:linear-gradient(90deg,transparent,rgba(245,181,94,0.55));
}
.star-dot::after{
  background:linear-gradient(90deg,rgba(245,181,94,0.55),transparent);
}
h1{
  margin:0;
  font-size:28px;
  line-height:1.22;
  font-weight:600;
  letter-spacing:0.01em;
  background:linear-gradient(120deg,#ffffff 18%,#dce8ff 64%,#ffd9a0 100%);
  -webkit-background-clip:text;
  background-clip:text;
  color:transparent;
}
.subtitle{
  margin:9px 0 0;
  color:var(--ink-silver);
  font-size:13.5px;
  line-height:1.45;
  letter-spacing:0.02em;
}
.alert{
  margin:0 0 18px;
  padding:11px 14px;
  border-radius:12px;
  border:1px solid var(--danger-border);
  background:var(--danger-bg);
  color:var(--danger-ink);
  font-size:13px;
  line-height:1.45;
}
label{
  display:block;
  margin:16px 0 7px;
  color:var(--ink-silver);
  font-size:12.5px;
  font-weight:500;
  letter-spacing:0.02em;
}
form label:first-of-type{margin-top:0}
input[type="text"],input[type="password"],input:not([type]){
  width:100%;
  height:48px;
  padding:0 15px;
  border:1px solid var(--input-border);
  border-radius:13px;
  background:var(--input-bg);
  color:var(--ink);
  font:inherit;
  font-size:15px;
  transition:border-color 180ms ease,box-shadow 180ms ease,background-color 180ms ease;
}
input::placeholder{color:rgba(162,178,214,0.46)}
input:hover{border-color:rgba(218,228,255,0.28)}
input:focus{
  outline:none;
  border-color:rgba(245,181,94,0.68);
  background:rgba(9,14,28,0.88);
  box-shadow:0 0 0 3.5px rgba(245,181,94,0.18),0 0 20px rgba(157,210,255,0.10);
}
button,.google{
  display:flex;
  align-items:center;
  justify-content:center;
  width:100%;
  height:48px;
  margin-top:24px;
  padding:0 18px;
  border:0;
  border-radius:14px;
  text-decoration:none;
  font:inherit;
  font-size:15px;
  font-weight:600;
  letter-spacing:0.02em;
  cursor:pointer;
  transition:transform 160ms ease,box-shadow 180ms ease,filter 180ms ease,border-color 180ms ease;
}
button[type="submit"]{
  background:linear-gradient(112deg,#f5b55e 0%,#ffd896 46%,#9dd2ff 100%);
  color:#0c1222;
  box-shadow:0 10px 26px rgba(245,181,94,0.22),0 2px 10px rgba(157,210,255,0.16);
}
button[type="submit"]:hover{
  transform:translateY(-1px);
  filter:brightness(1.04);
  box-shadow:0 14px 32px rgba(245,181,94,0.28),0 4px 14px rgba(157,210,255,0.22);
}
button[type="submit"]:active{transform:translateY(0)}
button[type="submit"]:focus-visible,.google:focus-visible{
  outline:none;
  box-shadow:0 0 0 3.5px rgba(157,210,255,0.34);
}
.google{
  margin-top:12px;
  background:rgba(255,255,255,0.04);
  color:var(--ink);
  border:1px solid var(--card-border);
  font-weight:500;
}
.google:hover{
  background:rgba(255,255,255,0.08);
  border-color:rgba(218,228,255,0.3);
}
.foot{
  margin:22px 0 0;
  text-align:center;
  color:var(--ink-muted);
  font-size:12px;
  letter-spacing:0.04em;
}
@media (max-width:480px){
  body{padding:16px 14px}
  .card{padding:32px 22px 26px;border-radius:22px}
  .emblem{width:64px;height:64px;border-radius:20px;margin-bottom:14px}
  .emblem img{width:46px;height:46px}
  h1{font-size:24px}
  .subtitle{font-size:12.5px}
}
</style>
</head>
<body>
<div class="shell">
  <div class="halo" aria-hidden="true"></div>
  <main class="card">
    <div class="brand">
      <div class="emblem">
        <img src="/favicon.svg?v=fox-transparent" alt="Concerto 小白狐">
      </div>
      <div class="star-dot">Night Ensemble</div>
      <h1>Concerto 合奏</h1>
      <p class="subtitle">One soloist. Many minds. One score.</p>
    </div>
    __ALERT__
    <form method="post" action="/sso/login">
      <input type="hidden" name="next" value="__NEXT__">
      <label for="username">账号</label>
      <input id="username" name="username" type="text" autocomplete="username" placeholder="请输入账号" required autofocus>
      <label for="password">密码</label>
      <input id="password" name="password" type="password" autocomplete="current-password" placeholder="请输入密码" required>
      <button type="submit">进入工作台</button>
    </form>
    __GOOGLE__
    <p class="foot">Evening Star · Private Workspace</p>
  </main>
</div>
</body>
</html>'''.replace('__NEXT__', safe_next).replace('__ALERT__', alert).replace('__GOOGLE__', google)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, code, body='', headers=None):
        data = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        for key, value in headers or []:
            self.send_header(key, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def cleanup_states(self, now=None):
        now = time.time() if now is None else now
        for key, value in list(STATES.items()):
            if value['exp'] <= now:
                STATES.pop(key, None)

    def rate_status(self, now=None):
        now = time.time() if now is None else now
        with LOCK:
            ent = RATE.get(self.client_address[0], [0, 0])
            age = now - ent[1]
            if age >= RATE_WINDOW:
                return 0
            return max(1, int(RATE_WINDOW - age)) if ent[0] >= RATE_LIMIT else 0

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == '/verify':
            cookie = self.headers.get('Cookie', '')
            ok = False
            for item in cookie.split(';'):
                if item.strip().startswith('sso=') and valid_cookie(item.strip()[4:]):
                    data, sid = _sid_from_cookie(item.strip()[4:]); now = int(time.time()); ip = _client_ip(self)
                    with SESSION_LOCK:
                        ent = SESSIONS.setdefault(sid, {'sid':sid,'user':data.get('u','owner'),'legacy':not bool(data.get('sid')),'created_at':data.get('iat',now),'expires_at':data.get('exp',now+2592000),'first_seen_at':now,'last_seen_at':now,'ip':ip,'ip_history':[],'ua':'','ua_short':'未知设备','device_type':'unknown','revoked_at':None})
                        if ent.get('revoked_at'): continue
                        ua = _clean_ua(self.headers.get('User-Agent','')); short, typ = _ua_short(ua)
                        ent.update(last_seen_at=now, ip=ip, ua=ua, ua_short=short, device_type=typ, host=(self.headers.get('Host') or '')[:128])
                        ent['ip_history'] = ent.get('ip_history', [])
                        if not any(x.get('ip') == ip for x in ent['ip_history']): ent['ip_history'].append({'ip':ip,'first_seen_at':now,'last_seen_at':now})
                        else:
                            for x in ent['ip_history']:
                                if x.get('ip') == ip: x['last_seen_at'] = now
                        _save_sessions()
                    ok = True
            self.send_response(204 if ok else 401)
            self.end_headers()
            return
        if path in ('/login', '/sso/login'):
            nxt = valid_next(parse_qs(parsed.query).get('next', ['/'])[0])
            remaining = self.rate_status()
            self.respond(429 if remaining else 200, login_page(nxt, locked_seconds=remaining))
            return
        if path in ('/auth/google', '/sso/auth/google', '/sso/google', '/google'):
            self.google_start(parsed)
            return
        if path in ('/auth/google/callback', '/sso/auth/google/callback', '/sso/google/callback', '/google/callback'):
            self.google_callback(parsed)
            return
        self.respond(404, 'Not found')

    def google_start(self, parsed):
        if not C.get('google_client_id') or not C.get('google_client_secret'):
            self.respond(503, '<!doctype html><meta charset="utf-8"><title>Google 登录待配置</title><h1>Google 登录待配置</h1><p>请先配置 Google Client ID 和 Client Secret。</p>')
            return
        nxt = valid_next(parse_qs(parsed.query).get('next', ['/'])[0])
        state = secrets.token_urlsafe(24)
        with LOCK:
            self.cleanup_states()
            STATES[state] = {'next': nxt, 'exp': time.time() + STATE_TTL}
        params = {'client_id': C['google_client_id'], 'redirect_uri': (C.get('google_redirect_uri') or 'https://auth.example.com:8443/sso/google/callback'), 'response_type': 'code', 'scope': 'openid email profile', 'state': state, 'prompt': 'select_account'}
        self.respond(302, headers=[('Location', 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode(params))])

    def google_callback(self, parsed):
        query = parse_qs(parsed.query)
        code = query.get('code', [''])[0]
        state = query.get('state', [''])[0]
        with LOCK:
            self.cleanup_states()
            saved = STATES.pop(state, None)
        if not code or not saved:
            self.respond(401, login_page('/', 'Google 登录状态无效，请重试'))
            return
        try:
            payload = urlencode({'code': code, 'client_id': C['google_client_id'], 'client_secret': C['google_client_secret'], 'redirect_uri': (C.get('google_redirect_uri') or 'https://auth.example.com:8443/sso/google/callback'), 'grant_type': 'authorization_code'}).encode()
            token = json.load(urllib.request.urlopen(urllib.request.Request('https://oauth2.googleapis.com/token', data=payload), timeout=10))
            request = urllib.request.Request('https://openidconnect.googleapis.com/v1/userinfo', headers={'Authorization': 'Bearer ' + token['access_token']})
            info = json.load(urllib.request.urlopen(request, timeout=10))
        except Exception:
            self.respond(502, login_page('/', 'Google 登录失败，请重试或用密码登录'))
            return
        email = (info.get('email') or '').lower()
        allowed = [item.lower() for item in C.get('allowed_emails', [])]
        if info.get('email_verified') is not True or email not in allowed:
            self.respond(403, '<!doctype html><meta charset="utf-8"><title>Google 登录拒绝</title><h1>此 Google 账号不在白名单</h1><p>请联系管理员。</p>')
            return
        self.respond(302, headers=[('Location', valid_next(saved.get('next', '/'))), ('Set-Cookie', 'sso=%s; %s' % (make_cookie(), cookie_attributes(self.headers.get('Host'))))])

    def do_POST(self):
        path = urlparse(self.path).path
        if path in ('/logout','/sso/logout'):
            for item in self.headers.get('Cookie','').split(';'):
                if item.strip().startswith('sso=') and valid_cookie(item.strip()[4:]):
                    data, sid = _sid_from_cookie(item.strip()[4:]); SESSIONS.setdefault(sid, {})['revoked_at'] = int(time.time()); _save_sessions(); _audit(self,'logout','logout','owner','logout','主动退出',sid)
            self.respond(302, headers=[('Location','/sso/login?next=/'),('Set-Cookie','sso=; Max-Age=0; Path=/; HttpOnly')]); return
        if path not in ('/login', '/sso/login'):
            self.respond(404, 'Not found')
            return
        now = time.time()
        remaining = self.rate_status(now)
        if remaining:
            _audit(self,'login_fail','fail','(unknown)','rate_limited','触发频次限制')
            self.respond(429, login_page('/', locked_seconds=remaining))
            return
        length = int(self.headers.get('Content-Length', '0'))
        data = parse_qs(self.rfile.read(length).decode(errors='ignore'))
        user = data.get('username', [''])[0]
        password = data.get('password', [''])[0]
        nxt = valid_next(data.get('next', ['/'])[0])
        try:
            correct = user == 'owner' and hmac.compare_digest(hash_pw(password), bytes.fromhex(C['hash']))
        except Exception:
            correct = False
        ip = self.client_address[0]
        if not correct:
            safe_account = user.strip() if user == 'owner' else ('(invalid-format)' if len(user)>24 or not re.match(r'^[A-Za-z0-9._@-]*$', user) else (user or '(invalid-format)'))
            _audit(self,'login_fail','fail',safe_account,'bad_password' if user else 'missing_field','密码错误' if user else '缺少账号或密码')
            with LOCK:
                ent = RATE.get(ip, [0, 0])
                if now - ent[1] >= RATE_WINDOW:
                    ent = [0, now]
                ent = [ent[0] + 1, now]
                RATE[ip] = ent
                count = ent[0]
            time.sleep(FAILURE_DELAY)
            remaining = max(1, int(RATE_WINDOW - (time.time() - now))) if count >= RATE_LIMIT else 0
            self.respond(429 if remaining else 401, login_page(nxt, '账号或密码错误', remaining))
            return
        with LOCK:
            RATE.pop(ip, None)
        cookie = make_cookie(); data, sid = _sid_from_cookie(cookie)
        now = int(time.time()); ua = _clean_ua(self.headers.get('User-Agent','')); short, typ = _ua_short(ua)
        with SESSION_LOCK:
            SESSIONS[sid] = {'sid':sid,'user':'owner','legacy':False,'created_at':now,'expires_at':data.get('exp',now+2592000),'first_seen_at':now,'last_seen_at':now,'ip':ip,'ip_history':[{'ip':ip,'first_seen_at':now,'last_seen_at':now}],'ua':ua,'ua_short':short,'device_type':typ,'host':(self.headers.get('Host') or '')[:128],'revoked_at':None}; _save_sessions()
        _audit(self,'login_success','success','owner','ok','登录成功',sid)
        self.respond(302, headers=[('Location', nxt), ('Set-Cookie', 'sso=%s; %s' % (cookie, cookie_attributes(self.headers.get('Host'))))])

_load_sessions()
ThreadingHTTPServer(('127.0.0.1', SSO_PORT), Handler).serve_forever()
