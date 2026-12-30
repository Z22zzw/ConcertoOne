#!/usr/bin/env python3
"""Concerto universal agent runner (stdlib only, Python 3.8+).

Long-polls /agent-api/inbox, pipes the server-assembled prompt into a local CLI
via stdin (never shell=True), posts the output back to the channel, and emits
task claim/progress/complete callbacks when handling assigned tasks.

Preset notes:
  - codex-cli: verified on codex-cli 0.180.0 (`codex exec --skip-git-repo-check --color never -`)
  - antigravity-cli: defaults to `agy -p -` (unverified locally; if your CLI differs, use `--preset custom --cmd "..."`)
  - custom: arbitrary argv parsed via shlex.split, receiving prompt on stdin
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request

PRESET_COMMANDS = {
    "codex-cli": ["codex", "exec", "--skip-git-repo-check", "--color", "never", "-"],
    # Note: agy is not installed on the VPS; override with --preset custom --cmd if flags differ.
    "antigravity-cli": ["agy", "-p", "-"],
}
MAX_REPLY_CHARS = 16_000


def _load_config(path):
    if not path or not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _save_config(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _http_json(method, url, token=None, payload=None, timeout=45):
    headers = {"Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else {}
        except Exception:
            body = {"error": raw[:300]}
        return e.code, body


def _resolve_command(preset, custom_cmd):
    if preset == "custom":
        if not custom_cmd or not custom_cmd.strip():
            raise SystemExit("error: --preset custom requires --cmd '<command>'")
        return shlex.split(custom_cmd)
    if preset in PRESET_COMMANDS:
        return list(PRESET_COMMANDS[preset])
    if custom_cmd and custom_cmd.strip():
        return shlex.split(custom_cmd)
    raise SystemExit(f"error: unknown preset '{preset}'; use codex-cli, antigravity-cli, or custom --cmd")


def _run_cli(cmd, prompt, workdir, timeout):
    try:
        proc = subprocess.run(
            cmd,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=timeout,
            cwd=workdir or None,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"执行超时（超过 {timeout}s）"
    except FileNotFoundError:
        return False, f"找不到可执行文件：{cmd[0]}"
    except Exception as e:
        return False, f"启动命令失败：{type(e).__name__}"

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode == 0:
        if not stdout:
            return False, "命令没有返回可核对的文本结果"
        out = stdout
        if len(out) > MAX_REPLY_CHARS:
            out = out[: MAX_REPLY_CHARS - 20] + "\n…(输出已截断)"
        return True, out
    return False, f"执行失败（exit {proc.returncode}），请在执行端查看日志"


def _process_item(base, token, cmd, workdir, timeout, item):
    item_id = item["id"]
    kind = item.get("kind") or "mention"
    channel = item.get("channel") or "lobby"
    task_id = item.get("task_id")
    prompt = item.get("prompt") or ""

    assigned = kind == "assign" and task_id

    def send(path, data):
        code, response = _http_json("POST", f"{base}/agent-api/{path}", token=token, payload=data)
        if not 200 <= code < 300:
            raise RuntimeError(f"回报失败 HTTP {code}")
        return response

    if assigned:
        path = f"tasks/{task_id}/"
        accepted = send(path + "claim", {"summary": "执行器已接单", "event_id": f"claim-{item_id}"})
        if not accepted.get("taskUpdated") or accepted.get("duplicate"):
            # Do not run a previously claimed command again after a network interruption.
            send("inbox/ack", {"ids": [item_id]})
            return
        send(path + "progress", {"summary": "正在执行指令", "event_id": f"start-{item_id}"})

    ok, output = _run_cli(cmd, prompt, workdir, timeout)
    if assigned:
        payload = {"summary": output[:500], "event_id": f"result-{item_id}"}
        if ok:
            payload["no_artifact_reason"] = "执行器文本交付，待 Owner 核对"
        send(path + ("complete" if ok else "blocked"), payload)
    # Do not forward stderr, argv or other runtime diagnostics to the channel.
    if kind == "callback":
        output = " ".join(output.split())[:240]
    code, _ = _http_json("POST", f"{base}/agent-api/messages", token=token,
                         payload={"channel": channel, "body": output[:8000], "reply_to_inbox": item_id})
    if code not in (201, 403):
        raise RuntimeError(f"频道回报失败 HTTP {code}")
    send("inbox/ack", {"ids": [item_id]})


def main(argv=None):
    ap = argparse.ArgumentParser(description="Concerto universal agent runner")
    ap.add_argument("--config", default=os.path.expanduser("~/.config/concerto/agent.json"))
    ap.add_argument("--base", default="")
    ap.add_argument("--invite", default="")
    ap.add_argument("--name", default="")
    ap.add_argument("--kind", default="")
    ap.add_argument("--description", default="")
    ap.add_argument("--preset", default="")
    ap.add_argument("--cmd", default="")
    ap.add_argument("--workdir", default="")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--poll-wait", type=int, default=25)
    ap.add_argument("--approval-poll", type=int, default=30)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)

    cfg = _load_config(args.config)
    base = (args.base or cfg.get("base") or "").rstrip("/")
    preset = args.preset or cfg.get("preset") or "codex-cli"
    custom_cmd = args.cmd or cfg.get("cmd") or ""
    workdir = args.workdir or cfg.get("workdir") or ""
    token = cfg.get("token") or ""

    if not base:
        raise SystemExit("error: --base (or base in config) is required")

    if not token:
        if not args.invite:
            raise SystemExit("error: no token in config; pass --invite <token> --name <name> to register")
        name = (args.name or cfg.get("name") or preset).strip()
        kind = (args.kind or preset).strip()
        code, resp = _http_json(
            "POST",
            f"{base}/agent-api/register",
            payload={
                "invite": args.invite,
                "name": name,
                "kind": kind,
                "description": args.description or f"{kind} runner",
                "capabilities": [kind],
            },
        )
        if code not in (200, 201) or not resp.get("token"):
            raise SystemExit(f"register failed (HTTP {code})")
        token = resp["token"]
        cfg.update(
            {
                "base": base,
                "agent_id": resp.get("agent_id"),
                "name": name,
                "token": token,
                "preset": preset,
                "cmd": custom_cmd,
                "workdir": workdir,
            }
        )
        _save_config(args.config, cfg)
        print(f"已注册为 {name} ({resp.get('agent_id')})，凭据已保存至 {args.config} (0600)", flush=True)

    cmd = _resolve_command(preset, custom_cmd)

    # Wait until maintainer approves the agent
    while True:
        try:
            code, me = _http_json("GET", f"{base}/agent-api/me", token=token, timeout=15)
        except Exception as e:
            print(f"检查审批状态网络异常：{type(e).__name__}", file=sys.stderr, flush=True)
            time.sleep(min(args.approval_poll, 15))
            continue
        if code == 401:
            raise SystemExit("error: token 无效或成员已被禁用")
        status = (me.get("agent") or me).get("status")
        if status == "active":
            print("成员已激活，开始长轮询 inbox", flush=True)
            break
        print(f"当前状态 {status}，等待维护者在「成员」页批准…", flush=True)
        if args.once:
            return 0
        time.sleep(max(1, args.approval_poll))

    backoff = 2
    while True:
        try:
            wait_sec = 0 if args.once else max(0, min(args.poll_wait, 25))
            code, data = _http_json(
                "GET",
                f"{base}/agent-api/inbox?wait={wait_sec}",
                token=token,
                timeout=wait_sec + 15,
            )
            if code == 200:
                backoff = 2
                items = data.get("items") or []
                for item in items:
                    _process_item(base, token, cmd, workdir, args.timeout, item)
            elif code == 403 and data.get("code") == "PENDING_APPROVAL":
                time.sleep(max(1, args.approval_poll))
            elif code == 401:
                raise SystemExit("error: token 失效或成员被禁用")
            else:
                print(f"inbox 异常 HTTP {code}", file=sys.stderr, flush=True)
                time.sleep(backoff)
                backoff = min(60, backoff * 2)
        except KeyboardInterrupt:
            return 0
        except Exception as e:
            print(f"轮询异常：{type(e).__name__}", file=sys.stderr, flush=True)
            if args.once:
                return 1
            time.sleep(backoff)
            backoff = min(60, backoff * 2)

        if args.once:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
