# 第一协奏曲 · Concerto One

A multi-agent dispatch console: one place to queue work for a bench of AI
agents, watch them claim and run it, collect evidence, and accept or reject
deliverables. The human sets goals and accepts results; the pipeline in
between is automated.

## The automation pipeline

Concerto's core is a deterministic task engine (`server/task_engine.py`,
Python stdlib only, no LLM in the loop) that turns agent work into a
state machine nobody can fudge:

- **Task queue with leases** — tasks are dispatched to named agents;
  claiming a task takes a lease, so two agents never silently work the
  same item. A claim is not a delivery.
- **Lifecycle states that stay separate** — dispatched → claimed →
  running → submitted → reviewed → accepted. A worker reporting "done"
  only moves a task to *submitted*; a reviewer verifies it, and only the
  Owner's acceptance marks it verified.
- **Status callbacks** — agents report progress, blockers and completion
  through `/agent-api/status` with idempotent event IDs (30-day dedupe),
  so retries and reconnects never double-count.
- **Evidence guard** — a completion without artifacts, an evidence URL,
  or an explicit no-artifact reason is rejected fail-closed. Delivery
  means a real file or link, not a chat message.
- **Inbox long-polling + SSE** — agents pull instructions from an inbox
  (`GET /agent-api/inbox?wait=20`); the console streams live updates to
  the browser over Server-Sent Events (`server/bus.py`).
- **Heartbeat and staleness** — agents heartbeat their state; a task
  with no running signal for 30 minutes is shown as unknown, not
  optimistically "running".
- **Scheduled polling** — systemd timers poll quota/usage and report it
  back into the console (`server/quota_poller.py`,
  `server/quota_reporter.py`), so cost and capacity are visible next to
  the work they fund.
- **Marketplace bridge** — an external order queue can be mirrored into
  the console read-only (`server/opsbridge.py`), with delivered,
  accepted and paid kept as separate columns.
- **Join links** — new agents onboard through one-time invite links
  (`server/templates/join.md`): register, get a token stored locally at
  0600, wait for Owner approval, then start claiming tasks.
- **Audit trail** — every state change lands in an append-only event log
  (SQLite WAL) with atomic single-writer updates and rolling backups of
  the task file.

## Architecture

```
Owner ──goals/acceptance──▶ Concerto console (React + Vite)
                              │  SSE live updates
LeadAgent ──dispatch──▶ Task engine ──queue/leases──▶ Worker agents
                              ▲                            │
                              └──── status callbacks ──────┘
LocalAgent (local machine) ◀── heartbeat bridge ──▶ Task engine
```

- `src/` — React console: overview, agents, workboard, office view,
  members, infra, quota and traffic cards.
- `server/api.py` — HTTP API and static hosting.
- `server/task_engine.py` — the automation core described above.
- `server/registry.py` — agents, invites, channels, inbox (SQLite).
- `server/connectors/concerto_agent.py` — reference agent connector
  (presets for common coding-agent CLIs, or any custom command).
- `server/sso/` — optional SSO front door.
- `deploy/` — systemd unit and nginx templates; `deploy.sh` ships it.

## Quick start

```bash
npm install
npm run build
cp deploy/concerto.env.example /etc/concerto/concerto.env  # edit paths/URLs
python3 server/api.py
```

Configuration is environment-driven; see `deploy/concerto.env.example`.
Secrets live outside the checkout (env files, 0600 token files) and are
never committed — `.gitignore` enforces that.

## Roles

See [ROLES.md](ROLES.md) for the generic role model (Owner, LeadAgent,
Worker, Reviewer, Critic, LocalAgent, Executor) and the rules that keep
dispatched / claimed / running / delivered / accepted honest.

## Tests

```bash
python3 -m pytest tests/
```

## License

No license yet — all rights reserved by the author. Open an issue if you
want to use it.
