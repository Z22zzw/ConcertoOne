import { useEffect, useState } from "react";
import { apiFetch } from "../utils/api";
import { fmtCSTDateTime } from "../utils/format";

export default function LoginLogView({ devicesData }) {
  const [data, setData] = useState(null);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    apiFetch("/api/login-log?range=30d&limit=100")
      .then(res => {
        setData(res);
        setLoaded(true);
      })
      .catch(() => {
        setData({ entries: [], warnings: ["登录日志暂不可用"] });
        setLoaded(true);
      });
  }, []);

  const entries = data?.entries || [];
  const warnings = data?.warnings || [];
  const anomalyCount = data?.summary?.anomaly_count ?? 0;
  const totalCount = data?.total ?? 0;

  return (
    <section className="view-pane" aria-label="登录日志">
      <div className="view-head">
        <div>
          <h1 className="view-title">登录日志</h1>
          <p className="view-sub">当前在线设备、活跃会话与 SSO 登录安全审计</p>
        </div>
        <div className="view-controls">
          <span className="chart-meta-pill">近 30 天 · {totalCount} 条记录</span>
        </div>
      </div>

      <div className="quick-grid is-top">
        <article className="card">
          <div className="card-head">
            <h3 className="card-title">在线设备</h3>
            <span className="badge ok">{devicesData?.summary?.online_count ?? 0} 台在线</span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{devicesData?.summary?.online_count ?? "—"}</span>
            <span className="metric-unit">台活跃会话</span>
          </div>
          <div className="metric-sub">{devicesData?.summary?.unique_ips ?? 0} 个设备 IP</div>
        </article>

        <article className="card">
          <div className="card-head">
            <h3 className="card-title">审计记录</h3>
            <span className="badge sky">近 30 天</span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{data?.summary?.total_count ?? totalCount}</span>
            <span className="metric-unit">条事件</span>
          </div>
          <div className="metric-sub">
            成功 {data?.summary?.success_count ?? 0} · 失败 {data?.summary?.fail_count ?? 0}
          </div>
        </article>

        <article className="card">
          <div className="card-head">
            <h3 className="card-title">异常失败</h3>
            <span className={`badge ${anomalyCount > 0 ? "err" : "ok"}`}>
              {anomalyCount > 0 ? "需留意" : "正常"}
            </span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num" style={anomalyCount > 0 ? { color: "var(--err)" } : undefined}>
              {anomalyCount}
            </span>
            <span className="metric-unit">条触发阈值</span>
          </div>
          <div className="metric-sub">5 分钟 ≥3 次或 1 小时 ≥5 次失败</div>
        </article>
      </div>

      <div className="card audit-card">
        <div className="audit-card-head">
          <h2 className="card-title">审计记录</h2>
          <span className="badge">{totalCount} 条</span>
        </div>

        {warnings.length > 0 ? (
          <div className="audit-warn-bar" role="status">
            {warnings.join(" · ")}
          </div>
        ) : null}

        {!loaded ? (
          <div className="empty-state">正在读取登录审计记录…</div>
        ) : entries.length === 0 ? (
          <div className="empty-state">近 30 天暂无登录审计记录。</div>
        ) : (
          <div className="table-wrap">
            <table className="audit-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>结果</th>
                  <th>账号</th>
                  <th>设备 IP</th>
                  <th>原因</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((e, i) => {
                  const resMeta =
                    e.result === "success"
                      ? { label: "成功", cls: "ok" }
                      : e.result === "fail"
                        ? { label: "失败", cls: "err" }
                        : { label: "退出", cls: "" };
                  return (
                    <tr key={`${e.ts}:${i}`} className={e.is_anomaly ? "is-anomaly" : ""}>
                      <td className="mono-num cell-muted">{fmtCSTDateTime(e.ts)}</td>
                      <td>
                        <span className={`badge ${resMeta.cls}`}>{resMeta.label}</span>
                      </td>
                      <td>{e.account || "—"}</td>
                      <td className="mono-num">{e.ip || "—"}</td>
                      <td className="cell-muted">{e.reason || e.reason_code || "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
