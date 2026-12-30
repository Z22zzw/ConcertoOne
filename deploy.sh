#!/usr/bin/env bash
# Deploy Concerto Console React + Vite build + backend API to Tokyo VPS.
# Covers console.example.com, home.example.com, example.com, and status.example.com.
# Optional: pass --disable-legacy to disable retired third-party units
# (beszel, beszel-agent, memos, filebrowser) while preserving their data dirs.
set -euo pipefail

HOST="${CONSOLE_DEPLOY_HOST:-root@203.0.113.10}"
SSH="ssh -i $HOME/.ssh/id_ed25519 -o IdentitiesOnly=yes"
DISABLE_LEGACY=0
if [[ "${1:-}" == "--disable-legacy" ]]; then
  DISABLE_LEGACY=1
fi

cd "$(dirname "$0")"

if [[ ! -d node_modules ]]; then
  npm install --no-audit --no-fund
fi
npm run build

if [[ ! -f dist/index.html ]]; then
  echo "error: dist/index.html missing after build" >&2
  exit 1
fi
chmod -R a+rX dist

BACKUP_PATH="/var/backups/concerto-console-$(date +%Y%m%d%H%M%S)"
$SSH "$HOST" "mkdir -p /var/backups /srv/concerto-console/assets /opt/concerto-console /var/lib/concerto-console /srv/share && chmod 750 /var/lib/concerto-console && if [[ -d /srv/concerto-console ]]; then cp -a /srv/concerto-console \"$BACKUP_PATH\"; echo \"backup: $BACKUP_PATH\"; fi"

rsync -az --delete --exclude "assets/stickers/community/" -e "$SSH" dist/ "$HOST:/srv/concerto-console/"
rsync -az -e "$SSH" server/api.py "$HOST:/opt/concerto-console/api.py"
rsync -az -e "$SSH" server/tasks.seed.json "$HOST:/opt/concerto-console/tasks.seed.json"
rsync -az -e "$SSH" server/dsh-token-sync.py "$HOST:/opt/concerto-console/dsh-token-sync.py"
scp -i "$HOME/.ssh/id_ed25519" -o IdentitiesOnly=yes server/concerto-console-api.service "$HOST:/etc/systemd/system/concerto-console-api.service"
scp -i "$HOME/.ssh/id_ed25519" -o IdentitiesOnly=yes server/dsh-token-sync.service "$HOST:/etc/systemd/system/dsh-token-sync.service"

$SSH "$HOST" "DISABLE_LEGACY=$DISABLE_LEGACY bash -s" <<'REMOTE'
set -euo pipefail
chmod -R a+rX /srv/concerto-console /opt/concerto-console
if [[ ! -f /var/lib/concerto-console/tasks.json ]]; then
  cp /opt/concerto-console/tasks.seed.json /var/lib/concerto-console/tasks.json
  echo "seeded /var/lib/concerto-console/tasks.json"
else
  echo "preserved existing /var/lib/concerto-console/tasks.json"
fi
chmod a+r /var/lib/concerto-console/tasks.json

systemctl daemon-reload
systemctl enable --now concerto-console-api
systemctl restart concerto-console-api
# Keep nginx's server-side dsh auth cookie fresh across dsh restarts
# (token rotates per start; snippet is root-only, never in frontend/git).
systemctl enable --now dsh-token-sync
systemctl restart dsh-token-sync
sleep 1
curl -sf http://127.0.0.1:18110/healthz >/dev/null
curl -sf http://127.0.0.1:18110/api/status >/dev/null
curl -sf http://127.0.0.1:18110/api/tasks >/dev/null
curl -sf http://127.0.0.1:18110/api/notes >/dev/null
curl -sf http://127.0.0.1:18110/api/files >/dev/null
echo "api ok (status + tasks + notes + files)"
for protected in devices login-log; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:18110/api/$protected")
  [[ "$code" == "401" ]] || { echo "error: /api/$protected direct unauthenticated status $code (expected 401)" >&2; exit 1; }
done
echo "api inner SSO guard ok (devices + login-log return 401 without cookie)"

CONF=/etc/nginx/sites-enabled/owner
if ! grep -q "root /srv/concerto-console;" "$CONF" || [[ $(grep -c "location \^~ /api/" "$CONF") -lt 3 ]]; then
  mkdir -p /root/nginx-backups
  cp -a "$CONF" "/root/nginx-backups/owner.bak-$(date +%Y%m%d%H%M%S)"
  python3 - <<'PY'
import re

p = "/etc/nginx/sites-enabled/owner"
s = open(p).read()
s = s.replace("root /srv/pixel-office;", "root /srv/concerto-console;")

api_loc = (
    'location ^~ /api/ { auth_request /sso_verify_backend; '
    'error_page 401 = @sso_login; client_max_body_size 256m; '
    'proxy_pass http://127.0.0.1:18110; proxy_set_header Host $host; '
    'proxy_set_header X-Real-IP $remote_addr; '
    'proxy_set_header X-Forwarded-Proto https; '
    'add_header Cache-Control "no-store" always; }'
)

s, n_old = re.subn(r'location\s+=\s+/api/status\s*\{[^}]*\}', api_loc, s)
s, n_new = re.subn(r'location\s+\^~\s+/api/\s*\{[^}]*\}', api_loc, s)
if n_old == 0 and n_new == 0:
    anchor = "location = /api/feed"
    assert anchor in s, "api/feed anchor not found in nginx config"
    s = s.replace(anchor, api_loc + " " + anchor)

assert s.count("location ^~ /api/") >= 3, "expected /api/ block in office, home/root, and status"
open(p, "w").write(s)
print("nginx conf patched")
PY
  nginx -t
  systemctl reload nginx
else
  nginx -t
fi

if [[ "$DISABLE_LEGACY" == "1" ]]; then
  for u in beszel beszel-agent memos filebrowser; do
    if systemctl list-unit-files "$u.service" --no-legend | grep -q "$u"; then
      systemctl disable --now "$u" || true
    fi
  done
  echo "legacy third-party units disabled (data dirs preserved)"
fi

echo "deployed: https://console.example.com:8443"
REMOTE
