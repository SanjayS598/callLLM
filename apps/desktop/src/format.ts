import type { Task, TaskState } from "./api";

export const FINISHED: TaskState[] = ["completed", "partially_completed", "failed", "blocked", "canceled", "interrupted"];
export const NEEDS_YOU: TaskState[] = ["awaiting_approval", "awaiting_clarification"];

export const LABEL: Record<TaskState, string> = {
  received: "Received", queued: "Queued", planning: "Preparing", running: "Working", verifying: "Verifying",
  awaiting_approval: "Needs approval", awaiting_clarification: "Has a question", paused: "Paused", completed: "Completed",
  partially_completed: "Partly complete", failed: "Failed", blocked: "Blocked", canceled: "Canceled", interrupted: "Interrupted",
};

export function tone(state: TaskState): "lamp" | "run" | "good" | "bad" | "dim" {
  if (NEEDS_YOU.includes(state)) return "lamp";
  if (["planning", "running", "verifying"].includes(state)) return "run";
  if (state === "completed") return "good";
  if (["failed", "blocked", "interrupted", "partially_completed"].includes(state)) return "bad";
  return "dim";
}

export const TEXT = { lamp: "text-lamp", run: "text-run", good: "text-good", bad: "text-bad", dim: "text-dim" };
export const FILL = { lamp: "bg-lamp", run: "bg-run", good: "bg-good", bad: "bg-bad", dim: "bg-dim" };

export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

export function taskDuration(task: Pick<Task, "started_at" | "finished_at">, now = Date.now()): string {
  if (!task.started_at) return "";
  const end = task.finished_at ? Date.parse(task.finished_at) : now;
  return duration((end - Date.parse(task.started_at)) / 1000);
}

export function when(iso: string, now = new Date()): string {
  const date = new Date(iso);
  const time = date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return date.toDateString() === now.toDateString() ? time : `${date.toLocaleDateString([], { month: "short", day: "numeric" })}, ${time}`;
}

export const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function dayNames(days: number[]): string {
  if (days.length === 7) return "Every day";
  if (days.join() === "0,1,2,3,4") return "Weekdays";
  return days.map((d) => DAYS[d]).join(", ");
}

/** The stages a task has really reached. There is no percentage, because none is known. */
export function stages(state: TaskState): { name: string; status: "done" | "now" | "ahead" }[] {
  const names = ["Queued", "Preparing", "Working", "Verifying", "Done"];
  const at = { received: 0, queued: 0, planning: 1, running: 2, awaiting_approval: 2, awaiting_clarification: 2, verifying: 3, completed: 5, partially_completed: 5 } as Partial<Record<TaskState, number>>;
  const here = at[state];
  if (here === undefined) return [];
  return names.map((name, i) => ({ name, status: i < here ? "done" : i === here ? "now" : "ahead" }));
}
