import { Dispatch, Team } from "../components/Workboard";
import { memo, useEffect, useMemo, useState } from "react";
import AgentAvatar from "../components/AgentAvatar";
import { apiPost } from "../utils/api";
import {
  agentKey,
  agentStatusMeta,
  fmtCST,
  fmtCSTDateTime,
  fmtRel,
  isAlertAgent,
  splitAgents
} from "../utils/format";

const CANONICAL_EXECUTORS = ["Muse", "LocalAgent", "Codex Sol", "Reviewer", "Critic", "Worker"];
const REJECT_PRESET_TAGS = ["未对齐原意", "产物缺漏", "效果不符"];

// 别名归一化：本机LocalAgent/云LocalAgent/localagent 等变体统一归到LocalAgent组，不单独成组/未分组。
const EXECUTOR_ALIASES = [
  [/LocalAgent|localagent|dsh/i, "LocalAgent"],
  [/codex|sol/i, "Codex Sol"],
  [/Worker|worker/i, "Worker"],
  [/reviewer/i, "Reviewer"],
  [/critic/i, "Critic"],
  [/muse/i, "Muse"]
];
function normalizeExecutor(raw) {
  const name = String(raw || "").trim();
  if (!name) return "未分配";
  if (CANONICAL_EXECUTORS.includes(name)) return name;
  for (const [re, canon] of EXECUTOR_ALIASES) if (re.test(name)) return canon;
  return name;
}

const RUNTIME_LABELS = {
  working: "运行中",
  blocked: "已阻塞",
  done: "已完成",
  idle: "空闲"
};

// Owner 验收优先：待验收最前，其次待审批/卡点、运行中，已验最后。
const STATUS_META = {
  "已完成待验收": { cls: "review",     dot: "review",     order: 0, filterGroup: "review" },
  "未知": { cls: "pending", dot: "pending", order: 3.5, filterGroup: "unknown" },
  "已完成":       { cls: "review",     dot: "review",     order: 0, filterGroup: "review" },
  "卡点":         { cls: "blocked",    dot: "blocked",    order: 1.5, filterGroup: "blocked" },
  "运行中":       { cls: "running",    dot: "running",    order: 2.5, filterGroup: "running" },
  "已接单":       { cls: "accepted",   dot: "accepted",   order: 3, filterGroup: "other" },
  "已派单":       { cls: "dispatched", dot: "dispatched", order: 4, filterGroup: "other" },
  "待派":         { cls: "pending",    dot: "pending",    order: 5, filterGroup: "other" },
  "已完成已验":   { cls: "done",       dot: "done",       order: 6, filterGroup: "done" }
};

function isHiddenTask(task) {
  const v = task?.hidden ?? task?.surprise ?? task?.secret;
  return v === true || v === 1 || ["true", "1", "yes", "hidden", "surprise"].includes(String(v || "").trim().toLowerCase());
}

function isPendingMuseReview(task) {
  return (
    task?.status === "已完成待验收" &&
    task?.submission?.state === "submitted" &&
    task?.muse_review?.state === "pending"
  );
}

function isWaitingApproval(task) {
  return Boolean(
    task?.status === "卡点" &&
      task?.blocker?.type === "waiting_approval" &&
      task?.blocker?.approval &&
      !task.blocker.approval.resolved
  );
}

function taskStatusInfo(status) {
  const s = String(status || "待派").trim();
  return STATUS_META[s] || { cls: "pending", dot: "pending", order: 5, filterGroup: "other" };
}

function taskSortOrder(task) {
  if (isWaitingApproval(task)) return 1;
  return taskStatusInfo(task?.status).order;
}

function fmtTaskTime(val) {
  if (val == null || val === "") return "";
  if (typeof val === "number" && Number.isFinite(val)) {
    return `${fmtCSTDateTime(val)} CST`;
  }
  const s = String(val).trim();
  if (/^\d{10,13}$/.test(s)) {
    const n = Number(s);
    const sec = s.length >= 13 ? Math.floor(n / 1000) : n;
    return `${fmtCSTDateTime(sec)} CST`;
  }
  return s;
}

function TaskStatusMark({ cls }) {
  if (cls === "done") {
    return (
      <span className="todo-mark done" aria-hidden="true">
        <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="3.5 8.5 6.5 11.5 12.5 4.5" />
        </svg>
      </span>
    );
  }
  if (cls === "review") {
    return (
      <span className="todo-mark review" aria-hidden="true">
        <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="8" cy="8" r="5.5" />
          <polyline points="8 5 8 8.5 10.5 10" />
        </svg>
      </span>
    );
  }
  if (cls === "blocked") {
    return (
      <span className="todo-mark blocked" aria-hidden="true">
        !
      </span>
    );
  }
  if (cls === "running") {
    return <span className="todo-mark running" aria-hidden="true" />;
  }
  return <span className="todo-mark pending" aria-hidden="true" />;
}

const isSafeHref = url => /^(https?:\/\/|\/|#)/.test(String(url || "").trim());

const AgentsView = memo(function AgentsView({
  data,
  taskFocus, openChannel,
  tasksData,
  tasksError,
  tasksLoading,
  lastTasksOkAt,
  agentsList,
  onSelectView,
  onRefreshTasks,
  onTaskMutated,
  showToast,
  focusAgentKey,
  onClearFocus
}) {
  const [statusFilter, setStatusFilter] = useState(taskFocus?.filter || "all");
  useEffect(() => {
    if (taskFocus?.id) document.getElementById("todo-" + taskFocus.id)?.scrollIntoView({ block: "center" });
  }, [taskFocus]);
  const [executorFilter, setExecutorFilter] = useState("all");
  const [probeFilter, setProbeFilter] = useState("all");

  const [busyTaskId, setBusyTaskId] = useState(null);
  const [rejectOpenId, setRejectOpenId] = useState(null);
  const [rejectTags, setRejectTags] = useState([]);
  const [rejectNote, setRejectNote] = useState("");
  const [reopenOpenId, setReopenOpenId] = useState(null);
  const [reopenNote, setReopenNote] = useState("");
  const [dangerConfirm, setDangerConfirm] = useState(null);

  useEffect(() => {
    if (!focusAgentKey) return;
    if (probeFilter !== "all") setProbeFilter("all");
    const timer = requestAnimationFrame(() => {
      const el = document.getElementById(`agent-card-${focusAgentKey}`);
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    });
    const clearTimer = setTimeout(() => onClearFocus?.(), 1500);
    return () => {
      cancelAnimationFrame(timer);
      clearTimeout(clearTimer);
    };
  }, [focusAgentKey, probeFilter, onClearFocus]);

  /* ---------------- Tasks Mutation Handlers ---------------- */
  const handleTaskAction = async (taskId, fn, successMsg) => {
    if (busyTaskId) return;
    setBusyTaskId(taskId);
    try {
      await fn();
      showToast?.(successMsg);
      setRejectOpenId(null);
      setRejectTags([]);
      setRejectNote("");
      setReopenOpenId(null);
      setReopenNote("");
      setDangerConfirm(null);
      await onTaskMutated?.();
    } catch (err) {
      if (err?.status === 409 && err?.code === "REVISION_CONFLICT") {
        showToast?.("清单已被更新，已刷新最新状态", true);
        await onTaskMutated?.();
      } else {
        showToast?.(err?.message || "操作失败", true);
      }
    } finally {
      setBusyTaskId(null);
    }
  };

  const toggleRejectTag = tag => {
    setRejectTags(prev => (prev.includes(tag) ? prev.filter(x => x !== tag) : [...prev, tag]));
  };

  const submitVerify = task =>
    handleTaskAction(
      task.id,
      () =>
        apiPost(`/api/tasks/${encodeURIComponent(task.id)}/verify`, {
          action: "verify",
          expected_revision: task.revision
        }),
      `已验收：${task.title}`
    );

  const submitReject = task => {
    if (!rejectTags.length && !rejectNote.trim()) {
      showToast?.("请至少选择一个原因标签或填写一句说明", true);
      return;
    }
    handleTaskAction(
      task.id,
      () =>
        apiPost(`/api/tasks/${encodeURIComponent(task.id)}/verify`, {
          action: "reject",
          reason_tags: rejectTags,
          note: rejectNote.trim(),
          expected_revision: task.revision
        }),
      `已打回：${task.title}`
    );
  };

  const submitReopen = task =>
    handleTaskAction(
      task.id,
      () =>
        apiPost(`/api/tasks/${encodeURIComponent(task.id)}/verify`, {
          action: "reopen",
          note: reopenNote.trim(),
          expected_revision: task.revision
        }),
      `已重开：${task.title}`
    );

  const submitPause = (task, action) =>
    handleTaskAction(
      task.id,
      () =>
        apiPost(`/api/tasks/${encodeURIComponent(task.id)}/pause`, {
          action,
          expected_revision: task.revision
        }),
      action === "pause" ? `已发出暂停指令：${task.title}` : `已请求恢复：${task.title}`
    );

  const submitApprove = (task, promptId, opt) =>
    handleTaskAction(
      task.id,
      () =>
        apiPost(`/api/tasks/${encodeURIComponent(task.id)}/approve`, {
          prompt_id: promptId,
          option_id: opt.id,
          expected_revision: task.revision
        }),
      `已提交审批：${opt.label}`
    );

  /* ---------------- Tasks Todo Processing ---------------- */
  const rawTasks = useMemo(
    () => (Array.isArray(tasksData?.tasks) ? tasksData.tasks.filter(t => !isHiddenTask(t)) : []),
    [tasksData]
  );

  const sortedTasks = useMemo(() => {
    return [...rawTasks].sort((a, b) => taskSortOrder(a) - taskSortOrder(b));
  }, [rawTasks]);

  const statusCounts = useMemo(() => {
    let running = 0;
    let review = 0;
    let done = 0;
    let blocked = 0;
    for (const t of sortedTasks) {
      const grp = taskStatusInfo(t.status).filterGroup;
      if (grp === "running") running += 1;
      else if (grp === "review") review += 1;
      else if (grp === "done") done += 1;
      else if (grp === "blocked") blocked += 1;
    }
    return { total: sortedTasks.length, running, review, done, blocked, unknown: sortedTasks.filter(t => t.status === "未知").length };
  }, [sortedTasks]);

  // 成员 pill 背景 = 该成员最高优先级任务状态色
  const registered = useMemo(() => new Set(agentsList.map(a => a.name)), [agentsList]);
  const executorName = name => registered.has(name) ? name : normalizeExecutor(name);
  const executorItems = useMemo(() => {
    const byName = new Map();
    for (const t of sortedTasks) {
      const name = executorName(t.assignee);
      if (!byName.has(name)) byName.set(name, { name, count: 0, topOrder: 99, topCls: "none" });
      const item = byName.get(name);
      item.count += 1;
      const ord = taskSortOrder(t);
      const info = taskStatusInfo(t.status);
      if (ord < item.topOrder) {
        item.topOrder = ord;
        item.topCls = info.cls;
      }
    }
    return [...byName.values()];
  }, [sortedTasks, registered]);

  const allTopCls = useMemo(() => {
    let best = 99;
    let cls = "none";
    for (const t of sortedTasks) {
      const ord = taskSortOrder(t);
      const info = taskStatusInfo(t.status);
      if (ord < best) {
        best = ord;
        cls = info.cls;
      }
    }
    return cls;
  }, [sortedTasks]);

  const visibleTasks = useMemo(() => {
    return sortedTasks.filter(t => {
      if (statusFilter !== "all") {
        const grp = taskStatusInfo(t.status).filterGroup;
        if (grp !== statusFilter) return false;
      }
      if (executorFilter !== "all" && executorName(t.assignee) !== executorFilter) {
        return false;
      }
      return true;
    });
  }, [sortedTasks, statusFilter, executorFilter, registered]);

  const tasksUpdatedLabel = useMemo(() => {
    if (tasksData?.updated_at != null && tasksData.updated_at !== "") {
      return fmtTaskTime(tasksData.updated_at);
    }
    if (tasksData?.file_mtime) {
      return `${fmtCSTDateTime(tasksData.file_mtime)} CST`;
    }
    return "";
  }, [tasksData]);

  /* ---------------- Real Probe Agents Processing ---------------- */
  const ag = data?.agents || {};
  const ly = data?.localagent || null;
  const { probeable, unprobeable } = splitAgents(ag.list || []);
  const agStale = ag.updated_at ? Date.now() / 1000 - ag.updated_at > 300 : false;

  const metaParts = [];
  if (ag.company) metaParts.push(ag.company);
  metaParts.push(ag.updated_at ? `探针 ${fmtRel(ag.updated_at)}` : "探针时间未知");

  /* LocalAgent card fields */
  const online = Boolean(ly && ly.online);
  const probeAt = ly?.probe_at;
  const lastOnlineAt = ly?.last_online_at;
  const lastOnText = lastOnlineAt ? `${fmtCSTDateTime(lastOnlineAt)} CST` : "本次运行周期尚未连上";
  const lyUnknown = !ly?.available || ly.stale;
  const statusText = lyUnknown ? "心跳未知" : online ? "本机桥在线" : "本机桥离线";

  let filteredProbes = probeable;
  if (probeFilter === "blockers") filteredProbes = probeable.filter(isAlertAgent);
  else if (probeFilter === "active") filteredProbes = probeable.filter(a => agentStatusMeta(a.status).group === "active");

  return (
    <section className="view-pane" aria-label="任务推进">
      <div className="view-head">
        <div>
          <h1 className="view-title">任务推进</h1>
          <p className="view-sub">交付排在最前，只有 Owner 能确认验收。</p>
        </div>
        <div className="view-controls">
          <Dispatch agents={agentsList} onChange={onTaskMutated} showToast={showToast} />
          <button
            type="button"
            className={`pill-chip sm${tasksLoading ? " is-loading" : ""}`}
            onClick={() => onRefreshTasks?.()}
            title="立即刷新 /api/tasks"
          >
            <span className="spin-icon">↻</span>
            <span>{tasksLoading ? "刷新中" : "刷新任务"}</span>
          </button>
        </div>
      </div>

      {/* Primary Protagonist: Ensemble Todo List */}
      <div className="tasks-tray" aria-label="具体任务 Todo 列表">
        <div className="tasks-tray-head">
          <div>
            <h2 className="tasks-tray-title">合奏任务清单</h2>
            <p className="tasks-tray-sub">
              {tasksData?.available ? `${statusCounts.total} 项任务` : "任务源未知"}
              {tasksUpdatedLabel ? ` · 清单更新 ${tasksUpdatedLabel}` : ""}
            </p>
          </div>
          {tasksData?.available && !tasksData.warning && <div className="seg-pill" role="group" aria-label="按任务状态筛选">
            {[
              { id: "all", label: `全部 (${statusCounts.total})` },
              { id: "review", label: `待验收 (${statusCounts.review})` },
              { id: "unknown", label: `未知 (${statusCounts.unknown})` },
              { id: "blocked", label: `卡点 (${statusCounts.blocked})` },
              { id: "running", label: `运行中 (${statusCounts.running})` },
              { id: "done", label: `已验 (${statusCounts.done})` }
            ].map(item => (
              <button
                key={item.id}
                type="button"
                className={statusFilter === item.id ? "active" : ""}
                onClick={() => setStatusFilter(item.id)}
              >
                {item.label}
              </button>
            ))}
          </div>}
        </div>

        {/* Executor Filter Pills */}
        {sortedTasks.length > 0 && <div className="executor-filter-row" role="group" aria-label="按执行者筛选">
          <button
            type="button"
            className={`executor-pill st-${allTopCls}${executorFilter === "all" ? " active" : ""}`}
            onClick={() => setExecutorFilter("all")}
          >
            <span>全部成员</span>
            <span className="executor-cnt mono-num">{statusCounts.total}</span>
          </button>
          {executorItems.map(ex => {
            const active = executorFilter === ex.name;
            return (
              <button
                key={ex.name}
                type="button"
                className={`executor-pill st-${ex.topCls}${active ? " active" : ""}${ex.count === 0 ? " is-zero" : ""}`}
                onClick={() => setExecutorFilter(active ? "all" : ex.name)}
              >
                <AgentAvatar
                  agent={{ name: ex.name }}
                  imgClass="executor-av"
                  fallbackClass="executor-av-fb"
                />
                <span>{ex.name}</span>
                <span className="executor-cnt mono-num">{ex.count}</span>
              </button>
            );
          })}
        </div>}

        {/* Panel Resilience: keep stale snapshot mounted with calm warning banner */}
        {tasksError && tasksData ? (
          <div className="tasks-stale-bar" role="status">
            <span>
              清单接口暂离线（{tasksError}）· 保留 {lastTasksOkAt ? fmtRel(lastTasksOkAt / 1000) : "上次"} 快照，重连后自动刷新
            </span>
            <button type="button" className="pill-chip sm" onClick={() => onRefreshTasks?.()}>
              重试
            </button>
          </div>
        ) : tasksError ? (
          <div className="agent-blocker-box err" style={{ marginTop: 14 }}>
            /api/tasks 读取失败：{tasksError}
          </div>
        ) : null}

        {tasksData?.warning ? (
          <div className="agent-blocker-box" style={{ marginTop: 14 }}>
            格式提示：{tasksData.warning}
          </div>
        ) : null}

        <div className="todo-list">
          {!tasksData && !tasksError ? (
            <div className="empty-state">正在读取 /api/tasks 任务清单…</div>
          ) : !sortedTasks.length ? (
            <div className="empty-state">
              {tasksData?.available
                ? "tasks.json 当前为空，暂无任务条目。请使用 taskctl dispatch 派发任务。"
                : "服务器尚未放置 /var/lib/concerto-console/tasks.json（已返回空列表，不报错）。"}
            </div>
          ) : !visibleTasks.length ? (
            <div className="empty-state">
              当前筛选条件下暂无匹配任务 ·{" "}
              <button
                type="button"
                className="pill-link"
                style={{ marginLeft: 0, height: "auto", padding: "2px 8px" }}
                onClick={() => {
                  setStatusFilter("all");
                  setExecutorFilter("all");
                }}
              >
                重置筛选
              </button>
            </div>
          ) : (
            visibleTasks.map(task => {
              const st = taskStatusInfo(task.status);
              const timeStr = fmtTaskTime(task.updated_at);
              const tools = Array.isArray(task.tools) ? task.tools : [];
              const pendingMuse = isPendingMuseReview(task);
              const waitingAppr = isWaitingApproval(task);
              const isBusy = busyTaskId === task.id;
              const rowCls = ["todo-item", `is-${st.cls}`].join(" ");
              const hasEvidence = isSafeHref(task.evidence_url);

              const rawArtifacts = Array.isArray(task.submission?.artifacts) && task.submission.artifacts.length
                ? task.submission.artifacts
                : Array.isArray(task.artifacts)
                  ? task.artifacts
                  : [];
              const artifacts = rawArtifacts.filter(a => a && a !== task.evidence_url);

              const mr = task.muse_review || {};
              const hasReviewDetail =
                task.status === "已完成待验收" &&
                ((Array.isArray(mr.checked) && mr.checked.length > 0) ||
                  (Array.isArray(mr.unchecked) && mr.unchecked.length > 0) ||
                  Boolean(mr.note));

              const rejections = Array.isArray(task.rejections) ? task.rejections : [];
              const latestRejection = rejections.length > 0 ? rejections[rejections.length - 1] : null;
              const showRejection = Boolean(latestRejection && task.status !== "已完成已验");

              const pauseState = task.pause_state || "none";
              const runtimeState = task.runtime_state || "unknown";
              const runtimeLabel = RUNTIME_LABELS[runtimeState] || "";
              const approval = waitingAppr ? task.blocker.approval : null;

              const canPause =
                (task.status === "运行中" || task.status === "已接单" || task.status === "已派单") &&
                pauseState === "none";
              const isPauseRequested = pauseState === "pause_requested";
              const isPaused = task.status === "卡点" && pauseState === "paused";
              const isRejectOpen = rejectOpenId === task.id;
              const isReopenOpen = reopenOpenId === task.id;

              return (
                <article className={rowCls} id={"todo-" + task.id} key={task.id}>
                  <div className="todo-top">
                    <div className="todo-title-wrap">
                      <TaskStatusMark cls={st.cls} />
                      <h3 className="todo-title">{task.title}</h3>
                    </div>
                    <div className="todo-badges-r">
                      {pendingMuse ? (
                        <span className="task-sub-badge muse">尚未复核</span>
                      ) : null}
                      {isPauseRequested ? (
                        <span className="task-sub-badge pause">暂停中 · 待执行器确认</span>
                      ) : null}
                      {isPaused ? (
                        <span className="task-sub-badge pause">已暂停</span>
                      ) : null}
                      {task.status === "运行中" && runtimeLabel ? (
                        <span className="task-sub-badge runtime">回报 · {fmtRel(task.runtime_updated_at)}</span>
                      ) : null}
                      <span className={`task-badge ${st.cls}`}>
                        <span className={`task-dot ${st.dot}`} />
                        {task.status}
                      </span>
                    </div>
                  </div>

                  {task.summary ? <p className="todo-summary">{task.summary}</p> : null}

                  {task.status_reason && <p className="cc-reason">{task.status_reason}</p>}
                  {task.blocker?.message && !task.summary?.includes(task.blocker.message) && <p className="cc-reason">卡点 · {task.blocker.message}</p>}
                  {task.submission?.state === "submitted" && task.submission?.no_artifact_reason && <p className="cc-reason">交付说明 · {task.submission.no_artifact_reason}</p>}
                  {task.acceptance_criteria?.length > 0 && <details className="cc-criteria" open={task.status === "已完成待验收"}>
                    <summary>验收标准</summary><ul>{task.acceptance_criteria.map((c,i) => <li key={i}>{c}</li>)}</ul>
                  </details>}
                  <button type="button" className="pill-link cc-discuss" onClick={() => openChannel(task.id)}>进入任务讨论 →</button>
                  {/* Muse Review Transparency (checked vs unchecked) */}
                  {hasReviewDetail ? (
                    <div className="task-review-box">
                      {Array.isArray(mr.checked) && mr.checked.length > 0 ? (
                        <div className="task-review-row">
                          <span className="task-review-k">Muse 已核验：</span>
                          <span>{mr.checked.join("、")}</span>
                        </div>
                      ) : null}
                      {Array.isArray(mr.unchecked) && mr.unchecked.length > 0 ? (
                        <div className="task-review-row unchecked">
                          <span className="task-review-k">未核验项：</span>
                          <span>{mr.unchecked.join("、")}</span>
                        </div>
                      ) : null}
                      {mr.note ? (
                        <div className="task-review-row">
                          <span className="task-review-k">复核备注：</span>
                          <span>{mr.note}</span>
                        </div>
                      ) : null}
                    </div>
                  ) : null}

                  {/* Latest Rejection Checkpoint (anti-recurrence memory) */}
                  {showRejection ? (
                    <div className="task-reject-history">
                      上次打回（第 {latestRejection.attempt || 1} 轮）：
                      {Array.isArray(latestRejection.reason_tags) && latestRejection.reason_tags.length > 0
                        ? `[${latestRejection.reason_tags.join("、")}] `
                        : ""}
                      {latestRejection.note || ""}
                    </div>
                  ) : null}

                  {/* Structured Approval Prompt (Alma choice.go inspired, API-backed) */}
                  {approval ? (
                    <div className="task-approval-box">
                      <div className="task-approval-title">{approval.title || "需要确认"}</div>
                      <div className="task-approval-q">{approval.question}</div>
                      {approval.detail ? <div className="task-approval-detail">{approval.detail}</div> : null}
                      {approval.command ? (
                        <pre className="task-approval-cmd mono-code">{approval.command}</pre>
                      ) : null}
                      <div className="task-approval-actions">
                        {(approval.options || []).map(opt => {
                          const isDanger = opt.style === "danger" || opt.id === "reject" || opt.id === "deny";
                          const confirmActive =
                            dangerConfirm &&
                            dangerConfirm.taskId === task.id &&
                            dangerConfirm.promptId === approval.prompt_id &&
                            dangerConfirm.optionId === opt.id;
                          if (confirmActive) {
                            return (
                              <span className="inline-danger-confirm" key={opt.id}>
                                <span>确认「{opt.label}」？</span>
                                <button
                                  type="button"
                                  className="pill-chip sm danger"
                                  disabled={isBusy}
                                  onClick={() => submitApprove(task, approval.prompt_id, opt)}
                                >
                                  确认执行
                                </button>
                                <button
                                  type="button"
                                  className="pill-chip sm"
                                  disabled={isBusy}
                                  onClick={() => setDangerConfirm(null)}
                                >
                                  取消
                                </button>
                              </span>
                            );
                          }
                          const btnCls =
                            opt.style === "primary"
                              ? "pill-primary sm"
                              : isDanger
                                ? "pill-chip sm danger"
                                : "pill-chip sm";
                          return (
                            <button
                              key={opt.id}
                              type="button"
                              className={btnCls}
                              disabled={isBusy}
                              onClick={() => {
                                if (isDanger) {
                                  setDangerConfirm({
                                    taskId: task.id,
                                    promptId: approval.prompt_id,
                                    optionId: opt.id
                                  });
                                } else {
                                  submitApprove(task, approval.prompt_id, opt);
                                }
                              }}
                            >
                              {opt.label}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  ) : null}

                  {/* Metadata & WIP / Verified Artifacts */}
                  <div className="todo-foot">
                    <div className="todo-meta-l">
                      <span className="todo-assignee" title={`执行者：${task.assignee}`}>
                        <AgentAvatar
                          agent={{ name: task.assignee }}
                          imgClass="todo-assignee-av"
                          fallbackClass="todo-assignee-fb"
                        />
                        <span>{task.assignee}</span>
                      </span>

                      {tools.map((tool, i) => (
                        <span className="tool-pill" key={`${task.id}-tool-${i}`}>
                          {tool}
                        </span>
                      ))}

                      {hasEvidence ? (
                        <a
                          className="evidence-pill"
                          href={task.evidence_url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          <span aria-hidden="true">↗</span>
                          <span>{task.evidence_label || "查看产物"}</span>
                        </a>
                      ) : null}

                      {artifacts.map((art, i) =>
                        isSafeHref(art) ? (
                          <a
                            className="evidence-pill"
                            key={`${task.id}-art-${i}`}
                            href={art}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            <span aria-hidden="true">↗</span>
                            <span>产物 {i + 1}</span>
                          </a>
                        ) : (
                          <span className="artifact-chip mono-code" key={`${task.id}-art-${i}`} title={art}>
                            {art}
                          </span>
                        )
                      )}
                    </div>

                    {timeStr ? <span className="todo-time mono-num">{timeStr}</span> : null}
                  </div>

                  {/* Owner Control Actions Bar */}
                  {task.status === "已完成待验收" ? (
                    <div className="task-actions-bar">
                      <button
                        type="button"
                        className="pill-primary sm"
                        disabled={isBusy}
                        onClick={() => submitVerify(task)}
                      >
                        {isBusy ? "提交中…" : "确认验收通过"}
                      </button>
                      <button
                        type="button"
                        className="pill-chip sm"
                        disabled={isBusy}
                        onClick={() => {
                          if (isRejectOpen) {
                            setRejectOpenId(null);
                          } else {
                            setRejectOpenId(task.id);
                            setRejectTags([]);
                            setRejectNote("");
                          }
                        }}
                      >
                        {isRejectOpen ? "收起" : "打回"}
                      </button>
                    </div>
                  ) : null}

                  {isRejectOpen ? (
                    <div className="task-inline-panel">
                      <div className="reason-tags-row">
                        {REJECT_PRESET_TAGS.map(tag => (
                          <button
                            key={tag}
                            type="button"
                            className={`reason-tag-pill${rejectTags.includes(tag) ? " active" : ""}`}
                            onClick={() => toggleRejectTag(tag)}
                          >
                            {tag}
                          </button>
                        ))}
                      </div>
                      <div className="task-inline-row">
                        <input
                          type="text"
                          className="task-inline-input"
                          placeholder="补充一句原因（可选）"
                          value={rejectNote}
                          maxLength={300}
                          onChange={e => setRejectNote(e.target.value)}
                          onKeyDown={e => {
                            if (e.key === "Enter") submitReject(task);
                          }}
                        />
                        <button
                          type="button"
                          className="pill-chip sm danger"
                          disabled={isBusy}
                          onClick={() => submitReject(task)}
                        >
                          确认打回
                        </button>
                        <button
                          type="button"
                          className="pill-chip sm"
                          disabled={isBusy}
                          onClick={() => setRejectOpenId(null)}
                        >
                          取消
                        </button>
                      </div>
                    </div>
                  ) : null}

                  {canPause || isPauseRequested || isPaused ? (
                    <div className="task-actions-bar">
                      {canPause ? (
                        <button
                          type="button"
                          className="pill-chip sm"
                          disabled={isBusy}
                          onClick={() => submitPause(task, "pause")}
                        >
                          暂停
                        </button>
                      ) : null}
                      {isPauseRequested ? (
                        <button type="button" className="pill-chip sm" disabled>
                          已发暂停 · 待确认
                        </button>
                      ) : null}
                      {isPaused ? (
                        <button
                          type="button"
                          className="pill-chip sm"
                          disabled={isBusy}
                          onClick={() => submitPause(task, "resume")}
                        >
                          恢复运行
                        </button>
                      ) : null}
                    </div>
                  ) : null}

                  {task.status === "已完成已验" ? (
                    <div className="task-actions-bar">
                      <button
                        type="button"
                        className="pill-chip sm"
                        disabled={isBusy}
                        onClick={() => {
                          if (isReopenOpen) {
                            setReopenOpenId(null);
                          } else {
                            setReopenOpenId(task.id);
                            setReopenNote("");
                          }
                        }}
                      >
                        {isReopenOpen ? "收起" : "重开"}
                      </button>
                    </div>
                  ) : null}

                  {isReopenOpen ? (
                    <div className="task-inline-panel">
                      <div className="task-inline-row">
                        <input
                          type="text"
                          className="task-inline-input"
                          placeholder="重开原因（可选）"
                          value={reopenNote}
                          maxLength={300}
                          onChange={e => setReopenNote(e.target.value)}
                          onKeyDown={e => {
                            if (e.key === "Enter") submitReopen(task);
                          }}
                        />
                        <button
                          type="button"
                          className="pill-primary sm"
                          disabled={isBusy}
                          onClick={() => submitReopen(task)}
                        >
                          确认重开
                        </button>
                        <button
                          type="button"
                          className="pill-chip sm"
                          disabled={isBusy}
                          onClick={() => setReopenOpenId(null)}
                        >
                          取消
                        </button>
                      </div>
                    </div>
                  ) : null}
                </article>
              );
            })
          )}
        </div>
      </div>
      <Team agents={agentsList} onSelectView={onSelectView} />

      {/* Secondary Zone: Real Probe Cards (Preserved, compact so task list stays protagonist) */}
      <div className="probes-section" aria-label="节点与本地桥心跳">
        <div className="probes-head">
          <div>
            <h2 className="probes-title">节点与本地桥心跳</h2>
            <p className="probes-sub">仅展示 VPS 可实测节点与心跳（如实呈现，不造假状态）</p>
          </div>
          <div className="view-controls">
            <div className="seg-pill" role="group" aria-label="筛选可探成员">
              {[
                { id: "all", label: `全部 (${probeable.length})` },
                { id: "blockers", label: "仅看卡点 / 离线" },
                { id: "active", label: "活跃中" }
              ].map(item => (
                <button
                  key={item.id}
                  type="button"
                  className={probeFilter === item.id ? "active" : ""}
                  onClick={() => setProbeFilter(item.id)}
                >
                  {item.label}
                </button>
              ))}
            </div>
            <span className="chart-meta-pill" style={{ color: agStale ? "var(--warn)" : undefined }}>
              {metaParts.join(" · ")}
            </span>
          </div>
        </div>

        {/* Dedicated real-time LocalAgent Card (compact) */}
        <div className="localagent-card compact">
          <div className="localagent-card-top">
            <div className="agent-who">
              <AgentAvatar agent={{ id: "localagent-local", name: "本机LocalAgent" }} imgClass="agent-av" fallbackClass="agent-av-fb" />
              <div>
                <div className="agent-name">本机LocalAgent · GPU dsh 本地桥</div>
                <div className="agent-role">本机LocalAgent每 30 秒心跳推送 · 100.64.0.10:3081</div>
              </div>
            </div>
            <span className={`badge ${lyUnknown ? "" : online ? "ok" : "err"}`}>
              <span className={`dot sm ${lyUnknown ? "unk" : online ? "ok live" : "err"}`} />
              {statusText}
            </span>
          </div>

          <div className="localagent-tiles">
            <div className="soft-tile">
              <div className="soft-tile-k">本地桥连接</div>
              <div className="soft-tile-v" style={{ color: online ? "var(--ok)" : "var(--err)" }}>
                {lyUnknown ? "未知" : online ? `已连通${ly.bridge_version ? " v" + ly.bridge_version : ""}` : "离线（不可达）"}
              </div>
              <div className="soft-tile-s">ComfyUI 8188：{lyUnknown ? "未知" : ly.comfy_ok ? "在线" : "未运行"}</div>
            </div>
            <div className="soft-tile">
              <div className="soft-tile-k">最后心跳</div>
              <div className="soft-tile-v mono-num">{probeAt ? fmtRel(probeAt) : "—"}</div>
              <div className="soft-tile-s mono-num">
                {probeAt ? `${fmtCSTDateTime(probeAt)} CST` : "尚未收到推送"}
              </div>
            </div>
            <div className="soft-tile">
              <div className="soft-tile-k">最近一次在线</div>
              <div className="soft-tile-v mono-num">{online ? "当前在线" : lastOnlineAt ? fmtRel(lastOnlineAt) : "未知"}</div>
              <div className="soft-tile-s mono-num">{lastOnText}</div>
            </div>
          </div>

          {!online && ly?.error ? (
            <div className="agent-blocker-box err" style={{ marginTop: 10 }}>
              实测探测：{ly.error}（如实显示，桥恢复后 30 秒内自动变在线）
            </div>
          ) : null}
        </div>

        {/* Probeable Agents Tray (zero unprobeable placeholder cards) */}
        <div className="agents-tray compact">
          {!probeable.length ? (
            <div className="empty-state">
              {ag.available
                ? "当前没有可探测状态的服务或本地桥条目。"
                : "未读取到 /var/lib/office/agents.json（探不到团队状态，不编造）。"}
            </div>
          ) : !filteredProbes.length ? (
            <div className="empty-state">
              {probeFilter === "blockers"
                ? "当前没有阻塞、异常或离线成员。"
                : "当前没有活跃执行中的成员，切换「全部」可查看所有可探节点。"}
            </div>
          ) : (
            <div className="agents-grid">
              {filteredProbes.map(a => {
                const key = agentKey(a);
                const st = agentStatusMeta(a.status);
                const blocker =
                  a.blocker && a.error && a.blocker !== a.error
                    ? `${a.blocker} · ${a.error}`
                    : a.blocker || a.error || "";
                const isErrBox =
                  a.status === "offline" || a.status === "error" || a.status === "failed" || (a.error && a.status !== "blocked");
                const badgeCls = blocker ? (isErrBox ? "err" : "warn") : st.cls;
                const cardCls = [
                  "agent-card",
                  st.group === "active" ? "is-active" : "",
                  blocker ? (isErrBox ? "is-err-card" : "is-warn-card") : "",
                  focusAgentKey === key ? "is-highlighted" : ""
                ]
                  .filter(Boolean)
                  .join(" ");

                const metaBits = [];
                if (a.source) metaBits.push(`来源 ${a.source}`);
                if (a.probe_at) metaBits.push(`心跳 ${fmtRel(a.probe_at)} (${fmtCST(a.probe_at)} CST)`);
                else if (a.updated_at) metaBits.push(`更新 ${fmtRel(a.updated_at)}`);
                if (a.last_online_at && !a.online) metaBits.push(`上次在线 ${fmtCSTDateTime(a.last_online_at)}`);

                return (
                  <article className={cardCls} id={`agent-card-${key}`} key={key}>
                    <div className="agent-card-top">
                      <div className="agent-who">
                        <AgentAvatar agent={a} imgClass="agent-av" fallbackClass="agent-av-fb" />
                        <div style={{ minWidth: 0 }}>
                          <div className="agent-name">{a.name || a.id}</div>
                          <div className="agent-role">{a.role || a.id || "成员"}</div>
                        </div>
                      </div>
                      <span className={`badge ${badgeCls}`}>
                        <span className={`dot sm ${st.dot}`} />
                        {st.label}
                      </span>
                    </div>
                    <div className="agent-task">{a.task || "当前无任务说明"}</div>
                    {blocker ? <div className={`agent-blocker-box${isErrBox ? " err" : ""}`}>卡点 · {blocker}</div> : null}
                    {metaBits.length ? <div className="agent-meta"><span>{metaBits.join(" · ")}</span></div> : null}
                  </article>
                );
              })}
            </div>
          )}

          {unprobeable.length > 0 ? (
            <div className="agents-honest-strip">
              <span>
                <strong>云端容器外成员（VPS 探不到，不展示假状态）：</strong>
                {unprobeable.map(a => a.name || a.id).join("、")}
              </span>
              <span className="badge">诚实省略 {unprobeable.length} 项</span>
            </div>
          ) : null}
        </div>
      </div>
    </section>
  );
});

export default AgentsView;
