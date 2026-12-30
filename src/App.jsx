import { useCallback, useEffect, useRef, useState } from "react";
import Sidebar from "./components/Sidebar";
import LocalAgentBot from "./components/LocalAgentBot";
import TopBar from "./components/TopBar";
import OverviewView from "./views/OverviewView";
import EnsembleView from "./views/EnsembleView";
import OfficeView from "./views/OfficeView";
import MembersView from "./views/MembersView";
import TrafficView from "./views/TrafficView";
import AgentsView from "./views/AgentsView";
import InfraView from "./views/InfraView";
import NotesView from "./views/NotesView";
import FilesView from "./views/FilesView";
import DshView from "./views/DshView";
import LoginLogView from "./views/LoginLogView";
import { apiFetch, fetchStatusWithRtt } from "./utils/api";
import { useConcertoStream } from "./utils/stream";
import { VIEWS, fmtCST, fmtNet, fmtRel, isAlertAgent, splitAgents, svcState } from "./utils/format";

const POLL_SEC = 15;
const CLASH_POLL_MS = 10000;
const NAT_POLL_MS = 60000;

function readInitialView() {
  const h = window.location.hash.replace(/^#\/?/, "");
  return VIEWS.includes(h) ? h : "overview";
}

export default function App() {
  const [currentView, setCurrentView] = useState(readInitialView);
  const [railNarrow, setRailNarrow] = useState(false); // Always default expanded 288px
  const [mobileRailOpen, setMobileRailOpen] = useState(false);

  const [data, setData] = useState(null);
  const [tasksData, setTasksData] = useState(null);
  const [tasksError, setTasksError] = useState("");
  const [tasksLoading, setTasksLoading] = useState(false);
  const [lastTasksOkAt, setLastTasksOkAt] = useState(null);
  const [clientRttMs, setClientRttMs] = useState(null);
  const [lastOkAt, setLastOkAt] = useState(null);
  const [errorMsg, setErrorMsg] = useState("");
  const [loading, setLoading] = useState(false);
  const [countdown, setCountdown] = useState(POLL_SEC);
  const [agentsList, setAgentsList] = useState([]);
  const [marketplaceData, setClawhuntData] = useState(null);

  const [focusAgentKey, setFocusAgentKey] = useState(null);
  const [copiedIp, setCopiedIp] = useState(false);
  const [toast, setToast] = useState({ msg: "", isErr: false, visible: false });
  const [liveNotesCount, setLiveNotesCount] = useState(null);
  const [liveFilesCount, setLiveFilesCount] = useState(null);
  const [devicesData, setDevicesData] = useState(null);
  const [clashData, setClashData] = useState(null);
  const [clashError, setClashError] = useState("");
  const [clashLoading, setClashLoading] = useState(false);
  const [natData, setNatData] = useState(null);
  const [natError, setNatError] = useState("");
  const [natLoading, setNatLoading] = useState(false);
  const [loginSummary, setLoginSummary] = useState(null);

  const [quotaData, setQuotaData] = useState(null);
  const [watcher, setWatcher] = useState("");
  const [agentsError, setAgentsError] = useState("");
  const [chatTick, setChatTick] = useState(0);
  const [taskFocus, setTaskFocus] = useState(null);
  const [channel, setChannel] = useState("lobby");
  const inFlightRef = useRef(false);
  const tasksInFlightRef = useRef(0);
  const clashInFlightRef = useRef(false);
  const lastClashAtRef = useRef(0);
  const natInFlightRef = useRef(false);
  const lastNatAtRef = useRef(0);
  const tasksLoaded = useRef(false);
  const lastTasksAtRef = useRef(0);
  const copyTimerRef = useRef(null);
  const toastTimerRef = useRef(null);

  const showToast = useCallback((msg, isErr = false) => {
    setToast({ msg, isErr, visible: true });
    clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => {
      setToast(prev => ({ ...prev, visible: false }));
    }, 2400);
  }, []);

  const selectView = useCallback((viewId, updateHash = true) => {
    const next = VIEWS.includes(viewId) ? viewId : "overview";
    if (next !== "agents") setTaskFocus(null);
    if (next !== "ensemble") setChannel("lobby");
    setCurrentView(prev => {
      if (prev !== next) window.scrollTo({ top: 0, behavior: "auto" });
      return next;
    });
    setMobileRailOpen(false);
    if (updateHash && window.location.hash !== `#${next}`) {
      window.history.replaceState(null, "", `#${next}`);
    }
  }, []);

  const handleFocusAgent = useCallback(
    key => {
      setFocusAgentKey(key);
      selectView("agents");
    },
    [selectView]
  );

  const handleCopyIp = useCallback(
    async ip => {
      if (!ip) return;
      try {
        await navigator.clipboard.writeText(ip);
        setCopiedIp(true);
        showToast(`已复制出口 IP：${ip}`);
        clearTimeout(copyTimerRef.current);
        copyTimerRef.current = setTimeout(() => setCopiedIp(false), 1600);
      } catch {
        showToast("请手动复制出口 IP", true);
      }
    },
    [showToast]
  );

  const refreshAgents = useCallback(async () => {
    try {
      const res = await apiFetch("/api/agents");
      setAgentsList(res.agents || []);
      setWatcher(res.watcher || "");
      setAgentsError("");
    } catch (err) {
      setAgentsList([]);
      setAgentsError(err.message);
    }
  }, []);

  const refreshClawhunt = useCallback(async () => {
    try {
      const res = await apiFetch("/api/marketplace");
      if (res && typeof res === "object") setClawhuntData(res);
    } catch {
      setClawhuntData({ error: true });
    }
  }, []);

  const refreshTasks = useCallback(async (force = false, showSpinner = false) => {
    const request = ++tasksInFlightRef.current;
    if (showSpinner || !tasksLoaded.current) setTasksLoading(true);
    try {
      // Runtime expiry and external edits can change a snapshot without a revision bump.
      const snap = await apiFetch("/api/tasks");
      if (request !== tasksInFlightRef.current) return;
      setTasksData(snap);
      tasksLoaded.current = true;
      setTasksError("");
      lastTasksAtRef.current = Date.now();
      setLastTasksOkAt(lastTasksAtRef.current);
    } catch (err) {
      if (request === tasksInFlightRef.current) setTasksError(err.message);
    } finally {
      if (request === tasksInFlightRef.current) setTasksLoading(false);
    }
  }, []);

  const refreshClash = useCallback(async (force = false) => {
    if (clashInFlightRef.current && !force) return;
    clashInFlightRef.current = true;
    if (force || !lastClashAtRef.current) setClashLoading(true);
    try {
      const url = force ? "/api/clash/devices?refresh=1" : "/api/clash/devices";
      const snap = await apiFetch(url);
      setClashData(snap);
      setClashError("");
      lastClashAtRef.current = Date.now();
    } catch (err) {
      setClashError(err.message || "网络异常");
    } finally {
      clashInFlightRef.current = false;
      setClashLoading(false);
    }
  }, []);

  const refreshNat = useCallback(async (force = false) => {
    if (natInFlightRef.current && !force) return;
    natInFlightRef.current = true;
    if (force || !lastNatAtRef.current) setNatLoading(true);
    try {
      const url = force ? "/api/nat/traffic?refresh=1" : "/api/nat/traffic";
      const snap = await apiFetch(url);
      setNatData(snap);
      setNatError("");
      lastNatAtRef.current = Date.now();
    } catch (err) {
      setNatError(err.message || "网络异常");
    } finally {
      natInFlightRef.current = false;
      setNatLoading(false);
    }
  }, []);

  const refresh = useCallback(async (manual = false) => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    const shouldSpin = manual || !tasksLoaded.current;
    refreshTasks(false, manual);
    refreshAgents();
    refreshClawhunt();
    apiFetch("/api/quota").then(setQuotaData).catch(err => setQuotaData({ error: err.message }));
    if (shouldSpin) setLoading(true);
    try {
      const { data: snap, clientRttMs: rtt } = await fetchStatusWithRtt();
      setData(snap);
      setClientRttMs(rtt);
      setLastOkAt(Date.now());
      setErrorMsg("");
      apiFetch("/api/devices").then(setDevicesData).catch(() => {});
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      inFlightRef.current = false;
      if (shouldSpin) setLoading(false);
      setCountdown(POLL_SEC);
    }
  }, [refreshTasks, refreshAgents, refreshClawhunt]);

  const { connected: sseConnected } = useConcertoStream({
    enabled: true,
    onTasks: () => { refreshTasks(); refreshAgents(); },
    onChat: () => setChatTick(v => v + 1),
    onClawhunt: () => refreshClawhunt(),
    onAgents: () => refreshAgents()
  });

  useEffect(() => { if (!document.hidden) apiFetch("/api/login-log?range=24h&summary_only=1").then(setLoginSummary).catch(() => {}); }, [currentView]);

  /* Initial fetch + background prefetch of counts */
  useEffect(() => {
    refresh(false).then(() => {
      setTimeout(() => {
        apiFetch("/api/notes")
          .then(d => setLiveNotesCount(d.total ?? (d.notes || []).length))
          .catch(() => {});
        apiFetch("/api/files")
          .then(d => setLiveFilesCount((d.entries || []).length))
          .catch(() => {});
      }, 180);
    });
  }, [refresh, refreshAgents, refreshClawhunt]);

  /* 15s polling fallback (no 1s root clock state; clock lives inside TopBar) */
  useEffect(() => {
    // Poll even with SSE for TTL expiry, quota and host probes.
    const id = setInterval(() => {
      if (!document.hidden && !inFlightRef.current) {
        refresh(false);
        if (!sseConnected) setChatTick(v => v + 1);
      }
    }, POLL_SEC * 1000);
    return () => clearInterval(id);
  }, [refresh, sseConnected]);

  /* Refresh tasks immediately when switching to agents view if stale */
  useEffect(() => {
    if (currentView === "agents" && Date.now() - lastTasksAtRef.current > 2000) {
      refreshTasks();
    }
  }, [currentView, refreshTasks]);

  /* Clash device monitoring polling (>=5s interval, only on overview/infra while visible) */
  useEffect(() => {
    if (currentView !== "overview" && currentView !== "infra") return undefined;
    if (!document.hidden && (!lastClashAtRef.current || Date.now() - lastClashAtRef.current >= CLASH_POLL_MS)) {
      refreshClash(false);
    }
    const id = setInterval(() => {
      if (!document.hidden) {
        refreshClash(false);
      }
    }, CLASH_POLL_MS);
    const onVis = () => {
      if (!document.hidden && Date.now() - lastClashAtRef.current >= CLASH_POLL_MS) {
        refreshClash(false);
      }
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [currentView, refreshClash]);

  /* HK NAT traffic polling (gentle 60s interval, only on overview/traffic/infra while visible) */
  useEffect(() => {
    if (currentView !== "overview" && currentView !== "traffic" && currentView !== "infra") return undefined;
    if (!document.hidden && (!lastNatAtRef.current || Date.now() - lastNatAtRef.current >= NAT_POLL_MS)) {
      refreshNat(false);
    }
    const id = setInterval(() => {
      if (!document.hidden) {
        refreshNat(false);
      }
    }, NAT_POLL_MS);
    const onVis = () => {
      if (!document.hidden && Date.now() - lastNatAtRef.current >= NAT_POLL_MS) {
        refreshNat(false);
      }
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [currentView, refreshNat]);

  /* Refresh on tab return if stale */
  useEffect(() => {
    const onVis = () => {
      if (!document.hidden && !inFlightRef.current && (!lastOkAt || Date.now() - lastOkAt >= POLL_SEC * 1000)) {
        refresh();
      }
    };
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, [lastOkAt, refresh]);

  /* Hash navigation listener + Esc to close drawer */
  useEffect(() => {
    const onHash = () => {
      const h = window.location.hash.replace(/^#\/?/, "");
      if (VIEWS.includes(h)) selectView(h, false);
    };
    const onKey = e => {
      if (e.key === "Escape") setMobileRailOpen(false);
    };
    window.addEventListener("hashchange", onHash);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("hashchange", onHash);
      window.removeEventListener("keydown", onKey);
    };
  }, [selectView]);

  /* Derived health indicators (strictly using real probeable agents) */
  const sys = data?.system || {};
  const t = data?.traffic || {};
  const nodes = data?.nodes || [];
  const svcs = data?.services || [];
  const ly = data?.localagent || null;
  const counts = data?.counts || {};
  const { probeable } = splitAgents(data?.agents?.list || []);

  const realBadSvc = svcs.filter(s => svcState(s).kind === "err");
  const realDownNodes = nodes.filter(
    n => !n.listening && n.service_load !== "not-found" && n.service_load !== "unknown"
  );
  const unprobedAll = svcs.every(s => svcState(s).kind === "unk");
  const agAlerts = probeable.filter(isAlertAgent).length;

  let overallDot = "unk";
  let overallText = "连接中";
  if (errorMsg) {
    overallDot = "err";
    overallText = data ? "采样已断开" : "API 不通";
  } else if (data) {
    if (realBadSvc.length || realDownNodes.length) {
      overallDot = "err";
      overallText = `${realBadSvc.length + realDownNodes.length} 项异常`;
    } else if (agAlerts > 0) {
      overallDot = "warn";
      overallText = `${agAlerts} 项离线 / 卡点`;
    } else if (unprobedAll) {
      overallDot = "unk";
      overallText = "服务状态未知";
    } else {
      overallDot = "ok live";
      overallText = "运行正常";
    }
  }

  const quotaBytes = t.quota_bytes || 2000000000000;
  const quotaPct = t.used_bytes != null && quotaBytes ? (100 * t.used_bytes) / quotaBytes : null;
  const effectiveNotes = liveNotesCount ?? counts.notes;
  const effectiveFiles = liveFilesCount ?? counts.files;

  const waitingApprovalCount = (tasksData?.counts?.waiting_approval || 0) + (tasksData?.counts?.review || 0);
  const pendingMembersCount = agentsList.filter(a => a.status === "pending").length;
  const marketplaceAlertCount = marketplaceData?.summary?.alert_count || 0;
  const badges = {
    office: marketplaceAlertCount > 0 ? { text: `🚨${marketplaceAlertCount}`, cls: "err" } : null,
    members: pendingMembersCount > 0 ? { text: String(pendingMembersCount), cls: "warn" } : null,
    "login-log": loginSummary?.summary_24h?.anomaly_ip_count || 0,
    traffic:
      quotaPct != null && quotaPct >= 75
        ? { text: `${quotaPct.toFixed(0)}%`, cls: quotaPct >= 90 ? "err" : "warn" }
        : null,
    agents:
      waitingApprovalCount > 0
        ? { text: String(waitingApprovalCount), cls: "err" }
        : agAlerts > 0
          ? { text: String(agAlerts), cls: "warn" }
          : null,
    infra: realBadSvc.length > 0 ? { text: String(realBadSvc.length), cls: "err" } : null,
    notes: effectiveNotes > 0 ? { text: String(effectiveNotes), cls: "" } : null,
    files: effectiveFiles != null ? { text: String(effectiveFiles), cls: "" } : null
  };

  const health = {
    hostname: sys.hostname,
    iface: t.iface,
    uptimeS: sys.uptime_s,
    railDot: overallDot,
    nodeDot: realDownNodes.length ? "err" : nodes.some(n => n.listening) ? "ok live" : "unk",
    localagentDot: !ly?.available || ly.stale ? "unk" : ly.online ? "ok live" : "err",
    svcDot: realBadSvc.length ? "err" : svcs.some(s => s.active === "active") ? "ok" : "unk"
  };

  const shellCls = [
    "app-shell",
    railNarrow ? "is-rail-narrow" : "",
    mobileRailOpen ? "is-rail-open" : ""
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={shellCls}>
      <Sidebar
        currentView={currentView}
        onSelectView={view => selectView(view)}
        railNarrow={railNarrow}
        onToggleNarrow={() => setRailNarrow(v => !v)}
        onCloseMobile={() => setMobileRailOpen(false)}
        badges={badges}
        health={health}
        user={data?.user || "owner"}
        loading={loading}
        onRefresh={() => refresh(true)}
      />

      <div className="scrim" id="scrim" onClick={() => setMobileRailOpen(false)} />

      <div className="main">
        <div className="glow-backdrop" aria-hidden="true" />

        <TopBar
          currentView={currentView}
          onSelectView={view => selectView(view)}
          onOpenMobileRail={() => setMobileRailOpen(true)}
          overallDot={overallDot}
          overallText={overallText}
          sseConnected={sseConnected}
          countdown={countdown}
          loading={loading}
          onRefresh={() => refresh(true)}
        />

        <main className={`container${currentView === "dsh" ? " is-dsh" : ""}`}>
          {errorMsg ? (
            <div className="banner-err" role="alert">
              <span>
                /api/status 拉取失败（{errorMsg}）
                {lastOkAt ? ` · 保留 ${fmtRel(lastOkAt / 1000)} 快照` : " · 暂无可用数据"}，不编造指标。
              </span>
              {errorMsg.includes("SSO") ? (
                <a className="pill-primary" href="/sso/login?next=/" style={{ height: 30, padding: "0 12px", fontSize: 13 }}>
                  重新登录
                </a>
              ) : null}
            </div>
          ) : null}

          {agentsError && ["agents", "members", "overview", "ensemble"].includes(currentView) &&
            <div className="banner-err" role="alert">成员状态未知 · {agentsError}</div>}
          {currentView === "overview" ? (
            <OverviewView
              quotaData={quotaData}
              tasksData={tasksData}
              tasksError={tasksError}
              agentsList={agentsList}
              openTasks={(filter, id) => { setTaskFocus({ filter, id }); selectView("agents"); }}
              data={data}
              clientRttMs={clientRttMs}
              onSelectView={selectView}
              onFocusAgent={handleFocusAgent}
              onCopyIp={handleCopyIp}
              copiedIp={copiedIp}
              notesCount={liveNotesCount}
              filesCount={liveFilesCount}
              devicesData={devicesData}
              clashData={clashData}
              clashError={clashError}
              clashLoading={clashLoading}
              onRefreshClash={refreshClash}
              natData={natData}
              natError={natError}
              natLoading={natLoading}
              onRefreshNat={refreshNat}
              showToast={showToast}
            />
          ) : null}

          {currentView === "ensemble" && (
            <EnsembleView agentsList={agentsList} tasksData={tasksData} chatTick={chatTick}
              initialChannel={channel} onSelectView={selectView} showToast={showToast}
              onTasksChanged={() => refreshTasks(true)} />
          )}
          {currentView === "office" ? (
            <OfficeView
              marketplaceData={marketplaceData}
              onRefresh={refreshClawhunt}
              showToast={showToast}
            />
          ) : null}

          {currentView === "members" ? (
            <MembersView
              watcher={watcher}
              agentsList={agentsList}
              onAgentsChanged={refreshAgents}
              showToast={showToast}
            />
          ) : null}

          {currentView === "traffic" ? (
            <TrafficView
              data={data}
              clientRttMs={clientRttMs}
              onCopyIp={handleCopyIp}
              copiedIp={copiedIp}
              natData={natData}
              natError={natError}
              natLoading={natLoading}
              onRefreshNat={refreshNat}
            />
          ) : null}

          {currentView === "agents" ? (
            <AgentsView
              taskFocus={taskFocus}
              openChannel={id => { setChannel("task:" + id); selectView("ensemble"); }}
              data={data}
              tasksData={tasksData}
              tasksError={tasksError}
              tasksLoading={tasksLoading}
              lastTasksOkAt={lastTasksOkAt}
              agentsList={agentsList}
              onSelectView={selectView}
              onRefreshTasks={() => refreshTasks(true, true)}
              onTaskMutated={() => { refreshAgents(); refreshTasks(true, false); }}
              showToast={showToast}
              focusAgentKey={focusAgentKey}
              onClearFocus={() => setFocusAgentKey(null)}
            />
          ) : null}

          {currentView === "infra" ? (
            <InfraView
              data={data}
              clashData={clashData}
              clashError={clashError}
              clashLoading={clashLoading}
              onRefreshClash={refreshClash}
              natData={natData}
              natError={natError}
              natLoading={natLoading}
              onRefreshNat={refreshNat}
              showToast={showToast}
            />
          ) : null}
          {currentView === "login-log" ? <LoginLogView devicesData={devicesData} /> : null}

          <div style={{ display: currentView === "notes" ? "block" : "none" }}>
            <NotesView
              active={currentView === "notes"}
              onNotesCountChange={setLiveNotesCount}
              showToast={showToast}
            />
          </div>

          <div style={{ display: currentView === "files" ? "block" : "none" }}>
            <FilesView
              active={currentView === "files"}
              onFilesCountChange={setLiveFilesCount}
              showToast={showToast}
            />
          </div>

          {/* Keep dsh mounted once opened so its session/WebSocket survives view switches */}
          <div style={{ display: currentView === "dsh" ? "block" : "none" }}>
            <DshView active={currentView === "dsh"} />
          </div>

          <footer className="legal-footer">
            <span>
              数据来源：vnstat · /proc/stat · /proc/net/dev · HK NAT /proc/net/dev · sing-box · systemctl · /var/lib/office/agents.json · /var/lib/concerto-console/tasks.json · /srv/share（探不到如实标明，不编造指标）
            </span>
            <span>
              {data?.generated_at
                ? `最近采样 ${fmtCST(data.generated_at, true)} CST · 每 ${POLL_SEC}s 自动更新 · 本机总流量 ${fmtNet(t.used_bytes)}`
                : "等待首次采样"}
            </span>
          </footer>
        </main>
      </div>

      <LocalAgentBot />

      <div className={`toast${toast.visible ? " show" : ""}${toast.isErr ? " err" : ""}`} role="status" aria-live="polite">
        {toast.msg}
      </div>
    </div>
  );
}
