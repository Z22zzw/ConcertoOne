"""Private attachment storage outside both the web root and shared file browser."""
import os
import re
import uuid
from pathlib import Path

MAX_SIZE = 24 * 1024 * 1024
MIME = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif",
        "mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime"}


def store(directory, raw):
    if raw.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif raw.startswith((b"GIF87a", b"GIF89a")):
        ext = "gif"
    elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        ext = "webp"
    elif raw.startswith(b"\x1aE\xdf\xa3") and b"webm" in raw[:100]:
        ext = "webm"
    elif raw[4:8] == b"ftyp" and raw[8:12] in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ", b"qt  "):
        ext = "mov" if raw[8:12] == b"qt  " else "mp4"
    else:
        raise ValueError("仅支持 PNG、JPEG、WebP、GIF、MP4、WebM 和 MOV")
    directory = Path(directory) / "chat-media"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = uuid.uuid4().hex + "." + ext
    with (directory / key).open("xb") as fh:
        fh.write(raw)
    return {"id": key, "type": MIME[ext], "size": len(raw)}


def resolve(directory, key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}\.[a-z0-9]{3,4}", key):
        raise ValueError("附件标识无效")
    path = Path(directory) / "chat-media" / key
    ext = path.suffix[1:]
    if ext not in MIME or not path.is_file() or path.is_symlink():
        raise ValueError("附件不存在")
    return path, {"id": key, "type": MIME[ext], "size": path.stat().st_size}


def serve(handler, directory, key):
    try:
        path, info = resolve(directory, key)
    except ValueError:
        handler._send_json(404, {"error": "附件不存在"})
        return
    length = info["size"]
    start, end = 0, length - 1
    partial = re.fullmatch(r"bytes=(\d{1,12})-(\d{0,12})", handler.headers.get("Range", ""))
    if partial:
        start = int(partial[1])
        end = min(end, int(partial[2] or end))
        if start > end:
            handler._send_json(416, {"error": "无效的字节范围"})
            return
    handler.send_response(206 if partial else 200)
    handler.send_header("Content-Type", info["type"])
    handler.send_header("Cache-Control", "private, no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Accept-Ranges", "bytes")
    if partial:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{length}")
    remaining = end - start + 1
    handler.send_header("Content-Length", str(remaining))
    handler.end_headers()
    with path.open("rb") as fh:
        fh.seek(start)
        while remaining:
            block = fh.read(min(65536, remaining))
            if not block:
                break
            handler.wfile.write(block)
            remaining -= len(block)
