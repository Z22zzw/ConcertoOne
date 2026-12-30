import { memo, useEffect, useState } from "react";
import { VIEWS, VIEW_TITLES, fmtCST } from "../utils/format";

const LiveClock = memo(function LiveClock() {
  const [text, setText] = useState(() => `${fmtCST(Math.floor(Date.now() / 1000), true)} CST`);
  useEffect(() => {
    const id = setInterval(() => {
      setText(`${fmtCST(Math.floor(Date.now() / 1000), true)} CST`);
    }, 1000);
    return () => clearInterval(id);
  }, []);
  return (
    <span className="clock-txt mono-num" id="clock">
      {text}
    </span>
  );
});

export default function TopBar({
  currentView,
  onSelectView,
  onOpenMobileRail,
  overallDot,
  overallText,
  sseConnected,
  countdown,
  loading,
  onRefresh
}) {
  const statusLabel = loading ? "刷新中" : sseConnected ? "实时" : `${countdown}s`;
  return (
    <>
      <header className="topbar">
        <div className="topbar-l">
          <button
            className="icon-btn mob-menu-btn"
            id="btn-mob-menu"
            type="button"
            title="展开导航"
            aria-label="展开导航"
            onClick={onOpenMobileRail}
          >
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
              <line x1="4" y1="7" x2="20" y2="7" />
              <line x1="4" y1="12" x2="20" y2="12" />
              <line x1="4" y1="17" x2="20" y2="17" />
            </svg>
          </button>
          <span className="topbar-crumb" id="topbar-crumb">
            {VIEW_TITLES[currentView] || "总览"}
          </span>
        </div>

        <div className="topbar-r">
          <LiveClock />
          <span className="pill-chip sm" id="overall-pill">
            <span className={`dot ${overallDot || "unk"}`} id="overall-dot" />
            <span id="overall">{overallText || "连接中"}</span>
          </span>
          <button
            className={`pill-primary${loading ? " is-loading" : ""}`}
            id="btn-refresh"
            type="button"
            title={sseConnected ? "SSE 实时连接中 · 点击手动同步" : "立即刷新"}
            style={{ height: 32, padding: "0 13px", fontSize: 13 }}
            onClick={onRefresh}
          >
            <span className="spin-icon">↻</span>
            <span id="btn-refresh-txt">{statusLabel}</span>
          </button>
        </div>
      </header>

      <nav className="mob-subnav" aria-label="快捷切换视图">
        {VIEWS.map(id => (
          <button
            key={id}
            type="button"
            data-view={id}
            className={currentView === id ? "active" : ""}
            onClick={() => onSelectView(id)}
          >
            {VIEW_TITLES[id]}
          </button>
        ))}
      </nav>
    </>
  );
}
