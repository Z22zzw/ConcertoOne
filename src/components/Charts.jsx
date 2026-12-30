import { useCallback, useEffect, useRef, useState } from "react";
import { fmtCST, fmtNet } from "../utils/format";

const CHART_FONT = "11px 'Google Sans Flex','Google Sans',-apple-system,BlinkMacSystemFont,sans-serif";
const CHART_EMPTY_FONT = "13px 'Google Sans Flex','Google Sans',-apple-system,BlinkMacSystemFont,sans-serif";

function prepCanvas(cv) {
  if (!cv) return null;
  const r = cv.getBoundingClientRect();
  if (r.width < 10 || r.height < 10) return null;
  const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
  const w = Math.floor(r.width);
  const h = Math.floor(r.height);
  if (cv.width !== Math.floor(w * dpr) || cv.height !== Math.floor(h * dpr)) {
    cv.width = Math.floor(w * dpr);
    cv.height = Math.floor(h * dpr);
  }
  const ctx = cv.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return [ctx, w, h];
}

function FloatingTip({ tip }) {
  if (!tip) return null;
  const left = Math.min(window.innerWidth - 180, Math.max(12, tip.x + 14));
  const top = Math.min(window.innerHeight - 100, Math.max(12, tip.y - 72));
  return (
    <div className="chart-tip" style={{ left, top }}>
      {tip.text}
    </div>
  );
}

export function Traffic5mChart({ series, nowTs }) {
  const cvRef = useRef(null);
  const plotRef = useRef([]);
  const [hoverIdx, setHoverIdx] = useState(-1);
  const [tip, setTip] = useState(null);

  const pts = (series || [])
    .filter(p => p.ts >= (nowTs - 6 * 3600) - 300 && p.ts <= nowTs + 300)
    .sort((a, b) => a.ts - b.ts);
  const maxVal = pts.length ? Math.max(1, ...pts.map(p => Math.max(p.rx || 0, p.tx || 0))) : 1;

  const draw = useCallback(
    (activeIdx = hoverIdx) => {
      const prep = prepCanvas(cvRef.current);
      if (!prep) return;
      const [ctx, W, H] = prep;
      ctx.clearRect(0, 0, W, H);
      plotRef.current = [];

      const tEnd = nowTs;
      const tStart = tEnd - 6 * 3600;
      const padL = 6;
      const padR = 64;
      const padT = 10;
      const padB = 22;
      const plotW = Math.max(10, W - padL - padR);
      const plotH = Math.max(10, H - padT - padB);

      if (pts.length && pts[0].ts > tStart + 600) {
        const xCov = padL + plotW * Math.max(0, Math.min(1, (pts[0].ts - tStart) / (tEnd - tStart)));
        ctx.fillStyle = "#faf9f9";
        ctx.fillRect(padL, padT, xCov - padL, plotH);
        ctx.strokeStyle = "#e4e3e3";
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(Math.round(xCov) + 0.5, padT);
        ctx.lineTo(Math.round(xCov) + 0.5, padT + plotH);
        ctx.stroke();
        ctx.setLineDash([]);
      }

      ctx.font = CHART_FONT;
      ctx.textAlign = "left";
      [0, 0.5, 1].forEach(f => {
        const y = Math.round(padT + plotH * (1 - f)) + 0.5;
        ctx.strokeStyle = f === 0 ? "#e6e5e5" : "#f2f0f0";
        ctx.setLineDash(f === 0 ? [] : [3, 3]);
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(padL + plotW, y);
        ctx.stroke();
        ctx.setLineDash([]);
        if (pts.length) {
          ctx.fillStyle = "#737373";
          ctx.fillText(f === 0 ? "0" : fmtNet(maxVal * f), padL + plotW + 8, y + 3.5);
        }
      });

      ctx.fillStyle = "#737373";
      [0, 2 / 6, 4 / 6, 1].forEach((f, idx) => {
        const x = padL + plotW * f;
        const ts = tStart + (tEnd - tStart) * f;
        ctx.textAlign = idx === 0 ? "left" : idx === 3 ? "right" : "center";
        ctx.fillText(idx === 3 ? "现在" : fmtCST(ts), x, H - 5);
      });

      if (pts.length < 2) {
        ctx.fillStyle = "#737373";
        ctx.font = CHART_EMPTY_FONT;
        ctx.textAlign = "center";
        ctx.fillText(
          pts.length ? "5 分钟采样刚起步（仅 1 个点）" : "vnstat 尚无 5 分钟序列（探不到）",
          padL + plotW / 2,
          padT + plotH / 2 + 4
        );
        return;
      }

      const mapped = pts.map(p => ({
        x: padL + plotW * Math.max(0, Math.min(1, (p.ts - tStart) / (tEnd - tStart))),
        yRx: padT + plotH * (1 - (p.rx || 0) / maxVal),
        yTx: padT + plotH * (1 - (p.tx || 0) / maxVal),
        p
      }));
      plotRef.current = mapped;

      const drawSeries = (yKey, color, width, useGrad) => {
        let seg = [];
        const flush = () => {
          if (seg.length < 2) {
            seg = [];
            return;
          }
          ctx.beginPath();
          seg.forEach((pt, i) => (i ? ctx.lineTo(pt.x, pt[yKey]) : ctx.moveTo(pt.x, pt[yKey])));
          ctx.strokeStyle = color;
          ctx.lineWidth = width;
          ctx.lineJoin = "round";
          ctx.lineCap = "round";
          ctx.stroke();
          if (useGrad) {
            ctx.lineTo(seg[seg.length - 1].x, padT + plotH);
            ctx.lineTo(seg[0].x, padT + plotH);
            ctx.closePath();
            const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
            grad.addColorStop(0, "rgba(157,210,255,0.45)");
            grad.addColorStop(1, "rgba(194,226,253,0.02)");
            ctx.fillStyle = grad;
            ctx.fill();
          }
          seg = [];
        };
        mapped.forEach((pt, i) => {
          if (i > 0 && pt.p.ts - mapped[i - 1].p.ts > 720) flush();
          seg.push(pt);
        });
        flush();
      };

      drawSeries("yTx", "#8b9094", 1.6, false);
      drawSeries("yRx", "#0b57d0", 2.1, true);

      if (activeIdx >= 0 && mapped[activeIdx]) {
        const pt = mapped[activeIdx];
        ctx.strokeStyle = "#9dd2ff";
        ctx.lineWidth = 1.25;
        ctx.beginPath();
        ctx.moveTo(Math.round(pt.x) + 0.5, padT);
        ctx.lineTo(Math.round(pt.x) + 0.5, padT + plotH);
        ctx.stroke();
        [
          [pt.yTx, "#8b9094"],
          [pt.yRx, "#0b57d0"]
        ].forEach(([y, col]) => {
          ctx.fillStyle = "#ffffff";
          ctx.beginPath();
          ctx.arc(pt.x, y, 4.5, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = col;
          ctx.beginPath();
          ctx.arc(pt.x, y, 3, 0, Math.PI * 2);
          ctx.fill();
        });
      }
    },
    [hoverIdx, maxVal, nowTs, pts]
  );

  useEffect(() => {
    draw(hoverIdx);
    const parent = cvRef.current?.parentElement;
    if (!parent || typeof ResizeObserver === "undefined") return;
    let timer = null;
    const ro = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => draw(hoverIdx), 60);
    });
    ro.observe(parent);
    return () => {
      clearTimeout(timer);
      ro.disconnect();
    };
  }, [draw, hoverIdx]);

  const handlePointer = e => {
    if (!plotRef.current.length) return;
    const r = cvRef.current.getBoundingClientRect();
    const x = e.clientX - r.left;
    let best = -1;
    let bestDist = Infinity;
    plotRef.current.forEach((pt, i) => {
      const d = Math.abs(pt.x - x);
      if (d < bestDist) {
        bestDist = d;
        best = i;
      }
    });
    if (best >= 0 && bestDist <= 28) {
      const pt = plotRef.current[best];
      setHoverIdx(best);
      setTip({
        x: e.clientX,
        y: e.clientY,
        text: `${fmtCST(pt.p.ts)} CST (5m)\n↓ rx ${fmtNet(pt.p.rx)}\n↑ tx ${fmtNet(pt.p.tx)}\n合计 ${fmtNet(
          (pt.p.rx || 0) + (pt.p.tx || 0)
        )}`
      });
    } else {
      setHoverIdx(-1);
      setTip(null);
    }
  };

  return (
    <div className="chart-card">
      <div className="chart-head">
        <div className="chart-title">
          近 6 小时 · 5 分钟粒度
          <span className="chart-span">
            {pts.length ? `(${fmtCST(pts[0].ts)} – ${fmtCST(pts[pts.length - 1].ts)} CST)` : ""}
          </span>
        </div>
        <span className="chart-meta-pill">{pts.length ? `峰值/5m ${fmtNet(maxVal)}` : "峰值/5m —"}</span>
      </div>
      <div className="cv-wrap sm">
        <canvas
          ref={cvRef}
          onPointerMove={handlePointer}
          onPointerDown={handlePointer}
          onPointerLeave={() => {
            setHoverIdx(-1);
            setTip(null);
          }}
          onPointerCancel={() => {
            setHoverIdx(-1);
            setTip(null);
          }}
        />
      </div>
      <FloatingTip tip={tip} />
    </div>
  );
}

export function TrafficDaysChart({ days, daySpan, serverDate, serverTz, vnstatSince }) {
  const cvRef = useRef(null);
  const plotRef = useRef([]);
  const [hoverIdx, setHoverIdx] = useState(-1);
  const [tip, setTip] = useState(null);

  const baseDateStr = serverDate || new Date().toISOString().slice(0, 10);
  const [yy, mm, dd] = baseDateStr.split("-").map(Number);
  const slots = [];
  for (let i = daySpan - 1; i >= 0; i -= 1) {
    const dt = new Date(Date.UTC(yy, mm - 1, dd - i));
    const key = dt.toISOString().slice(0, 10);
    const entry = (days || []).find(x => x.date === key) || null;
    slots.push({
      key,
      label: `${dt.getUTCMonth() + 1}/${dt.getUTCDate()}`,
      isToday: key === baseDateStr,
      d: entry
    });
  }
  const totalSum = slots.reduce((acc, s) => acc + (s.d ? s.d.rx + s.d.tx : 0), 0);
  const recordedCount = slots.filter(s => s.d !== null).length;

  const draw = useCallback(
    (activeIdx = hoverIdx) => {
      const prep = prepCanvas(cvRef.current);
      if (!prep) return;
      const [ctx, W, H] = prep;
      ctx.clearRect(0, 0, W, H);
      plotRef.current = [];

      const padL = 6;
      const padR = 64;
      const padT = 18;
      const padB = 24;
      const plotW = Math.max(10, W - padL - padR);
      const plotH = Math.max(10, H - padT - padB);
      const max = Math.max(1, ...slots.map(s => (s.d ? s.d.rx + s.d.tx : 0)));
      const hasAny = recordedCount > 0;

      ctx.font = CHART_FONT;
      ctx.textAlign = "left";
      [0, 0.5, 1].forEach(f => {
        const y = Math.round(padT + plotH * (1 - f)) + 0.5;
        ctx.strokeStyle = f === 0 ? "#e6e5e5" : "#f2f0f0";
        ctx.setLineDash(f === 0 ? [] : [3, 3]);
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(padL + plotW, y);
        ctx.stroke();
        ctx.setLineDash([]);
        if (hasAny) {
          ctx.fillStyle = "#737373";
          ctx.fillText(f === 0 ? "0" : fmtNet(max * f), padL + plotW + 8, y + 3.5);
        }
      });

      const step = plotW / daySpan;
      const bw = Math.round(daySpan <= 7 ? Math.min(36, step * 0.42) : Math.max(3, Math.min(18, step * 0.58)));
      const base = padT + plotH;
      const roundBarTop = (x, y, w, h, r) => {
        const rad = Math.min(r, w / 2, h);
        ctx.beginPath();
        ctx.moveTo(x, y + h);
        ctx.lineTo(x, y + rad);
        ctx.quadraticCurveTo(x, y, x + rad, y);
        ctx.lineTo(x + w - rad, y);
        ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
        ctx.lineTo(x + w, y + h);
        ctx.closePath();
        ctx.fill();
      };

      const mapped = [];
      slots.forEach((s, i) => {
        const x0 = padL + step * i;
        const cx = x0 + step / 2;
        const bx = Math.round(cx - bw / 2);
        const hovered = i === activeIdx;
        if (hovered) {
          ctx.fillStyle = "rgba(194,226,253,0.28)";
          ctx.fillRect(x0, padT, step, plotH);
        }

        if (s.d) {
          const total = (s.d.rx || 0) + (s.d.tx || 0);
          const rh = Math.max(s.d.rx > 0 ? 2 : 0, (plotH * (s.d.rx || 0)) / max);
          const th = Math.max(s.d.tx > 0 ? 2 : 0, (plotH * (s.d.tx || 0)) / max);
          const gap = rh > 0 && th > 0 ? 1.5 : 0;

          ctx.fillStyle = hovered ? "#0842a0" : "#0b57d0";
          if (rh > 0) {
            if (th > 0) ctx.fillRect(bx, base - rh, bw, rh);
            else roundBarTop(bx, base - rh, bw, rh, 5);
          }
          ctx.fillStyle = hovered ? "#727676" : "#8b9094";
          if (th > 0) roundBarTop(bx, base - rh - th - gap, bw, th, 5);

          if (daySpan <= 7) {
            ctx.fillStyle = hovered ? "#1f1f1f" : "#444746";
            ctx.textAlign = "center";
            ctx.fillText(fmtNet(total), cx, Math.max(12, base - rh - th - gap - 6));
          }
        } else {
          ctx.fillStyle = "#e3e1e1";
          ctx.fillRect(bx, base - 2, bw, 2);
          if (daySpan <= 7) {
            ctx.fillStyle = "#737373";
            ctx.textAlign = "center";
            ctx.fillText("—", cx, base - 7);
          }
        }

        const showLbl = daySpan <= 7 || i === 0 || i === daySpan - 1 || (i % 6 === 0 && daySpan - 1 - i >= 4);
        if (showLbl) {
          ctx.fillStyle = s.isToday ? "#0b57d0" : "#737373";
          ctx.textAlign = daySpan > 7 && i === 0 ? "left" : daySpan > 7 && i === daySpan - 1 ? "right" : "center";
          ctx.fillText(
            s.isToday ? `${s.label}·今` : s.label,
            daySpan > 7 && i === 0 ? x0 : daySpan > 7 && i === daySpan - 1 ? x0 + step : cx,
            H - 5
          );
        }
        mapped.push({ x0, x1: x0 + step, idx: i, s });
      });
      plotRef.current = mapped;
    },
    [daySpan, hoverIdx, recordedCount, slots]
  );

  useEffect(() => {
    draw(hoverIdx);
    const parent = cvRef.current?.parentElement;
    if (!parent || typeof ResizeObserver === "undefined") return;
    let timer = null;
    const ro = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => draw(hoverIdx), 60);
    });
    ro.observe(parent);
    return () => {
      clearTimeout(timer);
      ro.disconnect();
    };
  }, [draw, hoverIdx]);

  const handlePointer = e => {
    if (!plotRef.current.length) return;
    const r = cvRef.current.getBoundingClientRect();
    const x = e.clientX - r.left;
    const hit = plotRef.current.find(b => x >= b.x0 && x < b.x1);
    if (hit) {
      setHoverIdx(hit.idx);
      const d = hit.s.d;
      setTip({
        x: e.clientX,
        y: e.clientY,
        text: d
          ? `${hit.s.key}${hit.s.isToday ? " (今日累计)" : ""}\n↓ rx ${fmtNet(d.rx)}\n↑ tx ${fmtNet(d.tx)}\n合计 ${fmtNet(
              (d.rx || 0) + (d.tx || 0)
            )}`
          : `${hit.s.key}\n无记录`
      });
    } else {
      setHoverIdx(-1);
      setTip(null);
    }
  };

  return (
    <div className="chart-card">
      <div className="chart-head">
        <div className="chart-title">
          近 {daySpan} 天日流量 · vnstat ({serverTz || "server"}){vnstatSince ? ` · 自 ${vnstatSince}` : ""}
        </div>
        <span className="chart-meta-pill">
          {recordedCount ? `${daySpan} 天合计 ${fmtNet(totalSum)} (${recordedCount} 天有记录)` : "暂无历史记录"}
        </span>
      </div>
      <div className="cv-wrap lg">
        <canvas
          ref={cvRef}
          onPointerMove={handlePointer}
          onPointerDown={handlePointer}
          onPointerLeave={() => {
            setHoverIdx(-1);
            setTip(null);
          }}
          onPointerCancel={() => {
            setHoverIdx(-1);
            setTip(null);
          }}
        />
      </div>
      <FloatingTip tip={tip} />
    </div>
  );
}

export function SysHistoryChart({ history }) {
  const cvRef = useRef(null);
  const hist = history || [];

  const draw = useCallback(() => {
    const prep = prepCanvas(cvRef.current);
    if (!prep) return;
    const [ctx, W, H] = prep;
    ctx.clearRect(0, 0, W, H);

    const padL = 6;
    const padR = 46;
    const padT = 10;
    const padB = 20;
    const plotW = Math.max(10, W - padL - padR);
    const plotH = Math.max(10, H - padT - padB);

    ctx.font = CHART_FONT;
    ctx.textAlign = "left";
    [0, 50, 100].forEach(pct => {
      const y = Math.round(padT + plotH * (1 - pct / 100)) + 0.5;
      ctx.strokeStyle = pct === 0 ? "#e6e5e5" : "#f2f0f0";
      ctx.setLineDash(pct === 0 ? [] : [3, 3]);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + plotW, y);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "#737373";
      ctx.fillText(`${pct}%`, padL + plotW + 8, y + 3.5);
    });

    if (hist.length < 2) {
      ctx.fillStyle = "#737373";
      ctx.font = CHART_EMPTY_FONT;
      ctx.textAlign = "center";
      ctx.fillText("采样累积中（每 10 秒 1 点，绝不补造历史曲线）", padL + plotW / 2, padT + plotH / 2 + 4);
      return;
    }

    const drawLine = (key, color, fill) => {
      const pts = hist
        .filter(h => h[key] != null)
        .map((h, idx, arr) => ({
          x: padL + plotW * (arr.length === 1 ? 0.5 : idx / (arr.length - 1)),
          y: padT + plotH * (1 - Math.min(100, Math.max(0, h[key])) / 100)
        }));
      if (pts.length < 2) return;
      ctx.beginPath();
      pts.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      ctx.stroke();
      if (fill) {
        ctx.lineTo(pts[pts.length - 1].x, padT + plotH);
        ctx.lineTo(pts[0].x, padT + plotH);
        ctx.closePath();
        ctx.fillStyle = "rgba(157,210,255,0.22)";
        ctx.fill();
      }
    };

    drawLine("mem_pct", "#1e8e3e", false);
    drawLine("cpu_pct", "#0b57d0", true);

    ctx.fillStyle = "#737373";
    ctx.textAlign = "left";
    ctx.fillText(fmtCST(hist[0].ts), padL, H - 4);
    ctx.textAlign = "right";
    ctx.fillText(fmtCST(hist[hist.length - 1].ts), padL + plotW, H - 4);
  }, [hist]);

  useEffect(() => {
    draw();
    const parent = cvRef.current?.parentElement;
    if (!parent || typeof ResizeObserver === "undefined") return;
    let timer = null;
    const ro = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(draw, 60);
    });
    ro.observe(parent);
    return () => {
      clearTimeout(timer);
      ro.disconnect();
    };
  }, [draw]);

  return (
    <div className="chart-card" style={{ marginTop: 20 }}>
      <div className="chart-head">
        <div className="chart-title">
          实时负载走势
          <span className="chart-span">
            {hist.length
              ? `CPU % 与内存 % · 已采样 ${hist.length} 个点 (${fmtCST(hist[0].ts)} – ${fmtCST(hist[hist.length - 1].ts)} CST)`
              : "CPU % 与内存 % · 真实采样历史"}
          </span>
        </div>
        <div className="legend">
          <span>
            <i style={{ background: "#0b57d0" }} />
            CPU %
          </span>
          <span>
            <i style={{ background: "#1e8e3e" }} />
            内存 %
          </span>
        </div>
      </div>
      <div className="cv-wrap xs">
        <canvas ref={cvRef} />
      </div>
    </div>
  );
}
