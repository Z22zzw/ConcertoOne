#!/usr/bin/env python3
"""Generate /etc/sso/config.json (0600) for Concerto SSO server.

Reads password from --password-file or stdin so credentials never appear in argv.
"""
import argparse
import hashlib
import json
import os
import pwd
import secrets
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(description="Create Concerto SSO config.json (0600)")
    ap.add_argument("--out", default="/etc/sso/config.json")
    ap.add_argument("--username", default="owner")
    ap.add_argument("--password-file", default="")
    ap.add_argument("--owner", default="")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)

    if os.path.exists(args.out) and not args.force:
        print(f"preserved existing {args.out} (pass --force to overwrite)")
        return 0

    if args.password_file:
        with open(args.password_file, "r", encoding="utf-8") as fh:
            password = fh.read().strip()
    else:
        password = sys.stdin.read().strip()

    if len(password) < 8:
        print("error: password must be at least 8 characters", file=sys.stderr)
        return 1

    salt = secrets.token_hex(16)
    secret = secrets.token_hex(32)
    pw_hash = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), 210000
    ).hex()

    cfg = {
        "username": args.username.strip() or "owner",
        "salt": salt,
        "hash": pw_hash,
        "secret": secret,
        "allowed_emails": [],
    }

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), mode=0o750, exist_ok=True)
    tmp = args.out + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, args.out)
    os.chmod(args.out, 0o600)

    if args.owner:
        try:
            pw = pwd.getpwnam(args.owner)
            os.chown(args.out, pw.pw_uid, pw.pw_gid)
        except KeyError:
            pass

    print(f"wrote {args.out} (0600) for user={cfg['username']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
