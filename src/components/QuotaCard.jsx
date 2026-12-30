import { fmtCSTDateTime } from "../utils/format";

function Balance({ label, value, unit }) {
  const valid = Number.isFinite(value);
  return (
    <div className="quota-balance">
      <div><span>{label}</span><strong className="mono-num">{!valid ? "未知" : unit === "USD" ? `$${value.toFixed(2)}` : `${value}%`}</strong></div>
      {unit === "%" && <div className="quota-meter">{valid && <i style={{ width: `${value}%` }} />}</div>}
    </div>
  );
}

export default function QuotaCard({ quota }) {
  return (
    <article className="card quota-card">
      <div className="card-head">
        <h2 className="card-title">可用额度</h2>
        {quota?.poll_seconds && <span className="quota-meta">采样周期 {quota.poll_seconds / 60} 分钟</span>}
      </div>
      {quota?.error && <p role="alert" className="quota-error">额度未知 · {quota.error}</p>}
      {!quota && <p className="quota-meta">读取额度中…</p>}
      <div className="quota-grid">
        {quota?.accounts?.map(account => {
          const record = account.current;
          const value = record?.status === "ok" ? record.value : null;
          const official = account.account === "official_gpt";
          return (
            <div className="quota-account" key={account.account}>
              <div className="quota-account-head">
                <strong>{account.name}</strong>
                <span className="quota-meta">{record?.epoch ? fmtCSTDateTime(record.epoch) : official ? "待容器上报" : "暂无采样"}</span>
              </div>
              <div className="quota-values">
                {official ? <>
                  <Balance label="5 小时" value={value?.remaining_percent_5h} unit="%" />
                  <Balance label="本周" value={value?.remaining_percent_week} unit="%" />
                </> : <Balance label="剩余金额" value={value} unit="USD" />}
              </div>
              {record?.error && <div className="quota-error">{record.error}</div>}
            </div>
          );
        })}
      </div>
    </article>
  );
}
