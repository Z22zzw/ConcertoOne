import { fmtDur } from "../utils/format";

const NAV_GROUPS = [
  {
    label: "工作台",
    ariaLabel: "工作台视图",
    items: [
      {
        id: "overview",
        label: "总览",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <rect x="3" y="3" width="7" height="7" rx="1.5" />
            <rect x="14" y="3" width="7" height="7" rx="1.5" />
            <rect x="3" y="14" width="7" height="7" rx="1.5" />
            <rect x="14" y="14" width="7" height="7" rx="1.5" />
          </svg>
        )
      },
      {
        id: "agents",
        label: "任务推进",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" />
            <circle cx="9" cy="7" r="4" />
            <path d="M23 21v-2a4 4 0 0 0-3-3.87" />
            <path d="M16 3.13a4 4 0 0 1 0 7.75" />
          </svg>
        )
      },
      {
        id: "ensemble",
        label: "合奏讨论",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M20 14a4 4 0 0 1-4 4H9l-5 3v-6a4 4 0 0 1-1-3V7a4 4 0 0 1 4-4h9a4 4 0 0 1 4 4zM8 8h7m-7 5h4" />
          </svg>
        )
      },
      {
        id: "office",
        label: "像素办公室",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M3 21h18" />
            <path d="M5 21V7l7-4 7 4v14" />
            <rect x="9" y="13" width="6" height="8" rx="1" />
            <line x1="9" y1="9" x2="9.01" y2="9" />
            <line x1="15" y1="9" x2="15.01" y2="9" />
          </svg>
        )
      },
      {
        id: "members",
        label: "成员接入",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
            <circle cx="9" cy="7" r="4" />
            <line x1="19" y1="8" x2="19" y2="14" />
            <line x1="22" y1="11" x2="16" y2="11" />
          </svg>
        )
      }
    ]
  },
  {
    label: "监控",
    ariaLabel: "监控视图",
    items: [
      {
        id: "traffic",
        label: "流量与出口",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <polyline points="3 12 7 12 10 5 14 19 17 12 21 12" />
          </svg>
        )
      },
      {
        id: "infra",
        label: "主机与服务",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <rect x="2" y="3" width="20" height="8" rx="2" />
            <rect x="2" y="13" width="20" height="8" rx="2" />
            <line x1="6" y1="7" x2="6.01" y2="7" />
            <line x1="6" y1="17" x2="6.01" y2="17" />
          </svg>
        )
      }
      ,{
        id: "login-log", label: "登录日志",
        icon: (<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3l8 3v5c0 5-3.4 8.5-8 10-4.6-1.5-8-5-8-10V6z"/><rect x="9" y="10" width="6" height="5" rx="1"/><path d="M10 10V8a2 2 0 0 1 4 0v2"/></svg>)
      }
    ]
  },
  {
    label: "工具",
    ariaLabel: "工具视图",
    items: [
      {
        id: "notes",
        label: "闪念笔记",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" />
            <polyline points="14 3 14 9 20 9" />
            <line x1="8" y1="13" x2="16" y2="13" />
            <line x1="8" y1="17" x2="13" y2="17" />
          </svg>
        )
      },
      {
        id: "files",
        label: "文件",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
          </svg>
        )
      },
      {
        id: "dsh",
        label: "云LocalAgent",
        icon: (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M4 17l6-5-6-5" />
            <line x1="12" y1="19" x2="20" y2="19" />
          </svg>
        )
      }
    ]
  }
];

export default function Sidebar({
  currentView,
  onSelectView,
  railNarrow,
  onToggleNarrow,
  onCloseMobile,
  badges,
  health,
  user,
  loading,
  onRefresh
}) {
  const hostLine = health?.hostname
    ? `${health.hostname} · ${health.iface || "—"} · up ${fmtDur(health.uptimeS)}`
    : "正在探测东京节点…";

  return (
    <aside className="rail" id="rail" aria-label="控制台主导航">
      <div className="rail-top">
        <button
          className="rail-brand"
          type="button"
          onClick={() => onSelectView("overview")}
          title="Concerto Console · 回到总览"
        >
          <svg className="sparkle" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M12 2C12.3 7.1 16.9 11.7 22 12C16.9 12.3 12.3 16.9 12 22C11.7 16.9 7.1 12.3 2 12C7.1 11.7 11.7 7.1 12 2Z"
              fill="url(#gem-grad)"
            />
            <defs>
              <linearGradient id="gem-grad" x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
                <stop offset="0%" stopColor="#0b57d0" />
                <stop offset="55%" stopColor="#5da9d6" />
                <stop offset="100%" stopColor="#9dd2ff" />
              </linearGradient>
            </defs>
          </svg>
          <span className="rail-brand-text">
            <span className="rail-brand-title">Concerto Console</span>
            <span className="rail-brand-sub">Tokyo VPS · 统一控制台</span>
          </span>
        </button>

        {/* Desktop toggles between 288px and 72px icon rail (never 0); mobile closes drawer */}
        <button
          className="icon-btn"
          id="btn-rail-toggle"
          type="button"
          title={railNarrow ? "展开侧栏 (288px)" : "切换窄图标栏 (72px)"}
          aria-label={railNarrow ? "展开侧栏" : "切换窄图标栏"}
          onClick={() => {
            if (window.innerWidth <= 960) onCloseMobile();
            else onToggleNarrow();
          }}
        >
          <svg
            width="20"
            height="20"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <rect x="3" y="4" width="18" height="16" rx="3" />
            <line x1="9" y1="4" x2="9" y2="20" />
          </svg>
        </button>
      </div>

      <div className="rail-groups">
        {NAV_GROUPS.map(group => (
          <div className="rail-group" key={group.label}>
            <div className="rail-label">
              <span>{group.label}</span>
            </div>
            <nav className="rail-nav" aria-label={group.ariaLabel}>
              {group.items.map(item => {
                const active = currentView === item.id;
                const badge = badges?.[item.id];
                return (
                  <button
                    key={item.id}
                    type="button"
                    data-view={item.id}
                    title={item.label}
                    aria-current={active ? "page" : undefined}
                    className={`rail-nav-item${active ? " active" : ""}`}
                    onClick={() => onSelectView(item.id)}
                  >
                    {item.icon}
                    <span className="rail-nav-label">{item.label}</span>
                    {badge && badge.text ? (
                      <span className={`rail-badge${badge.cls ? " " + badge.cls : ""}`}>{badge.text}</span>
                    ) : null}
                  </button>
                );
              })}
            </nav>
          </div>
        ))}
      </div>

      <div className="rail-foot">
        <div className="rail-health">
          <div className="rail-loc-top">
            <div className="rail-loc-main">
              <span className={`dot ${health?.railDot || "unk"}`} id="rail-dot" />
              <span className="underline">Tokyo VPS</span>
            </div>
            <button
              className={`icon-btn${loading ? " is-loading" : ""}`}
              id="btn-refresh-loc"
              type="button"
              title="立即探测"
              aria-label="立即探测"
              style={{ width: 26, height: 26 }}
              onClick={onRefresh}
            >
              <svg
                className="spin-icon"
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <polyline points="23 4 23 10 17 10" />
                <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
              </svg>
            </button>
          </div>
          <div className="rail-loc-sub" id="rail-hostline" title={hostLine}>
            {hostLine}
          </div>
          <div className="rail-mini-grid">
            <button
              className="rail-mini-btn"
              type="button"
              onClick={() => onSelectView("traffic")}
              title="查看出口节点"
            >
              <span className={`dot sm ${health?.nodeDot || "unk"}`} />
              <span>节点</span>
            </button>
            <button
              className="rail-mini-btn"
              type="button"
              onClick={() => onSelectView("agents")}
              title="查看本机LocalAgent"
            >
              <span className={`dot sm ${health?.localagentDot || "unk"}`} />
              <span>LocalAgent</span>
            </button>
            <button
              className="rail-mini-btn"
              type="button"
              onClick={() => onSelectView("infra")}
              title="查看服务健康"
            >
              <span className={`dot sm ${health?.svcDot || "unk"}`} />
              <span>服务</span>
            </button>
          </div>
        </div>

        <div className="rail-account" title={`${user || "owner"} · SSO 已登录`}>
          <div className="rail-user">
            <span className="rail-user-av">{String(user || "W").slice(0, 1).toUpperCase()}</span>
            <div className="rail-user-meta">
              <span className="rail-user-name">{user || "owner"}</span>
              <span className="rail-user-sub">SSO 已登录</span>
            </div>
          </div>
          <a className="rail-logout" href="/api/logout" title="退出当前 SSO 会话">
            退出
          </a>
        </div>

        <button
          className={`pill-primary full${loading ? " is-loading" : ""}`}
          id="btn-refresh-rail"
          type="button"
          title="立即刷新"
          onClick={onRefresh}
        >
          <span className="spin-icon">↻</span>
          <span className="btn-refresh-lbl">{loading ? "刷新中…" : "立即刷新"}</span>
        </button>
      </div>
    </aside>
  );
}
