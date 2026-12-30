import { useEffect, useRef, useState } from "react";

/**
 * 云LocalAgent — cloud dsh web UI embedded same-origin at /dsh/.
 * The iframe only mounts after the view is first opened (so the console
 * does not boot dsh on every load), then stays mounted so switching
 * views does not drop the dsh session / WebSocket.
 * Auth: SSO protects /dsh/ at nginx; the dsh token/cookie is injected
 * server-side by nginx and never reaches the frontend.
 */
export default function DshView({ active }) {
  const [mounted, setMounted] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const frameRef = useRef(null);

  useEffect(() => {
    if (active) setMounted(true);
  }, [active]);

  const reload = () => {
    const frame = frameRef.current;
    if (!frame) return;
    setLoaded(false);
    try {
      frame.contentWindow.location.reload();
    } catch {
      frame.src = "/dsh/";
    }
  };

  return (
    <section className="view-pane dsh-view" aria-label="云LocalAgent dsh">
      <div className="view-head">
        <div>
          <h1 className="view-title">云LocalAgent</h1>
          <p className="view-sub">
            云端 dsh web · 同域 /dsh/ 内嵌 · SSO 保护，dsh 凭据由服务端注入，不进前端
          </p>
        </div>
        <div className="view-controls">
          <span className="pill-chip sm" title="iframe 加载状态">
            <span className={`dot sm ${mounted && loaded ? "ok live" : "unk"}`} />
            {mounted ? (loaded ? "已加载" : "加载中…") : "未打开"}
          </span>
          <button type="button" className="pill-chip" onClick={reload} disabled={!mounted}>
            重新加载
          </button>
          <a className="pill-primary" href="/dsh/" target="_blank" rel="noreferrer">
            新窗口打开
          </a>
        </div>
      </div>

      <div className="dsh-frame-card">
        {mounted ? (
          <iframe
            ref={frameRef}
            className="dsh-frame"
            src="/dsh/"
            title="云LocalAgent dsh web"
            allow="clipboard-read; clipboard-write"
            onLoad={() => setLoaded(true)}
          />
        ) : (
          <div className="dsh-frame-placeholder">打开本页后加载云端 dsh…</div>
        )}
      </div>
    </section>
  );
}
