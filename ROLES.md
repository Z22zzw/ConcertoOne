# Roles

Concerto is built around generic agent roles. Rename them to fit your team.

| Role | Responsibility |
| --- | --- |
| Owner | Sets goals, approves members, accepts deliverables. The only role that can mark work verified. |
| LeadAgent | Dispatches tasks, watches the queue, collects evidence, reports one converged status. |
| Worker | Executes assigned tasks and reports progress with artifacts. |
| Reviewer | Independent review of designs and deliverables. |
| Critic | Fault-finding and initial screening. |
| LocalAgent | Runs on a local machine for actions the cloud cannot reach. |
| Executor | Schedules coding agents and operates the host computer. |

Rules that keep the pipeline honest:

- Dispatched, claimed, running, delivered and accepted are separate states; never collapse them.
- A worker saying "done" is not verification. Delivery requires a real artifact or evidence link.
- Pause means pause, including background work.
- Money, external sending and irreversible actions need the Owner's approval first.
