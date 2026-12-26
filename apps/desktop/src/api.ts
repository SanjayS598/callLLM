import { useCallback, useEffect, useRef, useState } from "react";

export type TaskState =
  | "received" | "awaiting_clarification" | "queued" | "planning" | "running" | "awaiting_approval" | "verifying"
  | "paused" | "completed" | "partially_completed" | "failed" | "blocked" | "canceled" | "interrupted";
export type Check = { kind: string; command: string; passed: boolean; exit_code: number | null };
export type FileChange = { path: string; change: string };
export type Report = {
  agent_summary: string; files: FileChange[]; files_error: string | null; verification: Check[]; criteria_note: string;
  duration_s: number | null;
};
export type Task = {
  id: number;
  goal: { id: number; workspace_id: number; title: string; instructions: string; acceptance_criteria: string[]; constraints: string[]; source: string; notification: string };
  state: TaskState; state_reason: string; agent: string; model: string | null; autonomy: string; priority: number;
  attempt: number; max_retries: number; reviewer: string | null; depends_on: number | null; not_before: string | null;
  pull_request: string | null; branch: string | null; worktree: string | null; report: Report | null;
  created_at: string; started_at: string | null; finished_at: string | null;
};
export type Workspace = {
  id: number; name: string; path: string; aliases: string[]; is_git: boolean; allow_non_git: boolean;
  default_branch: string | null; preferred_agent: string; preferred_model: string | null; instructions: string;
  setup_commands: string[]; build_commands: string[]; test_commands: string[]; lint_commands: string[];
  autonomy: string; notification: string;
};
export type Approval = {
  id: number; task_id: number; kind: "approval" | "clarification"; action: string; reason: string; risk: string;
  risk_detail: string; status: string; answer: string | null; decided_via: string | null; expires_at: string; created_at: string;
};
export type TaskEvent = { id: number; task_id: number; kind: string; summary: string; data: Record<string, unknown>; created_at: string };
export type Schedule = { id: number; goal: { title: string; workspace_id: number }; days: number[]; at: string; next_run_at: string };
export type Verification = Check & { id: number; attempt: number; duration_s: number; output: string };
export type Agent = { name: string; installed: boolean; version: string | null; authenticated: boolean | null; detail: string; capabilities: string[]; fake: boolean };
export type Status = {
  dev_mode: boolean; tasks: Partial<Record<TaskState, number>>; running: number[]; pending_approvals: number;
  emergency_stop: boolean; waiting_reason: string | null; max_concurrent_agents: number;
  resources: {
    cpu_percent: number; load: number[]; ram_used_mb: number; ram_total_mb: number; disk_free_mb: number; disk_total_mb: number;
    gpu: { percent: number; memory_used_mb: number; memory_total_mb: number } | null;
  };
};
export type Config = {
  live_communication: boolean; public_url: string; twilio_number: string | null; authorized_numbers: string[];
  realtime_model: string; voice: string; sms_model: string | null; timezone: string; quiet_start: string | null;
  quiet_end: string | null; digest_time: string; call_retries: number; max_call_minutes: number; monthly_budget_usd: number;
  store_transcripts: boolean; transcript_days: number;
};
export type ConfigInfo = { config: Config; secrets: Record<string, boolean>; pin_set: boolean; simulated: boolean };
export type Call = {
  id: number; direction: string; number: string; status: string; task_id: number | null; authenticated: boolean;
  transcript: { role: string; text: string }[]; simulated: boolean; created_at: string; ended_at: string | null;
};
export type Message = { id: number; direction: string; number: string; body: string; status: string; task_id: number | null; simulated: boolean; created_at: string };
export type Notice = { id: number; task_id: number; channel: string; status: string; body: string; error: string; created_at: string };
export type Usage = { month_to_date_usd: number; budget_usd: number; last_30_days_by_kind: Record<string, number>; phone_number_monthly_usd: number; note: string };

export type Server = { url: string; token: string };
export type Link = "connecting" | "online" | "offline" | "refused";

let server: Server = { url: "", token: "" };
const listeners = new Set<(event: TaskEvent | null) => void>();

export function setServer(next: Server) {
  server = next;
}

/** Only HTTPS or this computer: the token must not cross a network in the clear. */
export function checkUrl(raw: string): string {
  const url = new URL(raw.trim());
  const local = ["127.0.0.1", "localhost"].includes(url.hostname);
  if (url.protocol !== "https:" && !(url.protocol === "http:" && local)) throw new Error("Use an https:// address.");
  return url.origin;
}

export async function api<T = unknown>(method: string, path: string, body?: unknown, headers: Record<string, string> = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${server.url}/api${path}`, {
      method,
      headers: { Authorization: `Bearer ${server.token}`, ...(body === undefined ? {} : { "Content-Type": "application/json" }), ...headers },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("The server can't be reached. Check that Tailscale is connected.");
  }
  const text = await response.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    /* handled below */
  }
  if (!response.ok) throw new Error(describe((data as { detail?: unknown } | null)?.detail) || `The server answered ${response.status}.`);
  return data as T;
}

export function describe(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (!Array.isArray(detail)) return "";
  return detail
    .map((d: { loc?: unknown[]; msg?: string }) => `${String(d.loc?.[1] ?? "").replaceAll("_", " ")}: ${(d.msg ?? "").replace(/^Value error, /, "")}`)
    .join(" ");
}

export function onEvent(listener: (event: TaskEvent | null) => void) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

/** Keep the event stream open, reconnecting with backoff. Returns a function that closes it. */
export function connect(onLink: (link: Link) => void): () => void {
  let closed = false, delay = 1000, socket: WebSocket | undefined, timer: number | undefined;
  const open = () => {
    socket = new WebSocket(`${server.url.replace(/^http/, "ws")}/api/stream`);
    socket.onopen = () => socket?.send(JSON.stringify({ token: server.token }));
    socket.onmessage = (raw) => {
      const message = JSON.parse(raw.data as string) as { type: string } & TaskEvent;
      if (message.type === "ready") {
        delay = 1000;
        onLink("online");
        listeners.forEach((l) => l(null)); // Catch up on anything missed while away.
      } else if (message.type === "event") listeners.forEach((l) => l(message));
    };
    socket.onclose = (e) => {
      if (closed) return;
      onLink(e.code === 4401 ? "refused" : "offline");
      if (e.code === 4401) return;
      timer = window.setTimeout(open, delay);
      delay = Math.min(delay * 2, 30_000);
    };
  };
  onLink("connecting");
  open();
  return () => {
    closed = true;
    clearTimeout(timer);
    socket?.close();
  };
}

/** Load a path, and reload when a matching event arrives or the interval passes. */
export function useLive<T>(path: string | null, match: (e: TaskEvent) => boolean = () => true, every = 15_000) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState("");
  const matcher = useRef(match);
  matcher.current = match;
  const current = useRef(path);
  current.current = path;
  const reload = useCallback(async () => {
    if (!path) return;
    try {
      const next = await api<T>("GET", path);
      if (current.current !== path) return;
      setData(next);
      setError("");
    } catch (e) {
      if (current.current === path) setError((e as Error).message);
    }
  }, [path]);
  useEffect(() => {
    setData(undefined);
    void reload();
    let pending: number | undefined;
    const off = onEvent((e) => {
      if (e && !matcher.current(e)) return;
      pending ??= window.setTimeout(() => {
        pending = undefined;
        void reload();
      }, 250);
    });
    const timer = window.setInterval(reload, every);
    return () => {
      off();
      clearTimeout(pending);
      clearInterval(timer);
    };
  }, [reload, every]);
  return { data, error, reload };
}
