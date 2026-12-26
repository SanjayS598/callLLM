# CallLLM design

Status: approved 2026-12-25. This records decisions that refine the full project
specification; where it is silent, the specification applies.

## Intent
Call your computer, give it a task, get a call back when it is done. Single user,
always-on home machine, MacBook optional. "Done" must be backed by evidence.

**Non-goals:** a custom coding agent, a custom speech pipeline, local models,
Kubernetes/Redis/PostgreSQL. **Anti-goals:** claiming unverified success; exposing
management routes publicly; touching the user's own working tree.

## Approaches
1. **Two Python services (chosen).** A private service owns the API, engine and
   SQLite. A small public ingress handles only Twilio and calls the private service
   through a narrow authenticated interface.
2. One service with public and private routes: simpler, but one routing mistake
   exposes management.
3. A queue plus workers: more moving parts than 16 GB and two agents justify.

## Decisions
- **Goal and task.** A goal is the objective. Its task is the numbered execution
  record. Retries and follow-ups continue the same task, session and worktree.
- **Codex** uses `codex app-server` (JSON-RPC over stdio). **Claude Code** uses `-p`
  with bidirectional stream-json. Both were probed live and support answering an
  approval in the middle of a turn.
- **Claude settings** from users and repositories are not loaded, since hooks and
  permission rules in them could widen access. Agents are told to read CLAUDE.md.
- **Completion** needs changes plus passing verification commands. With no commands
  configured, the best possible outcome is `partially_completed`.
- **Autonomy.** Developer verifies once and leaves work uncommitted in the worktree.
  Autonomous adds fix-and-retry and local commits. Extended adds push and PRs.
- **Approvals** have a risk level: SMS can approve low, an authenticated call can
  approve medium, only the dashboard can approve high. Expiry means denial.
- **Restart.** Active tasks become `interrupted`, never silently rerun. Resuming
  continues the saved agent session.
- **Worktrees** live in the data directory, outside the user's checkout.
- **Commands** are argument lists run without a shell. Subprocess environments are
  built from an allowlist, so backend keys never reach an agent.
- **Isolation.** Children share the server's user, so on Linux each runs under bubblewrap with CallLLM's data and
  processes hidden. The relay has its own user. Claude's and Codex's own sandboxes limit writes and network.
- **Development mode** adds a fake agent, and later fake providers, labelled fake
  everywhere. No paid calls or messages without the user's consent.

## Delivery
Phases 1 to 7 of the specification, with verification, bounded retries, approvals and
restart recovery moved into Phase 1. One branch per phase.
