export const VIEWS = ["overview", "agents", "ensemble", "office", "members", "traffic", "infra", "login-log", "notes", "files", "dsh"];

export const VIEW_TITLES = {
  overview: "总览",
  ensemble: "合奏讨论",
  office: "像素办公室",
  agents: "任务推进",
  members: "成员接入",
  traffic: "流量与出口",
  infra: "主机与服务",
  "login-log": "登录日志",
  notes: "闪念笔记",
  files: "文件",
  dsh: "云LocalAgent"
};

export const AVATAR_MAP = {
  muse: "",
  codex: "",
  localagent: "",
  localagentCloud: "",
  reviewer: "",
  critic: "",
  worker: ""
};

export const AGENT_STATUS = {
  online:      { cls: "ok",   dot: "ok", label: "在线",   group: "online" },
  working:     { cls: "ok",   dot: "ok live", label: "工作中", group: "active" },
  running:     { cls: "ok",   dot: "ok live", label: "运行中", group: "active" },
  active:      { cls: "", dot: "idle", label: "已启用", group: "online" },
  in_progress: { cls: "ok",   dot: "ok live", label: "推进中", group: "active" },
  busy:        { cls: "ok",   dot: "ok live", label: "忙碌",   group: "active" },
  blocked:     { cls: "warn", dot: "warn",    label: "卡住",   group: "alert"  },
  stuck:       { cls: "warn", dot: "warn",    label: "卡住",   group: "alert"  },
  waiting:     { cls: "warn", dot: "warn",    label: "等待",   group: "alert"  },
  paused:      { cls: "warn", dot: "warn",    label: "暂停",   group: "alert"  },
  offline:     { cls: "err",  dot: "err",     label: "离线",   group: "alert"  },
  error:       { cls: "err",  dot: "err",     label: "异常",   group: "alert"  },
  failed:      { cls: "err",  dot: "err",     label: "失败",   group: "alert"  },
  idle:        { cls: "",     dot: "idle",    label: "待命",   group: "idle"   },
  done:        { cls: "",     dot: "idle",    label: "已完成", group: "idle"   },
  completed:   { cls: "",     dot: "idle",    label: "已完成", group: "idle"   },
  unprobeable: { cls: "",     dot: "unk",     label: "探不到", group: "unk"    },
  unknown:     { cls: "",     dot: "unk",     label: "探不到", group: "unk"    }
};

export function fmtNet(b) {
  if (b == null || !Number.isFinite(b)) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = Math.max(0, b);
  while (v >= 1000 && i < u.length - 1) {
    v /= 1000;
    i += 1;
  }
  return (v >= 100 ? v.toFixed(1) : v.toFixed(2)) + " " + u[i];
}

export function fmtIEC(b) {
  if (b == null || !Number.isFinite(b)) return "—";
  const u = ["B", "KiB", "MiB", "GiB", "TiB"];
  let i = 0;
  let v = Math.max(0, b);
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024;
    i += 1;
  }
  return (v >= 100 ? v.toFixed(1) : v.toFixed(2)) + " " + u[i];
}

export function fmtRate(bps) {
  return bps == null || !Number.isFinite(bps) ? "—" : `${fmtNet(bps)}/s`;
}

export function fmtMbps(bps) {
  if (bps == null || !Number.isFinite(bps)) return "—";
  const mbps = (bps * 8) / 1e6;
  return (mbps >= 100 ? mbps.toFixed(0) : mbps >= 10 ? mbps.toFixed(1) : mbps.toFixed(2)) + " Mbps";
}

export function fmtDur(s) {
  if (s == null || !Number.isFinite(s)) return "—";
  const sec = Math.max(0, Math.floor(s));
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

export function fmtRel(ts) {
  if (!ts) return "—";
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 5) return "刚刚";
  if (s < 60) return `${s}s 前`;
  if (s < 3600) return `${Math.floor(s / 60)}m 前`;
  if (s < 86400) return `${Math.floor(s / 3600)}h 前`;
  return `${Math.floor(s / 86400)}d 前`;
}

export function fmtCST(tsSec, withSec = false) {
  if (!tsSec) return "—";
  return new Date(tsSec * 1000).toLocaleTimeString("zh-CN", {
    hour12: false,
    timeZone: "Asia/Shanghai",
    hour: "2-digit",
    minute: "2-digit",
    ...(withSec ? { second: "2-digit" } : {})
  });
}

export function fmtCSTDateTime(tsSec) {
  if (!tsSec) return "—";
  const d = new Date(tsSec * 1000);
  const date = d
    .toLocaleDateString("zh-CN", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit"
    })
    .replace(/\//g, "-");
  return `${date} ${fmtCST(tsSec)}`;
}

export function avatarFor(agent) {
  const explicit = String(agent?.avatar || "").trim();
  if (explicit) return explicit;
  const id = String(agent?.id || "").toLowerCase();
  const nm = String(agent?.name || "").toLowerCase();
  if (nm.includes("云LocalAgent") || id.includes("localagent-cloud") || id === "dsh" || nm.startsWith("dsh")) {
    return AVATAR_MAP.localagentCloud;
  }
  for (const key of Object.keys(AVATAR_MAP)) {
    if (id === key || id.includes(key) || nm.includes(key)) return AVATAR_MAP[key];
  }
  if (nm.includes("LocalAgent")) return AVATAR_MAP.localagent;
  if (nm.includes("Worker")) return AVATAR_MAP.worker;
  return null;
}

export function agentKey(a) {
  return String(a?.id || a?.name || "").toLowerCase();
}

export function agentStatusMeta(status) {
  if (!status) return AGENT_STATUS.unknown;
  const k = String(status).toLowerCase();
  return AGENT_STATUS[k] || { cls: "", dot: "idle", label: String(status), group: "idle" };
}

export function isAlertAgent(a) {
  const meta = agentStatusMeta(a?.status);
  return meta.group === "alert" || Boolean(a?.blocker || a?.error);
}

/**
 * Splits raw /api/status agents into probeable real-probe agents vs
 * unprobeable external container agents so fake "探不到" cards are never counted or rendered.
 */
export function splitAgents(list) {
  const probeable = [];
  const unprobeable = [];
  for (const a of list || []) {
    const st = String(a?.status || "").toLowerCase();
    const src = String(a?.source || "");
    if (st === "unprobeable" || st === "unknown" || src.includes("状态不可探")) {
      unprobeable.push(a);
    } else {
      probeable.push(a);
    }
  }
  return { probeable, unprobeable };
}

export function svcState(s) {
  if (s.active === "active") {
    return { kind: "ok", text: s.since ? fmtDur(Date.now() / 1000 - s.since) : "active" };
  }
  if (s.load === "not-found") return { kind: "unk", text: "未部署" };
  if (s.load === "masked") return { kind: "unk", text: "已屏蔽" };
  if (s.active === "activating" || s.active === "reloading") return { kind: "warn", text: "启动中" };
  if (s.active === "unknown" || !s.active) return { kind: "unk", text: "探不到" };
  return { kind: "err", text: s.sub && s.sub !== "dead" ? s.sub : s.active };
}

export function isPreviewableFile(entry) {
  if (!entry || entry.is_dir || entry.size > 2 * 1024 * 1024) return false;
  const m = entry.mime || "";
  return (
    (m.startsWith("image/") && m !== "image/svg+xml") ||
    (m.startsWith("text/") && m !== "text/html") ||
    m === "application/json" ||
    /\.(md|txt|log|json|yaml|yml|py|sh|conf|ini|csv)$/i.test(entry.name)
  );
}
