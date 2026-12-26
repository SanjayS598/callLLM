import { useEffect, useState } from "react";
import type { Go } from "../App";
import { api, type Approval, type FileChange, onEvent, type Schedule, type Task, type TaskEvent, type TaskState, useLive, type Verification, type Workspace } from "../api";
import { dayNames, DAYS, duration, FINISHED, LABEL, taskDuration, when } from "../format";
import { Act, AUTONOMY, Dialog, Empty, Field, NOTIFY, Pick, Problem, StageLine, StateTag } from "../ui";
import { ApprovalRow } from "./Approvals";

const VIEWS: Record<string, (s: TaskState) => boolean> = {
  All: () => true,
  Active: (s) => !FINISHED.includes(s) && s !== "queued" && s !== "received",
  Queued: (s) => s === "queued" || s === "received",
  Completed: (s) => s === "completed" || s === "partially_completed",
  Failed: (s) => ["failed", "blocked", "interrupted"].includes(s),
  Canceled: (s) => s === "canceled",
};

export function TaskRow({ task, go, selected }: { task: Task; go: Go; selected?: boolean }) {
  return (
    <button type="button" onClick={() => go("Tasks", task.id)} aria-current={selected || undefined}
      className={`grid w-full grid-cols-[2.5rem_minmax(0,1fr)_auto] items-baseline gap-x-3 border-t border-line px-2 py-2 text-left hover:bg-panel ${selected ? "bg-panel" : ""}`}>
      <span className="text-sm text-dim">{task.id}</span>
      <span className="min-w-0">
        <span className="block truncate font-medium">{task.goal.title}</span>
        <span className="block truncate text-sm text-dim">{task.state_reason || task.goal.instructions}</span>
      </span>
      <span className="text-right"><StateTag state={task.state} /><span className="block text-xs text-dim"><span className="capitalize">{task.agent}</span> {taskDuration(task)}</span></span>
    </button>
  );
}

export default function Tasks({ taskId, go }: { taskId?: number; go: Go }) {
  const [view, setView] = useState("All");
  const [creating, setCreating] = useState(false);
  const { data, error, reload } = useLive<Task[]>("/tasks?limit=300", (e) => e.kind === "state");
  const schedules = useLive<Schedule[]>("/schedules");
  const shown = data?.filter((t) => VIEWS[view]!(t.state)) ?? [];
  return (
    <div className={taskId ? "grid gap-8 lg:grid-cols-[320px_minmax(0,1fr)]" : "max-w-4xl"}>
      <section className={taskId ? "hidden lg:block" : ""}>
        <div className="mb-3 flex items-center justify-between"><h1>Tasks</h1><button type="button" className="btn btn-main" onClick={() => setCreating(true)}>New task</button></div>
        <div className="mb-3 flex flex-wrap gap-1 text-sm">
          {Object.keys(VIEWS).map((v) => <button key={v} type="button" aria-pressed={view === v} onClick={() => setView(v)} className={`rounded px-2 py-0.5 ${view === v ? "bg-raised font-semibold" : "text-dim hover:text-ink"}`}>{v}</button>)}
        </div>
        <Problem>{error}</Problem>
        {shown.map((t) => <TaskRow key={t.id} task={t} go={go} selected={t.id === taskId} />)}
        {data && !shown.length && <Empty>{view === "All" ? "No tasks yet. Create one here, or call or text CallLLM." : `No ${view.toLowerCase()} tasks.`}</Empty>}
        {!!schedules.data?.length && (
          <div className="mt-8">
            <h2 className="mb-2">Repeating</h2>
            {schedules.data.map((s) => (
              <div key={s.id} className="flex items-center justify-between gap-3 border-t border-line px-2 py-2">
                <div className="min-w-0"><p className="truncate font-medium">{s.goal.title}</p><p className="text-sm text-dim">{dayNames(s.days)} at {s.at}, next {when(s.next_run_at)}</p></div>
                <Act confirm="Stop repeating?" run={async () => { await api("DELETE", `/schedules/${s.id}`); await schedules.reload(); }}>Remove</Act>
              </div>
            ))}
          </div>
        )}
      </section>
      {taskId && <Detail key={taskId} id={taskId} go={go} />}
      {creating && <NewTask tasks={data ?? []} onClose={() => setCreating(false)} onCreated={(t) => { setCreating(false); void reload(); void schedules.reload(); if (t) go("Tasks", t.id); }} />}
    </div>
  );
}

function NewTask({ tasks, onClose, onCreated }: { tasks: Task[]; onClose: () => void; onCreated: (t?: Task) => void }) {
  const { data: workspaces } = useLive<Workspace[]>("/workspaces", () => false);
  const [key] = useState(() => crypto.randomUUID());
  const [form, setForm] = useState({ workspace: "", title: "", instructions: "", criteria: "", agent: "", autonomy: "", notification: "", reviewer: "", start: "now", after: "", at: "09:00" });
  const [days, setDays] = useState([0, 1, 2, 3, 4]);
  const set = (k: keyof typeof form) => (v: string) => setForm((f) => ({ ...f, [k]: v }));
  const ws = workspaces?.find((w) => String(w.id) === form.workspace) ?? workspaces?.[0];
  const earlier = tasks.filter((t) => t.goal.workspace_id === ws?.id);
  const submit = async () => {
    const goal = {
      workspace_id: ws!.id, title: form.title, instructions: form.instructions,
      acceptance_criteria: form.criteria.split("\n").map((s) => s.trim()).filter(Boolean),
      agent: form.agent || null, autonomy: form.autonomy || null, notification: form.notification || null,
      reviewer: form.reviewer || null, depends_on: form.start === "after" ? Number(form.after || earlier[0]?.id) : null,
    };
    if (form.start === "repeat") {
      await api("POST", "/schedules", { goal, days, at: form.at });
      return onCreated();
    }
    onCreated(await api<Task>("POST", "/goals", goal, { "Idempotency-Key": key }));
  };
  return (
    <Dialog title="New task" onClose={onClose}>
      {workspaces && !ws ? <Empty>Add a workspace first, so the agent has a project to work in.</Empty> : (
        <div className="grid gap-4">
          <Field label="Workspace"><Pick value={String(ws?.id ?? "")} onChange={set("workspace")} options={Object.fromEntries((workspaces ?? []).map((w) => [w.id, w.name]))} /></Field>
          <Field label="Title"><input className="field" value={form.title} maxLength={200} onChange={(e) => set("title")(e.target.value)} /></Field>
          <Field label="What should the agent do?"><textarea className="field" rows={5} value={form.instructions} onChange={(e) => set("instructions")(e.target.value)} /></Field>
          <Field label="Done when" hint="One outcome per line. Optional."><textarea className="field" rows={3} value={form.criteria} onChange={(e) => set("criteria")(e.target.value)} /></Field>
          <div className="grid grid-cols-3 gap-3">
            <Field label="Agent"><Pick value={form.agent} onChange={set("agent")} options={{ "": `Default (${ws?.preferred_agent ?? ""})`, claude: "Claude Code", codex: "Codex" }} /></Field>
            <Field label="Autonomy"><Pick value={form.autonomy} onChange={set("autonomy")} options={{ "": "Workspace default", ...AUTONOMY }} /></Field>
            <Field label="Tell me by"><Pick value={form.notification} onChange={set("notification")} options={{ "": "Workspace default", ...NOTIFY }} /></Field>
            <Field label="Reviewed by"><Pick value={form.reviewer} onChange={set("reviewer")} options={{ "": "No review", claude: "Claude Code", codex: "Codex" }} /></Field>
            <Field label="Start"><Pick value={form.start} onChange={set("start")} options={{ now: "Now", ...(earlier.length && { after: "After another task" }), repeat: "On a schedule" }} /></Field>
            {form.start === "after" && <Field label="After"><Pick value={form.after} onChange={set("after")} options={Object.fromEntries(earlier.map((t) => [t.id, `${t.id}: ${t.goal.title}`]))} /></Field>}
            {form.start === "repeat" && <Field label="At"><input type="time" className="field" value={form.at} onChange={(e) => set("at")(e.target.value)} /></Field>}
          </div>
          {form.start === "repeat" && <div className="flex gap-1" role="group" aria-label="Days">{DAYS.map((d, i) => <button key={d} type="button" className={`btn ${days.includes(i) ? "btn-main" : ""}`} aria-pressed={days.includes(i)} onClick={() => setDays(days.includes(i) ? days.filter((x) => x !== i) : [...days, i].sort())}>{d}</button>)}</div>}
          <Act kind="btn-main" disabled={!ws || !form.title.trim() || !form.instructions.trim() || (form.start === "repeat" && !days.length)} run={submit}>{form.start === "repeat" ? "Save schedule" : "Create task"}</Act>
        </div>
      )}
    </Dialog>
  );
}

function useEvents(id: number) {
  const [events, setEvents] = useState<TaskEvent[]>([]);
  useEffect(() => {
    let last = 0, busy = false, again = false, gone = false;
    const pull = async () => {
      if (busy) return void (again = true);
      busy = true;
      do {
        again = false;
        try {
          let page: TaskEvent[];
          do {
            page = await api<TaskEvent[]>("GET", `/tasks/${id}/events?after=${last}&limit=1000`);
            if (gone) return;
            if (page.length) {
              last = page.at(-1)!.id;
              const next = page;
              setEvents((old) => [...old, ...next].slice(-3000));
            }
          } while (page.length === 1000);
        } catch { /* The next event or reconnect tries again. */ }
      } while (again);
      busy = false;
    };
    void pull();
    const off = onEvent((e) => { if (!e || e.task_id === id) void pull(); });
    return () => { gone = true; off(); };
  }, [id]);
  return events;
}

function Detail({ id, go }: { id: number; go: Go }) {
  const mine = (e: TaskEvent) => e.task_id === id;
  const { data: task, error, reload } = useLive<Task>(`/tasks/${id}`, (e) => mine(e) && e.kind === "state");
  const approvals = useLive<Approval[]>("/approvals?status=pending", mine);
  const checks = useLive<Verification[]>(`/tasks/${id}/verification`, (e) => mine(e) && e.kind === "verification");
  const events = useEvents(id);
  const [tab, setTab] = useState("Activity");
  const [text, setText] = useState("");
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(t); }, []);
  if (!task) return <Problem>{error}</Problem>;
  const act = (what: string, body?: unknown) => async () => { await api("POST", `/tasks/${id}/${what}`, body); await reload(); };
  const finished = FINISHED.includes(task.state);
  const waiting = approvals.data?.filter((a) => a.task_id === id) ?? [];
  const tabs = ["Activity", "Changes", `Checks${checks.data?.length ? ` (${checks.data.length})` : ""}`, "Goal"];
  return (
    <article className="min-w-0 space-y-5">
      <header className="space-y-3">
        <button type="button" className="btn" onClick={() => go("Tasks")}>All tasks</button>
        <div className="flex flex-wrap items-baseline justify-between gap-3"><h1>{task.goal.title}</h1><StateTag state={task.state} /></div>
        <p className="text-sm text-dim">Task {task.id}, <span className="capitalize">{task.agent}</span>{task.started_at && `, ran ${taskDuration(task)}`}{task.attempt > 0 && `, retry ${task.attempt} of ${task.max_retries}`}{task.branch && <>, branch <span className="text-ink select-all">{task.branch}</span></>}</p>
        <StageLine state={task.state} />
        {task.state === "queued" && task.depends_on && <p className="text-sm text-dim">Starts after task {task.depends_on} completes.</p>}
        {task.state === "queued" && task.not_before && <p className="text-sm text-dim">Starts {when(task.not_before)}.</p>}
        {task.pull_request && <p className="text-sm">Pull request: <span className="select-all">{task.pull_request}</span></p>}
        {task.state_reason && !waiting.length && <p>{task.state_reason}</p>}
        <div className="flex flex-wrap gap-2">
          {!finished && task.state !== "paused" && <Act run={act("pause")}>Pause</Act>}
          {(task.state === "paused" || (finished && task.state !== "completed")) && <Act run={act("resume")}>{task.state === "paused" || task.state === "interrupted" ? "Resume" : "Retry"}</Act>}
          {task.state === "queued" && <Act run={act("priority", { priority: Math.min(100, task.priority + 10) })}>Move up</Act>}
          {finished && task.worktree && !!task.report?.files.length && <>
            {!task.pull_request && <Act confirm="Push and open it?" run={act("publish", { pull_request: true })}>Create pull request</Act>}
            <Act confirm="Push the branch?" run={act("publish", {})}>Push branch</Act>
          </>}
          {finished && task.worktree && <Act kind="btn-bad" confirm="Delete all its changes?" run={act("discard")}>Discard work</Act>}
          {!finished && <Act kind="btn-bad" confirm="Cancel this task?" run={act("cancel")}>Cancel</Act>}
        </div>
      </header>
      {waiting.map((a) => <ApprovalRow key={a.id} approval={a} go={go} onDone={approvals.reload} />)}
      {finished && task.report && <ReportView task={task} />}
      <div>
        <div role="tablist" className="flex gap-4 border-b border-line text-sm">
          {tabs.map((t) => { const name = t.split(" ")[0]!; return <button key={name} type="button" role="tab" aria-selected={tab === name} onClick={() => setTab(name)} className={`-mb-px border-b-2 pb-1.5 ${tab === name ? "border-ink font-semibold" : "border-transparent text-dim hover:text-ink"}`}>{t}</button>; })}
        </div>
        <div className="pt-3">
          {tab === "Activity" && <Activity events={events} />}
          {tab === "Changes" && <Changes id={id} version={events.length} />}
          {tab === "Checks" && (checks.data?.length ? checks.data.map((c) => (
            <details key={c.id} className="border-t border-line py-2 first:border-0">
              <summary className="cursor-pointer text-sm"><span className={c.passed ? "text-good" : "text-bad"}>{c.passed ? "Passed" : "Failed"}</span> {c.command} <span className="text-dim">({c.kind}, {duration(c.duration_s)}{c.attempt > 0 && `, retry ${c.attempt}`})</span></summary>
              <pre className="log mt-2 max-h-96">{c.output || "No output."}</pre>
            </details>
          )) : <Empty>No checks have run. Set test, lint, and build commands on the workspace.</Empty>)}
          {tab === "Goal" && <div className="space-y-3 text-sm"><p className="whitespace-pre-wrap">{task.goal.instructions}</p>{!!task.goal.acceptance_criteria.length && <div><p className="font-medium">Done when</p><ul className="list-disc pl-5">{task.goal.acceptance_criteria.map((c) => <li key={c}>{c}</li>)}</ul></div>}</div>}
        </div>
      </div>
      <div className="space-y-2">
        <Field label={finished ? "Follow up" : "Add instructions"} hint={finished ? "Continues the same agent session and branch." : "The agent gets this after its current step."}>
          <textarea className="field" rows={2} value={text} onChange={(e) => setText(e.target.value)} />
        </Field>
        <Act disabled={!text.trim()} run={async () => { await act("instructions", { text })(); setText(""); }}>Send</Act>
      </div>
    </article>
  );
}

function ReportView({ task }: { task: Task }) {
  const r = task.report!;
  return (
    <section className="space-y-2 rounded border border-line bg-panel p-4 text-sm">
      {r.agent_summary && <p className="max-w-[75ch] whitespace-pre-wrap">{r.agent_summary}</p>}
      <p className="text-dim">{r.files.length} {r.files.length === 1 ? "file" : "files"} changed. {r.verification.length ? `${r.verification.filter((c) => c.passed).length} of ${r.verification.length} checks passed.` : "No checks were run, so this result is not verified."}</p>
      {!!task.goal.acceptance_criteria.length && <p className="text-dim">{r.criteria_note}</p>}
      <Problem>{r.files_error}</Problem>
    </section>
  );
}

function Activity({ events }: { events: TaskEvent[] }) {
  const [raw, setRaw] = useState(false);
  const shown = events.filter((e) => e.kind !== "usage" && (raw || e.kind !== "tool_result"));
  return (
    <>
      <label className="mb-2 flex items-center gap-2 text-sm text-dim"><input type="checkbox" checked={raw} onChange={(e) => setRaw(e.target.checked)} />Show command output</label>
      <ol className="max-h-[60vh] overflow-auto text-sm">
        {shown.map((e) => (
          <li key={e.id} className="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-3 py-1">
            <time className="text-xs leading-5 text-dim">{when(e.created_at)}</time>
            <div className={e.kind === "message" ? "" : e.kind === "error" || e.data.is_error ? "text-bad" : "text-dim"}>
              <span className="break-words whitespace-pre-wrap">{e.kind === "state" ? LABEL[e.data.to as TaskState] : e.summary}</span>
              {raw && typeof e.data.output === "string" && e.data.output && <pre className="log mt-1 max-h-60">{e.data.output}</pre>}
            </div>
          </li>
        ))}
      </ol>
      {!shown.length && <Empty>Activity appears here once the task starts.</Empty>}
    </>
  );
}

function Changes({ id, version }: { id: number; version: number }) {
  const [data, setData] = useState<{ files: FileChange[]; diff: string }>();
  const [error, setError] = useState("");
  const step = Math.floor(version / 10);
  useEffect(() => { api<{ files: FileChange[]; diff: string }>("GET", `/tasks/${id}/diff`).then(setData, (e: Error) => setError(e.message)); }, [id, step]);
  if (error) return <Problem>{error}</Problem>;
  if (!data) return null;
  if (!data.files.length) return <Empty>No files changed yet.</Empty>;
  return (
    <div className="space-y-3">
      <ul className="text-sm">{data.files.map((f) => <li key={f.path}><span className={f.change === "deleted" ? "text-bad" : f.change === "created" ? "text-good" : "text-dim"}>{f.change}</span> {f.path}</li>)}</ul>
      <pre className="log max-h-[60vh]">{data.diff.split("\n").map((line, i) => {
        const color = /^(\+\+\+|---|diff |index )/.test(line) ? "text-dim" : line[0] === "+" ? "text-good" : line[0] === "-" ? "text-bad" : line.startsWith("@@") ? "text-run" : "";
        return <span key={i} className={`block ${color}`}>{line || " "}</span>;
      })}</pre>
    </div>
  );
}
