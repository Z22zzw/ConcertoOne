import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { apiFetch } from "../utils/api";

/* 合奏发送音效：原仓库本地无音效文件/规格（仅陪伴层有「提示音试听」提及），
   按 Telegram 式发送声 WebAudio 合成：短促上滑 pop，音量克制。 */
let audioCtx = null;
function playSendSound() {
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    if (!audioCtx) audioCtx = new AC();
    if (audioCtx.state === "suspended") audioCtx.resume();
    const t = audioCtx.currentTime;
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(620, t);
    osc.frequency.exponentialRampToValueAtTime(980, t + 0.07);
    gain.gain.setValueAtTime(0.0001, t);
    gain.gain.exponentialRampToValueAtTime(0.07, t + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.11);
    osc.connect(gain).connect(audioCtx.destination);
    osc.start(t);
    osc.stop(t + 0.12);
  } catch {}
}

function prefersReducedMotion() {
  return (
    typeof window !== "undefined" &&
    Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)
  );
}

function normalizeTs(raw) {
  if (typeof raw !== "number" || !Number.isFinite(raw) || raw <= 0) return null;
  return raw < 1e12 ? raw * 1000 : raw;
}

function formatMsgTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return "";
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function isSameGroup(a, b) {
  if (!a || !b || a.role !== b.role) return false;
  if (a.ts && b.ts) return Math.abs(b.ts - a.ts) < 5 * 60_000;
  // 兼容无时间戳的历史记录，不把有时间的新消息并入无时间旧组
  return !a.ts && !b.ts;
}

/* 云LocalAgent小助手挂件：右下角头像 + 气泡问候，点开 Telegram 手感聊天框。
   后端 /api/bot/*（SSO 保护），记忆在服务器落盘。 */
export default function LocalAgentBot() {
  const [open, setOpen] = useState(false);
  const [closing, setClosing] = useState(false);
  const [heightAnim, setHeightAnim] = useState(false);
  const [greeting, setGreeting] = useState("");
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [pendingCount, setPendingCount] = useState(0);
  const [bubbleState, setBubbleState] = useState("visible"); // visible | hiding | hidden
  const [unread, setUnread] = useState(0);
  const [soundOn, setSoundOn] = useState(() => {
    try {
      const saved = localStorage.getItem("localagent-send-sound");
      if (saved !== null) return saved === "1";
    } catch {}
    return !prefersReducedMotion();
  });
  const [showJump, setShowJump] = useState(false);

  const mountedRef = useRef(true);
  const nextIdRef = useRef(1);
  const listRef = useRef(null);
  const innerRef = useRef(null);
  const inputRef = useRef(null);
  const fabRef = useRef(null);
  const nearBottomRef = useRef(true);
  const forceScrollRef = useRef(false);
  const prevMsgLenRef = useRef(0);
  const openRef = useRef(false);
  const closingRef = useRef(false);
  const autoScrollUntilRef = useRef(0);
  const queueRef = useRef(Promise.resolve());
  const closeTimerRef = useRef(null);
  const bubbleTimerRef = useRef(null);

  const nextId = useCallback(() => {
    const id = nextIdRef.current;
    nextIdRef.current += 1;
    return id;
  }, []);

  const hideBubble = useCallback(() => {
    setBubbleState(prev => {
      if (prev === "hidden" || prev === "hiding") return prev;
      return prefersReducedMotion() ? "hidden" : "hiding";
    });
  }, []);

  const finishClose = useCallback(() => {
    if (closeTimerRef.current) {
      clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    closingRef.current = false;
    setOpen(false);
    setClosing(false);
    setHeightAnim(false);
    // 收起后清掉 fresh 标记，防止下次打开重播入场动画
    setMessages(prev => (prev.some(m => m.fresh) ? prev.map(m => (m.fresh ? { ...m, fresh: false } : m)) : prev));
  }, []);

  const openPanel = useCallback(() => {
    if (closeTimerRef.current) {
      clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    closingRef.current = false;
    setClosing(false);
    setOpen(true);
    nearBottomRef.current = true;
    setUnread(0);
    setShowJump(false);
    hideBubble();
    requestAnimationFrame(() => {
      inputRef.current?.focus({ preventScroll: true });
    });
  }, [hideBubble]);

  const closePanel = useCallback(() => {
    if (!openRef.current || closingRef.current) return;
    if (prefersReducedMotion()) {
      finishClose();
      return;
    }
    closingRef.current = true;
    setClosing(true);
    closeTimerRef.current = setTimeout(() => {
      if (closingRef.current) finishClose();
    }, 280);
  }, [finishClose]);

  useEffect(() => {
    openRef.current = open;
  }, [open]);

  useEffect(() => {
    mountedRef.current = true;
    apiFetch("/api/bot/greeting")
      .then(d => {
        if (!mountedRef.current) return;
        setGreeting(d.greeting || "");
        if (Array.isArray(d.history) && d.history.length) {
          const hist = d.history.map(h => ({
            id: nextId(),
            role: h.role === "user" ? "user" : "bot",
            text: h.text,
            sticker: h.sticker || null,
            ts: normalizeTs(h.ts),
            fresh: false,
          }));
          if (!openRef.current) {
            prevMsgLenRef.current = hist.length;
          }
          setMessages(hist);
        }
      })
      .catch(() => {});
    const t = setTimeout(() => hideBubble(), 12000);
    return () => {
      mountedRef.current = false;
      clearTimeout(t);
      if (closeTimerRef.current) clearTimeout(closeTimerRef.current);
      if (bubbleTimerRef.current) clearTimeout(bubbleTimerRef.current);
    };
  }, [hideBubble, nextId]);

  useEffect(() => {
    if (bubbleState !== "hiding") return;
    bubbleTimerRef.current = setTimeout(() => setBubbleState("hidden"), 260);
    return () => {
      if (bubbleTimerRef.current) {
        clearTimeout(bubbleTimerRef.current);
        bubbleTimerRef.current = null;
      }
    };
  }, [bubbleState]);

  const syncListHeight = useCallback(() => {
    const listEl = listRef.current;
    const innerEl = innerRef.current;
    if (!listEl || !innerEl) return;
    const maxH = parseFloat(getComputedStyle(listEl).maxHeight) || 340;
    const target = Math.min(innerEl.scrollHeight, maxH);
    listEl.style.height = `${target}px`;
    if (nearBottomRef.current) {
      listEl.scrollTop = listEl.scrollHeight;
    }
  }, []);

  // 打开面板首帧先对齐高度并置底，再开启 height 过渡，避免二次跳变
  useLayoutEffect(() => {
    if (!open) {
      setHeightAnim(false);
      return;
    }
    syncListHeight();
    if (listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
    prevMsgLenRef.current = messages.length;
    const raf = requestAnimationFrame(() => {
      if (mountedRef.current) setHeightAnim(true);
    });
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // 内容变化或窗口尺寸改变时平滑调整列表高度
  useLayoutEffect(() => {
    if (!open) return;
    syncListHeight();
  }, [open, messages, pendingCount, greeting, syncListHeight]);

  useEffect(() => {
    if (!open || !innerRef.current) return;
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(syncListHeight) : null;
    if (ro) ro.observe(innerRef.current);
    window.addEventListener("resize", syncListHeight);
    return () => {
      ro?.disconnect();
      window.removeEventListener("resize", syncListHeight);
    };
  }, [open, syncListHeight]);

  const scrollToBottom = useCallback((smooth = true) => {
    const el = listRef.current;
    if (!el) return;
    const useSmooth = smooth && !prefersReducedMotion();
    nearBottomRef.current = true;
    autoScrollUntilRef.current = useSmooth ? Date.now() + 480 : 0;
    setUnread(0);
    setShowJump(false);
    el.scrollTo({ top: el.scrollHeight, behavior: useSmooth ? "smooth" : "auto" });
  }, []);

  // 新消息/思考中到来：在底部时平滑滚到底；上翻看历史时保持锚点并累计未读
  useEffect(() => {
    if (!open) {
      prevMsgLenRef.current = messages.length;
      return;
    }
    const listEl = listRef.current;
    const addedCount = messages.length - prevMsgLenRef.current;
    if (addedCount > 0) {
      const added = messages.slice(prevMsgLenRef.current);
      if (forceScrollRef.current || nearBottomRef.current) {
        forceScrollRef.current = false;
        const innerH = innerRef.current?.scrollHeight || 0;
        const maxH = listEl ? parseFloat(getComputedStyle(listEl).maxHeight) || 340 : 340;
        // 列表还在随消息长高时直接置底，避免平滑滚动与 height 过渡互相拉扯
        scrollToBottom(innerH > maxH);
      } else {
        const incoming = added.filter(m => m.role === "bot").length || added.length;
        setUnread(u => u + incoming);
      }
    } else if (pendingCount > 0 && nearBottomRef.current && listEl) {
      const innerH = innerRef.current?.scrollHeight || 0;
      const maxH = parseFloat(getComputedStyle(listEl).maxHeight) || 340;
      scrollToBottom(innerH > maxH);
    }
    prevMsgLenRef.current = messages.length;
  }, [open, messages, pendingCount, scrollToBottom]);

  function handleScroll(e) {
    const el = e.currentTarget;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    const atBottom = dist < 56;
    if (atBottom) {
      autoScrollUntilRef.current = 0;
      nearBottomRef.current = true;
      setUnread(0);
      setShowJump(false);
      return;
    }
    if (Date.now() < autoScrollUntilRef.current) {
      return;
    }
    nearBottomRef.current = false;
    if (dist > 96) {
      setShowJump(true);
    }
  }

  function cancelAutoScroll() {
    autoScrollUntilRef.current = 0;
  }

  function clearFresh(id) {
    setMessages(prev => prev.map(m => (m.id === id && m.fresh ? { ...m, fresh: false } : m)));
  }

  function send() {
    const text = input.trim();
    if (!text) return;

    const userMsg = {
      id: nextId(),
      role: "user",
      text,
      ts: Date.now(),
      fresh: true,
    };

    setInput("");
    if (soundOn) playSendSound();
    forceScrollRef.current = true;
    nearBottomRef.current = true;
    setUnread(0);
    setShowJump(false);
    setMessages(prev => [...prev, userMsg]);
    setPendingCount(c => c + 1);

    requestAnimationFrame(() => {
      inputRef.current?.focus({ preventScroll: true });
    });

    const job = async () => {
      try {
        const d = await apiFetch("/api/bot/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: text }),
        });
        if (!mountedRef.current) return;
        const parts = (d.messages && d.messages.length ? d.messages : [d.reply || "……"]);
        setMessages(prev => [
          ...prev,
          ...parts.map((t, i) => ({
            id: nextId(),
            role: "bot",
            text: t,
            sticker: i === parts.length - 1 ? (d.sticker || null) : null,
            ts: Date.now(),
            fresh: true,
          })),
        ]);
      } catch (e) {
        if (!mountedRef.current) return;
        setMessages(prev => [
          ...prev,
          {
            id: nextId(),
            role: "bot",
            text: `（${e.message || "没接上，再试一次"}）`,
            ts: Date.now(),
            fresh: true,
            isError: true,
          },
        ]);
      } finally {
        if (mountedRef.current) {
          setPendingCount(c => Math.max(0, c - 1));
        }
      }
    };

    // 串行排入后台请求队列：连续发送不等动画也不阻塞输入，且避免后端并发写记忆竞态
    queueRef.current = queueRef.current.then(job, job);
  }

  const isExpanded = open && !closing;
  const lastMsg = messages[messages.length - 1];
  const typingCont = lastMsg && lastMsg.role === "bot";

  return (
    <div className="localagent-bot">
      {open ? (
        <div
          className={`localagent-bot-panel ${closing ? "is-closing" : "is-open"}`}
          role="dialog"
          aria-label="云LocalAgent小助手"
          onAnimationEnd={e => {
            if (e.target === e.currentTarget && e.animationName === "localagent-panel-out" && closingRef.current) {
              finishClose();
            }
          }}
          onKeyDown={e => {
            if (e.key === "Escape") {
              e.stopPropagation();
              closePanel();
              fabRef.current?.focus({ preventScroll: true });
            }
          }}
        >
          <div className="localagent-bot-head">
            <img className="localagent-bot-av" src="" alt="云LocalAgent" />
            <div className="localagent-bot-head-meta">
              <span className="localagent-bot-name">云LocalAgent</span>
              <span className="localagent-bot-sub">服务器小助手 · 有记忆</span>
            </div>
            <button
              type="button"
              className="icon-btn"
              aria-label={soundOn ? "关闭发送音效" : "开启发送音效"}
              title={soundOn ? "发送音效：开" : "发送音效：关"}
              onClick={() => {
                const next = !soundOn;
                setSoundOn(next);
                try { localStorage.setItem("localagent-send-sound", next ? "1" : "0"); } catch {}
                if (next) playSendSound();
              }}
            >
              {soundOn ? "🔊" : "🔇"}
            </button>
            <button type="button" className="icon-btn" aria-label="收起" onClick={closePanel}>
              ✕
            </button>
          </div>

          <div className="localagent-bot-body">
            <div
              className={`localagent-bot-list ${heightAnim ? "has-height-anim" : ""}`}
              ref={listRef}
              onScroll={handleScroll}
              onWheel={cancelAutoScroll}
              onTouchStart={cancelAutoScroll}
            >
              <div className="localagent-bot-list-inner" ref={innerRef}>
                {greeting ? <div className="localagent-bot-msg bot">{greeting}</div> : null}
                {!greeting && messages.length === 0 && pendingCount === 0 ? (
                  <p className="localagent-bot-empty">说一句话，和云LocalAgent聊聊</p>
                ) : null}
                {messages.map((m, i) => {
                  const cont = isSameGroup(messages[i - 1], m);
                  const grouped = isSameGroup(m, messages[i + 1]);
                  const timeStr = formatMsgTime(m.ts);
                  return (
                    <div
                      key={m.id}
                      className={[
                        "localagent-bot-msg",
                        m.role === "user" ? "user" : "bot",
                        cont ? "is-cont" : "",
                        grouped ? "is-grouped" : "",
                        m.fresh ? "is-new" : "",
                        m.isError ? "is-error" : "",
                      ]
                        .filter(Boolean)
                        .join(" ")}
                      onAnimationEnd={e => {
                        if (e.target === e.currentTarget && m.fresh) {
                          clearFresh(m.id);
                        }
                      }}
                    >
                      {m.sticker ? <img className="localagent-bot-sticker" src={m.sticker} alt="云LocalAgent表情包" /> : null}
                      {m.text}
                      {timeStr ? (
                        <span className="localagent-bot-time" aria-label={`发送于 ${timeStr}`}>
                          {timeStr}
                        </span>
                      ) : null}
                    </div>
                  );
                })}
                {pendingCount > 0 ? (
                  <div
                    className={`localagent-bot-msg bot is-typing is-new ${typingCont ? "is-cont" : ""}`}
                    role="status"
                    aria-live="polite"
                  >
                    <span className="localagent-bot-typing-dots" aria-hidden="true">
                      <span className="localagent-bot-typing-dot" />
                      <span className="localagent-bot-typing-dot" />
                      <span className="localagent-bot-typing-dot" />
                    </span>
                    <span className="localagent-bot-sr">云LocalAgent正在想…</span>
                  </div>
                ) : null}
              </div>
            </div>

            {unread > 0 || showJump ? (
              <button
                type="button"
                className="localagent-bot-jump"
                onClick={() => scrollToBottom(true)}
              >
                {unread > 0 ? `${unread} 条新消息 ↓` : "回到底部 ↓"}
              </button>
            ) : null}
          </div>

          <div className="localagent-bot-input-row">
            <div className="localagent-bot-composer">
              <input
                ref={inputRef}
                className="localagent-bot-input"
                value={input}
                placeholder="和云LocalAgent说句话…（说“记住…”她会记）"
                maxLength={1000}
                onChange={e => setInput(e.target.value)}
                onKeyDown={e => {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    send();
                  }
                }}
              />
              <button
                type="button"
                className="pill-primary localagent-bot-send"
                disabled={!input.trim()}
                onClick={send}
              >
                发送
              </button>
            </div>
          </div>
        </div>
      ) : null}

      <div className="localagent-bot-dock">
        {greeting && !open && bubbleState !== "hidden" ? (
          <button
            type="button"
            className={`localagent-bot-bubble ${bubbleState === "hiding" ? "is-hiding" : ""}`}
            onClick={openPanel}
            onAnimationEnd={e => {
              if (e.target === e.currentTarget && e.animationName === "localagent-bubble-out") {
                setBubbleState("hidden");
              }
            }}
          >
            {greeting}
          </button>
        ) : null}
        <button
          ref={fabRef}
          type="button"
          className={`localagent-bot-fab ${isExpanded ? "is-open" : ""}`}
          title={isExpanded ? "收起云LocalAgent小助手" : "云LocalAgent小助手"}
          aria-label={isExpanded ? "收起云LocalAgent小助手" : "打开云LocalAgent小助手"}
          aria-expanded={isExpanded}
          onClick={() => {
            if (isExpanded) {
              closePanel();
            } else {
              openPanel();
            }
          }}
        >
          <img className="localagent-bot-fab-img" src="" alt="云LocalAgent" />
          <svg
            className="localagent-bot-fab-close"
            viewBox="0 0 24 24"
            width="22"
            height="22"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M6 9l6 6 6-6" />
          </svg>
          <span className="localagent-bot-dot" />
        </button>
      </div>
    </div>
  );
}
