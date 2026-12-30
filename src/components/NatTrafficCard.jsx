import { fmtDur, fmtMbps, fmtNet, fmtRate, fmtRel } from "../utils/format";

function fmtQuota(bytes) {
  const b = bytes || 233000000000;
  return fmtNet(b).replace(/\.00\s+(GB|TB)$/, " $1");
}

function pctTone(pct) {
  if (pct == null || !Number.isFinite(pct)) return "";
  if (pct >= 90) return "err";
  if (pct >= 75) return "warn";
  return "";
}

function expiryTone(daysLeft) {
  if (daysLeft == null || !Number.isFinite(daysLeft)) return "";
  if (daysLeft <= 3) return "err";
  if (daysLeft <= 7) return "warn";
  return "";
}

function expiryLabel(expiresAt, daysLeft) {
  if (!expiresAt) return "到期日未设置";
  if (daysLeft == null || !Number.isFinite(daysLeft)) return `${expiresAt} 到期`;
  if (daysLeft < 0) return `${expiresAt} 已过期 ${Math.abs(daysLeft)} 天`;
  if (daysLeft === 0) return `${expiresAt} 今日到期`;
  return `${expiresAt} 到期 · 剩 ${daysLeft} 天`;
}

export default function NatTrafficCard({
  natData,
  natError = "",
  natLoading = false,
  onRefresh,
  variant = "compact", // "compact" (Overview / Infra) | "full" (Traffic)
  onSelectTraffic
}) {
  const isFull = variant === "full";
  const d = natData || null;
  const quotaBytes = d?.quota_bytes || 233000000000;
  const quotaLabel = fmtQuota(quotaBytes);
  const usedBytes = d?.used_bytes;
  const remainingBytes = d?.remaining_bytes;
  const usedPct = d?.used_pct;
  const fillCls = pctTone(usedPct);
  const pctBadgeCls = fillCls || (usedPct != null ? "sky" : "");
  const hasUsage = usedBytes != null && Number.isFinite(usedBytes);
  const hasRate = d?.online && d?.rx_bps != null && d?.tx_bps != null;
  const totalBps = hasRate ? (d.total_bps ?? d.rx_bps + d.tx_bps) : null;
  const iface = d?.iface || "eth0";
  const basisText = d?.counting_basis || `${iface} 收+发（双向累计，重启不丢 · SI 1000 进制）`;

  const statusBadge = (() => {
    if (!d && !natError) return { cls: "", dot: "unk", text: "读取中" };
    if (!d && natError) return { cls: "err", dot: "err", text: "不可达" };
    if (d && !d.configured) return { cls: "warn", dot: "warn", text: "未配置" };
    if (d?.online) return { cls: "ok", dot: "ok live", text: "在线" };
    return { cls: hasUsage ? "warn" : "err", dot: hasUsage ? "warn" : "err", text: "离线快照" };
  })();

  const noticeText = (() => {
    if (natError) {
      return `NAT 流量接口暂不可达（${natError}）${hasUsage ? "，已保留上次落盘统计" : ""}`;
    }
    if (d && !d.configured) {
      return "尚未配置香港 NAT SSH 监控参数（/etc/concerto-nat.env）。";
    }
    if (d && !d.online && d.error) {
      return `香港 NAT 暂不可达（${d.error}）${hasUsage ? "，当前展示上次落盘数据" : ""}`;
    }
    return "";
  })();

  return (
    <section
      className={`card nat-card${isFull ? " is-full" : " is-compact"}`}
      aria-label="香港 NAT 流量监控"
    >
      <div className="card-head nat-head">
        <div className="nat-head-left">
          <h2 className="card-title">{d?.label || "香港 NAT 入口"}</h2>
          <span className={`badge ${statusBadge.cls}`}>
            <span className={`dot sm ${statusBadge.dot}`} />
            {statusBadge.text}
          </span>
          <span className={`badge ${expiryTone(d?.days_left)}`}>
            {expiryLabel(d?.expires_at || "2027-01-28", d?.days_left)}
          </span>
        </div>
        <div className="nat-head-right">
          {usedPct != null ? (
            <span className={`badge ${pctBadgeCls} mono-num`}>{usedPct.toFixed(1)}%</span>
          ) : null}
          {onRefresh ? (
            <button
              className="clash-ghost-btn"
              type="button"
              disabled={natLoading}
              onClick={() => onRefresh(true)}
            >
              {natLoading ? "刷新中…" : "刷新"}
            </button>
          ) : null}
        </div>
      </div>

      {noticeText ? (
        <div className={`clash-notice${d?.online === false && !hasUsage ? " is-warn" : ""}`} role="status">
          {noticeText}
        </div>
      ) : null}

      {isFull ? (
        <>
          <div className="metric-main">
            <span className="metric-val mono-num">{hasUsage ? fmtNet(usedBytes) : "—"}</span>
            <span className="metric-unit">/ {quotaLabel}</span>
          </div>
          <div className="metric-sub">
            {hasUsage
              ? `↓ ${fmtNet(d.rx_bytes)} 入站 · ↑ ${fmtNet(d.tx_bytes)} 出站`
              : "等待首次采样"}
            {d?.plan ? ` · ${d.plan}` : ""}
            {d?.uptime_s != null ? ` · 运行 ${fmtDur(d.uptime_s)}` : ""}
          </div>
          <div className="progress-track">
            <div className={`progress-fill ${fillCls}`} style={{ width: `${Math.min(100, usedPct || 0)}%` }} />
          </div>
          <div className="nat-summary-row">
            <div className="soft-tile">
              <div className="soft-tile-k">剩余流量</div>
              <div className="soft-tile-v mono-num">
                {remainingBytes != null ? fmtNet(remainingBytes) : "—"}
              </div>
              <div className="soft-tile-s">
                {d?.overage_bytes > 0 ? `已超出 ${fmtNet(d.overage_bytes)}` : `总额度 ${quotaLabel}`}
              </div>
            </div>
            <div className="soft-tile">
              <div className="soft-tile-k">当前速率</div>
              <div className="soft-tile-v mono-num" style={{ color: hasRate ? "var(--link)" : "var(--ink-quiet)" }}>
                {hasRate ? `↓ ${fmtRate(d.rx_bps)}` : "等待采样"}
              </div>
              <div className="soft-tile-s">
                {hasRate
                  ? `↑ ${fmtRate(d.tx_bps)}${totalBps != null ? ` · ${fmtMbps(totalBps)}` : ""}`
                  : "相邻两次采样差分计算"}
              </div>
            </div>
            <div className="soft-tile">
              <div className="soft-tile-k">到期时间</div>
              <div className="soft-tile-v mono-num">{d?.expires_at || "2027-01-28"}</div>
              <div className="soft-tile-s">
                {d?.days_left != null
                  ? d.days_left >= 0
                    ? `距到期还剩 ${d.days_left} 天`
                    : `已过期 ${Math.abs(d.days_left)} 天`
                  : "—"}
              </div>
            </div>
            <div className="soft-tile">
              <div className="soft-tile-k">计数方式</div>
              <div className="soft-tile-v mono-num">{iface} 双向</div>
              <div className="soft-tile-s">
                {d?.reboot_count > 0 ? `已累计 ${d.reboot_count} 次重启` : "落盘防重启清零"}
              </div>
            </div>
          </div>
        </>
      ) : (
        <>
          <div className="nat-compact-row">
            <div className="nat-compact-primary">
              <span className="nat-compact-val mono-num">{hasUsage ? fmtNet(usedBytes) : "—"}</span>
              <span className="nat-compact-unit mono-num">/ {quotaLabel}</span>
            </div>
            <div className="nat-compact-stats mono-num">
              <span>
                剩余 <strong>{remainingBytes != null ? fmtNet(remainingBytes) : "—"}</strong>
              </span>
              <span className="clash-sep">·</span>
              <span>
                ↓ {fmtNet(d?.rx_bytes)} · ↑ {fmtNet(d?.tx_bytes)}
              </span>
              {hasRate ? (
                <>
                  <span className="clash-sep">·</span>
                  <span className="nat-rate-inline">
                    ↓ {fmtRate(d.rx_bps)} / ↑ {fmtRate(d.tx_bps)}
                  </span>
                </>
              ) : null}
            </div>
          </div>
          <div className="progress-track nat-progress">
            <div className={`progress-fill ${fillCls}`} style={{ width: `${Math.min(100, usedPct || 0)}%` }} />
          </div>
        </>
      )}

      <div className="card-foot nat-foot">
        <span className="nat-foot-note">
          口径：{basisText}
          {d?.cycle_start ? ` · 统计自 ${d.cycle_start}` : ""}
          {d?.last_sample_ts ? ` · 采样于 ${fmtRel(d.last_sample_ts)}` : ""}
        </span>
        {onSelectTraffic ? (
          <button className="pill-link" type="button" onClick={onSelectTraffic}>
            查看流量明细 →
          </button>
        ) : d?.plan && !isFull ? (
          <span className="clash-sync-hint">{d.plan}</span>
        ) : null}
      </div>
    </section>
  );
}
