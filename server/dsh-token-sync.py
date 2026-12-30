#!/usr/bin/env python3
"""Keep nginx's server-side dsh auth cookie in sync with the cloud dsh.

dsh (127.0.0.1:3080) prints a fresh ?token= URL to its journal on every
start; exchanging it yields a 30-day HttpOnly dsh-auth-* cookie. The
console embeds dsh at /dsh/ behind SSO, and nginx injects that cookie
via proxy_set_header so the credential never reaches the frontend.

This watcher (root, systemd) polls:
  1. If the cookie already in the nginx snippet still authenticates
     (HEAD / -> 200), do nothing.
  2. Otherwise read the latest token from dsh's journal, exchange it
     for a cookie, verify it, rewrite the snippet (0600 root-only),
     `nginx -t`, and reload nginx. On any failure keep the old snippet.

Secrets are never logged. Stdlib only.
"""
import http.cookiejar
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

SNIPPET = "/etc/nginx/snippets/dsh-auth.conf"
DSH = "http://127.0.0.1:3080"
POLL_SEC = 15
COOKIE_RE = re.compile(r'proxy_set_header\s+Cookie\s+"([A-Za-z0-9_-]+=[A-Za-z0-9._-]+)";')


def log(msg):
    print(f"dsh-token-sync: {msg}", flush=True)


def cookie_works(cookie_hdr):
    req = urllib.request.Request(
        DSH + "/",
        headers={"Cookie": cookie_hdr, "Host": "127.0.0.1:3080"},
        method="HEAD",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def current_snippet_cookie():
    try:
        with open(SNIPPET) as fh:
            m = COOKIE_RE.search(fh.read())
        return m.group(1) if m else None
    except OSError:
        return None


def latest_token():
    out = subprocess.check_output(
        ["journalctl", "-u", "dsh.service", "--no-pager", "-o", "cat",
         "--grep", "dsh web:"],
        timeout=15,
    ).decode(errors="ignore")
    toks = re.findall(r"token=([A-Za-z0-9_-]+)", out)
    return toks[-1] if toks else None


def exchange_cookie(token):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    try:
        opener.open(f"{DSH}/?token={token}", timeout=5)
    except Exception:
        pass  # 303 to ./ is expected; cookie is in the jar either way
    for cookie in jar:
        if cookie.name.startswith("dsh-auth-") and re.fullmatch(
            r"[A-Za-z0-9._-]+", cookie.value or ""
        ):
            return f"{cookie.name}={cookie.value}"
    return None


def write_snippet(cookie_hdr):
    content = (
        "# Managed by dsh-token-sync.service - do not edit, do not commit.\n"
        f'proxy_set_header Cookie "{cookie_hdr}";\n'
    )
    old = None
    try:
        with open(SNIPPET) as fh:
            old = fh.read()
    except OSError:
        pass
    if old == content:
        return False
    tmp = SNIPPET + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(content)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SNIPPET)
    test = subprocess.run(["nginx", "-t"], capture_output=True, text=True)
    if test.returncode != 0:
        log("nginx -t failed after snippet update; restoring previous snippet")
        if old is not None:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(old)
            os.replace(tmp, SNIPPET)
        else:
            os.unlink(SNIPPET)
        return False
    subprocess.run(["systemctl", "reload", "nginx"], check=True, timeout=30)
    log("dsh auth cookie refreshed; nginx reloaded")
    return True


def sync_once():
    existing = current_snippet_cookie()
    if existing and cookie_works(existing):
        return
    token = latest_token()
    if not token:
        log("no dsh token found in journal; keeping existing snippet")
        return
    cookie_hdr = exchange_cookie(token)
    if not cookie_hdr or not cookie_works(cookie_hdr):
        log("token exchange did not yield a working cookie; keeping existing snippet")
        return
    write_snippet(cookie_hdr)


def main():
    if "--once" in sys.argv:
        sync_once()
        return
    log("watching dsh auth cookie")
    while True:
        try:
            sync_once()
        except Exception as exc:  # never die on a transient failure
            log(f"sync error: {type(exc).__name__}")
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()
