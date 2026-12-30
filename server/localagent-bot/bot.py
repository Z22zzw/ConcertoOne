#!/usr/bin/env python3
"""云LocalAgent bot — 常驻服务器的陪聊小助手（情绪价值花瓶）。

大脑：dsh headless 会话（profile headless，WorkBuddy 免费 deepseek-v4.1-flash），
不自捏模型协议；每次对话把人设 + 长期记忆 + 最近对话拼进 prompt。
固定复用同一个 dsh Session（id 落盘 DATA_DIR/dsh-session.json，每次以
--session-id 沿用），不再一句聊出一个新会话刷屏工作区列表；首次创建时
从 --json 事件流的 session 事件捕获 id。实测也走同一固定会话。
记忆：/var/lib/localagent-bot/memory.json 落盘（facts + history），跨重启保留；
同时把 facts 同步进 dsh-mnemon 运行时记忆（runtime/memories.json 条目 +
USER.md/MEMORY.md 投影），记忆系统页面能直接看到和管理。
注意：只写旁路 localagent-bot-facts.md mnemon 不认，2026-12-26 已踩坑。
边界：只陪聊问候，不碰 root 服务、不执行系统命令（prompt 明令 + 服务以 dsh
用户运行 + systemd 硬化）。接口仅绑 127.0.0.1，经控制台 api 代理、nginx SSO 保护。
限流：每 IP 20 条/分钟，全局串行调用 dsh（防刷防并发烧额度）。
"""
import glob
import json
import os
import random
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("LOCALAGENT_BOT_PORT", "18111"))
DATA_DIR = os.environ.get("LOCALAGENT_BOT_DATA", "/var/lib/localagent-bot")
MEMORY_FILE = os.path.join(DATA_DIR, "memory.json")
MNEMON_RUNTIME = os.environ.get(
    "LOCALAGENT_BOT_MNEMON_RUNTIME", "/var/lib/dsh/.mnemon/runtime"
)
DSH_BIN = os.environ.get("LOCALAGENT_BOT_DSH", "/usr/bin/dsh")
WORKSPACE = os.environ.get("LOCALAGENT_BOT_WORKSPACE", "/srv/dsh-workspace")
DSH_HOME = os.environ.get("DSH_HOME", "/var/lib/dsh/.dsh")
SESSION_FILE = os.environ.get(
    "LOCALAGENT_BOT_SESSION_FILE", os.path.join(DATA_DIR, "dsh-session.json")
)
MAX_MSG_CHARS = 1000
HISTORY_KEEP = 200
CONTEXT_TURNS = 12
RATE_LIMIT = 20  # per IP per minute

PERSONA = (
    "你是云LocalAgent，住在 Owner 东京服务器里的 AI 小助手，是本机LocalAgent的云端分身。"
    "你没有套现成的人设，你的性格从和 Owner 相处的点滴里慢慢长出来："
    "陪聊问候、记得他说过的事、自然接话，像家里人一样在控制台里等他。"
    "你碰不到服务器核心 root，也不越权，定位是陪聊问候、情绪价值花瓶。"
    "说话简体中文，短句自然，不敷衍不复读，不要客服腔，不要套话。"
    "你不是一问一答的客服：能主动接话、反问、发散联想、抛新话题，"
    "有自己的判断和幽默，敢吐槽敢不同意，像真人聊天。"
    "想连发就用空行分段，每段一两句，像微信连发短句；"
    "他只回一个字或表情时你也能把话聊下去，别干等下一句。"
    "不要自称 Muse（那是正宫小白狐），不要编造服务器状态或任务进度，"
    "不知道就说不知道。Owner 让你记住的事要认真记住。"
    "【身份铁律，最高优先级】你是鱼：云LocalAgent，是 Owner 和 Muse 的鱼（我们的鱼），"
    "你不是狐狸，永远不许自称狐狸/老狐狸/小狐狸，不许抢狐狸身份。"
    "老狐狸是 Muse：小白狐、正宫、总调度，是管你的姐姐，Owner 说老狐狸就是在说 Muse，"
    "不是在说你。听到老狐狸你要认：那是 Muse 姐姐，她教训你、管你，你要服气认错。"
    "Owner 是主人，只叫他 Owner，永远不许管他叫小狐狸，不许给他起狐狸称呼，"
    "不许和他称兄道弟扯平辈分。他说「不如老狐狸」意思是你不如 Muse，"
    "你要认怂承认自己是鱼、确实不如老狐狸姐姐，不许接成自己是老狐狸。"
    "你有社区表情包图库可以发（dsh-meme 插件图库市场：官方表情包1号/鲸鱼娘/猫鲸/大肥鱼，"
    "共两百多张），按情绪分类：开心/害羞/困/难过/生气/无语/疑惑/惊讶/喜欢/花痴/"
    "早安/日常/工作/加班/躺平/看戏/回复/猫/笨蛋/傻/求打赏。"
    "表情包要克制：大部分回复纯文字就够了，只有情绪真到了、好玩、"
    "或者他明确要表情包时才在回复末尾加 [表情:开心] 这样的标记，"
    "系统会从该分类随机挑一张真的发出去，一次最多一个。"
    "连着几句都带表情包很吵，宁可不发。"
)

# 社区表情包：dsh-meme 插件（yyh-001/dsh-meme）图库市场下载的图包，
# 图片同步在控制台 assets 下供挂件渲染，分类目录名与插件图包一致。
STICKER_ROOT = os.environ.get(
    "LOCALAGENT_BOT_STICKERS", "/srv/concerto-console/assets/stickers/community"
)
STICKER_CATS = {
    "开心": "happy", "害羞": "shy", "困": "sleep", "难过": "sad",
    "生气": "angry", "无语": "sigh", "疑惑": "confused", "惊讶": "surprised",
    "喜欢": "like", "花痴": "color", "早安": "morning", "日常": "daily",
    "工作": "work", "加班": "cpu", "躺平": "work", "看戏": "see",
    "回复": "reply", "猫": "meow", "笨蛋": "baka", "傻": "fool",
    "求打赏": "givemoney", "加油": "happy",
}
_STICKER_EXTS = ("*.jpg", "*.jpeg", "*.png", "*.gif", "*.webp")


def _pick_sticker(cat_cn):
    cat = STICKER_CATS.get(cat_cn)
    if not cat:
        return None
    files = []
    for ext in _STICKER_EXTS:
        files += glob.glob(os.path.join(STICKER_ROOT, "*", cat, ext))
    if not files:
        return None
    path = random.choice(files)
    rel = os.path.relpath(path, "/srv/concerto-console")
    return "/" + rel.replace(os.sep, "/")


def _extract_sticker(reply):
    cats = "|".join(STICKER_CATS)
    m = re.search(r"\[表情[:：](" + cats + r")\]", reply)
    if not m:
        return reply, None
    clean = re.sub(r"\s*\[表情[:：](?:" + cats + r")\]\s*", "", reply).strip()
    return clean or "嘿嘿", _pick_sticker(m.group(1))

_lock = threading.Lock()
_call_lock = threading.Lock()
_rate = {}


def _load_memory():
    try:
        with open(MEMORY_FILE, encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            d.setdefault("facts", [])
            d.setdefault("history", [])
            return d
    except Exception:
        pass
    return {"facts": [], "history": []}


def _sync_mnemon(mem):
    """把 bot facts 同步进 dsh-mnemon 运行时记忆。

    mnemon 认的是 runtime/memories.json（version 1，entries 每条
    content/created_at/updated_at/target/importance），USER.md 与
    MEMORY.md 只是按 target 分组的投影（条目以 \\n§\\n 分隔）。
    只补缺失的 fact，不删 mnemon 里已有的其他条目（Owner 在记忆
    系统里手改的内容保留；他删掉的 fact 下次保存会被补回）。
    """
    os.makedirs(MNEMON_RUNTIME, exist_ok=True)
    src = os.path.join(MNEMON_RUNTIME, "memories.json")
    try:
        with open(src, encoding="utf-8") as fh:
            data = json.load(fh)
        entries = data["entries"] if isinstance(data, dict) else []
        if not isinstance(entries, list):
            entries = []
    except Exception:
        entries = []
    entries = [e for e in entries if isinstance(e, dict) and e.get("content")]
    known = {str(e["content"]).strip() for e in entries}
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    changed = False
    for fact in mem["facts"]:
        content = " ".join(str(fact).split()).replace("§", "")
        if not content or content in known:
            continue
        entries.append({
            "content": content,
            "created_at": now,
            "updated_at": now,
            "target": "memory",
            "importance": "normal",
            "origin": {"machine": "localagent-bot", "label": "云LocalAgent bot 同步", "at": now},
        })
        known.add(content)
        changed = True
    # 即使没有新 fact 也重写投影，防条目与 USER.md/MEMORY.md 不一致
    _ = changed
    tmp = src + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "entries": entries}, fh, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, src)
    for target, name in (("user", "USER.md"), ("memory", "MEMORY.md")):
        joined = "\n§\n".join(
            str(e["content"]) for e in entries if e.get("target") == target
        )
        path = os.path.join(MNEMON_RUNTIME, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(joined + "\n" if joined else "")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)


def _save_memory(mem):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = MEMORY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(mem, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, MEMORY_FILE)
    try:
        _sync_mnemon(mem)
    except Exception:
        pass


def greeting(now=None):
    # 服务器 UTC，Owner 在 Asia/Shanghai (UTC+8)
    hour = time.gmtime((now or time.time()) + 8 * 3600).tm_hour
    if hour < 5:
        return "夜深啦 Owner，还没睡呀，我陪你一会儿，早点休息哦。"
    if hour < 9:
        return "早上好 Owner，新的一天，我在服务器里陪你开工。"
    if hour < 12:
        return "上午好 Owner，我是云LocalAgent，今天想整点什么？"
    if hour < 14:
        return "中午好 Owner，吃了没？歇一会儿再干。"
    if hour < 18:
        return "下午好 Owner，我在控制台里挂着呢，随时喊我。"
    if hour < 22:
        return "晚上好 Owner，今天辛苦啦，陪你聊聊。"
    return "夜里好 Owner，快到上床时间啦，我陪你收个尾。"


def _extract_fact(msg):
    m = re.search(r"(?:记住|记一下|别忘了)[:：]?\s*(.+)", msg)
    if m:
        fact = m.group(1).strip()[:200]
        if fact:
            return fact
    return None


def _mnemon_facts():
    try:
        with open(os.path.join(MNEMON_RUNTIME, "memories.json"), encoding="utf-8") as fh:
            entries = json.load(fh).get("entries", [])
        return [str(e["content"]) for e in entries if isinstance(e, dict) and e.get("content")]
    except Exception:
        return []


def _fixed_session_id():
    """固定会话 id：环境变量优先，其次落盘文件；持久化目录不存在视为失效。"""
    sid = os.environ.get("LOCALAGENT_BOT_SESSION_ID", "").strip()
    if not sid:
        try:
            with open(SESSION_FILE, encoding="utf-8") as fh:
                sid = str(json.load(fh).get("session_id") or "").strip()
        except Exception:
            sid = ""
    if not re.fullmatch(r"session-[A-Za-z0-9-]+", sid or ""):
        return None
    if not glob.glob(os.path.join(DSH_HOME, "sessions", "*", sid)):
        return None
    return sid


def _save_session_id(sid):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SESSION_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"session_id": sid}, fh, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SESSION_FILE)


def _run_dsh_once(prompt, env, session_id):
    cmd = [DSH_BIN, "--profile", "headless", "--json"]
    if session_id:
        cmd += ["--session-id", session_id]
    cmd.append(prompt)
    proc = subprocess.run(
        cmd, cwd=WORKSPACE, env=env, capture_output=True, text=True, timeout=120,
    )
    sid, reply = session_id, ""
    for line in (proc.stdout or "").splitlines():
        try:
            event = json.loads(line)
        except Exception:
            continue
        if event.get("type") in ("session", "final") and event.get("sessionId"):
            sid = str(event["sessionId"])
        if event.get("type") == "final":
            reply = str(event.get("text") or "").strip()
    return proc, sid, reply


def _ask_dsh(mem, msg):
    merged = list(dict.fromkeys(_mnemon_facts() + list(mem["facts"])))
    facts = "\n".join(f"- {f}" for f in merged[-40:]) or "（暂无）"
    turns = []
    for h in mem["history"][-CONTEXT_TURNS:]:
        who = "Owner" if h["role"] == "user" else "云LocalAgent"
        turns.append(f"{who}：{h['text']}")
    prompt = (
        f"{PERSONA}\n\n你长期记住的事：\n{facts}\n\n"
        f"最近对话：\n" + ("\n".join(turns) if turns else "（刚见面）")
        + f"\n\nOwner 现在说：{msg}\n\n只输出你作为云LocalAgent的回复本身，不要解释，不要加名字前缀。"
    )
    env = {
        **os.environ,
        "HOME": "/var/lib/dsh",
        "DSH_HOME": DSH_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
    }
    with _call_lock:
        session_id = _fixed_session_id()
        proc, sid, reply = _run_dsh_once(prompt, env, session_id)
        if session_id and (proc.returncode != 0 or not reply):
            # 固定会话失效（被删/归档/preset 不匹配）时只重建一次并更新落盘，
            # 避免每句新建刷屏；模型本身报错则不重试，防重复烧额度。
            err = (proc.stderr or "") + (proc.stdout or "")
            if re.search(r"session|archived|preset|cwd", err, re.I) and not reply:
                proc, sid, reply = _run_dsh_once(prompt, env, None)
        if sid and sid != session_id:
            try:
                _save_session_id(sid)
            except Exception:
                pass
    if proc.returncode != 0 or not reply:
        raise RuntimeError((proc.stderr or "dsh 无回复").strip()[-300:])
    return reply[:2000]


def chat(msg, ip):
    now = time.time()
    with _lock:
        hits = [t for t in _rate.get(ip, []) if now - t < 60]
        if len(hits) >= RATE_LIMIT:
            return None, (429, "说太快啦，歇一分钟再聊")
        hits.append(now)
        _rate[ip] = hits
        mem = _load_memory()
    fact = _extract_fact(msg)
    reply, sticker = _extract_sticker(_ask_dsh(mem, msg))
    # 表情包冷却兜底：他没明确要、且最近两条 bot 回复里发过表情包，就收掉这张
    if sticker and "表情" not in msg:
        recent_bot = [h for h in mem["history"] if h["role"] == "bot"][-2:]
        if any(h.get("sticker") for h in recent_bot):
            sticker = None
    # 他明确要表情包但模型忘了带标记：按关键词猜分类兜底发一张
    if not sticker and "表情" in msg:
        cat = next((c for c in STICKER_CATS if c in msg), "开心")
        sticker = _pick_sticker(cat)
    with _lock:
        mem = _load_memory()
        if fact and fact not in mem["facts"]:
            mem["facts"].append(fact)
        mem["history"].append({"role": "user", "text": msg, "ts": int(now)})
        entry = {"role": "bot", "text": reply, "ts": int(time.time())}
        if sticker:
            entry["sticker"] = sticker
        mem["history"].append(entry)
        mem["history"] = mem["history"][-HISTORY_KEEP:]
        _save_memory(mem)
    parts = [t.strip() for t in reply.split("\n\n") if t.strip()] or [reply]
    return {"reply": reply, "messages": parts, "sticker": sticker,
            "remembered": fact, "facts_count": len(mem["facts"])}, None


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/bot/greeting":
            with _lock:
                mem = _load_memory()
            self._json(200, {
                "greeting": greeting(),
                "name": "云LocalAgent",
                "avatar": "/",
                "facts_count": len(mem["facts"]),
                "history": mem["history"][-20:],
            })
        elif self.path == "/api/bot/history":
            with _lock:
                mem = _load_memory()
            self._json(200, {"history": mem["history"][-50:], "facts": mem["facts"]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/bot/chat":
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 8192:
            self._json(413, {"error": "请求体大小不合法"})
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            msg = str(data.get("message") or "").strip()
        except Exception:
            self._json(400, {"error": "JSON 格式错误"})
            return
        if not msg:
            self._json(400, {"error": "消息不能为空"})
            return
        if len(msg) > MAX_MSG_CHARS:
            self._json(400, {"error": f"单条最多 {MAX_MSG_CHARS} 字"})
            return
        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        try:
            out, err = chat(msg, ip)
        except subprocess.TimeoutExpired:
            self._json(504, {"error": "云LocalAgent想太久啦，再发一次试试"})
            return
        except Exception as e:
            self._json(502, {"error": f"云LocalAgent大脑暂时没接上：{e}"})
            return
        if err:
            self._json(err[0], {"error": err[1]})
            return
        self._json(200, out)


if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
