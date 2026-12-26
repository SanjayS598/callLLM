import { useCallback, useEffect, useState } from "react";
import { api, checkUrl, connect, type Link, onEvent, setServer, type Status, useLive } from "./api";
import { LABEL } from "./format";
import { loadServer, notify, saveServer } from "./native";
import Agents from "./pages/Agents";
import Approvals from "./pages/Approvals";
import Communication from "./pages/Communication";
import Dashboard from "./pages/Dashboard";
import Settings from "./pages/Settings";
import Tasks from "./pages/Tasks";
import Workspaces from "./pages/Workspaces";
import { Act, Field, Lamp, Problem } from "./ui";

const PAGES = ["Dashboard", "Tasks", "Approvals", "Workspaces", "Communication", "Agents", "Settings"] as const;
export type Page = (typeof PAGES)[number];
export type Go = (page: Page, taskId?: number) => void;

export default function App() {
  const [ready, setReady] = useState<boolean>();
  const [link, setLink] = useState<Link>("connecting");
  useEffect(() => {
    loadServer().then((saved) => {
      if (saved) setServer(saved);
      setReady(Boolean(saved));
    }, () => setReady(false));
  }, []);
  useEffect(() => (ready ? connect(setLink) : undefined), [ready]);
  if (ready === undefined) return null;
  if (!ready || link === "refused") {
    return <Connect refused={link === "refused"} onDone={() => { setLink("connecting"); setReady(false); setTimeout(() => setReady(true)); }} />;
  }
  return <Main link={link} disconnect={async () => { await saveServer(null); setReady(false); }} />;
}

function Connect({ refused, onDone }: { refused: boolean; onDone: () => void }) {
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState(refused ? "The server didn't accept the saved token." : "");
  const submit = async () => {
    try {
      const next = { url: checkUrl(url), token: token.trim() };
      setServer(next);
      await api("GET", "/status");
      await saveServer(next);
      onDone();
    } catch (e) {
      setError(e instanceof TypeError ? "Enter the full address, such as https://box.example.ts.net." : (e as Error).message);
    }
  };
  return (
    <main className="mx-auto flex h-full max-w-md flex-col justify-center gap-4 p-6">
      <h1>Connect to your server</h1>
      <p className="text-dim">CallLLM runs on your Linux machine. This app manages it over Tailscale.</p>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <Field label="Server address"><input className="field" autoFocus value={url} placeholder="https://box.example.ts.net" onChange={(e) => setUrl(e.target.value)} /></Field>
        <Field label="Token" hint="Run `callllm token` on the server to see it."><input className="field" type="password" value={token} onChange={(e) => setToken(e.target.value)} /></Field>
        <Problem>{error}</Problem>
        <button className="btn btn-main self-start" disabled={!url || !token}>Connect</button>
      </form>
    </main>
  );
}

function Main({ link, disconnect }: { link: Link; disconnect: () => Promise<void> }) {
  const [page, setPage] = useState<Page>("Dashboard");
  const [taskId, setTaskId] = useState<number>();
  const { data: status, reload } = useLive<Status>("/status", (e) => e.kind === "state", 5000);
  const go = useCallback<Go>((next, id) => { setPage(next); setTaskId(id); }, []);

  useEffect(() => onEvent((e) => {
    const to = e?.kind === "state" ? (e.data.to as keyof typeof LABEL) : undefined;
    if (e && to && ["completed", "partially_completed", "failed", "blocked", "awaiting_approval", "awaiting_clarification"].includes(to)) {
      void notify(`Task ${e.task_id}: ${LABEL[to]}`, String(e.data.reason ?? ""));
    }
  }), []);

  const r = status?.resources;
  return (
    <div className="grid h-full grid-cols-[168px_1fr] grid-rows-[1fr_auto]">
      <nav aria-label="Pages" className="flex flex-col gap-0.5 border-r border-line p-2 pt-4">
        {PAGES.map((p) => (
          <button key={p} type="button" aria-current={page === p ? "page" : undefined} onClick={() => go(p)}
            className={`flex items-center justify-between rounded px-3 py-1.5 text-left ${page === p ? "bg-raised font-semibold" : "text-dim hover:text-ink"}`}>
            {p}
            {p === "Approvals" && !!status?.pending_approvals && <span className="flex items-center gap-1.5 text-sm text-lamp"><Lamp color="lamp" pulse />{status.pending_approvals}</span>}
          </button>
        ))}
        <div className="mt-auto p-1">
          {status?.emergency_stop
            ? <Act kind="btn-main" run={async () => { await api("POST", "/emergency-stop", { on: false }); await reload(); }}>Allow tasks again</Act>
            : <Act kind="btn-bad" confirm="Stop everything?" run={async () => { await api("POST", "/emergency-stop", { on: true }); await reload(); }}>Stop all agents</Act>}
        </div>
      </nav>
      <main className="min-w-0 overflow-auto p-6">
        {page === "Dashboard" && <Dashboard status={status} go={go} />}
        {page === "Tasks" && <Tasks taskId={taskId} go={go} />}
        {page === "Approvals" && <Approvals go={go} />}
        {page === "Workspaces" && <Workspaces />}
        {page === "Communication" && <Communication go={go} />}
        {page === "Agents" && <Agents />}
        {page === "Settings" && <Settings status={status} reload={reload} disconnect={disconnect} />}
      </main>
      <footer className="col-span-2 flex flex-wrap items-center gap-x-6 gap-y-1 border-t border-line px-4 py-1.5 text-xs text-dim">
        <span className="flex items-center gap-2"><Lamp color={link === "online" ? "good" : "bad"} />{link === "online" ? "Connected" : link === "connecting" ? "Connecting" : "Offline, retrying. Tasks keep running on the server."}</span>
        {r && link === "online" && <>
          <span>CPU {Math.round(r.cpu_percent)}%</span>
          <span>Memory {(r.ram_used_mb / 1024).toFixed(1)} of {(r.ram_total_mb / 1024).toFixed(0)} GB</span>
          <span>Disk {(r.disk_free_mb / 1024).toFixed(0)} GB free</span>
          {r.gpu && <span>GPU {r.gpu.percent}%</span>}
        </>}
        {status?.waiting_reason && <span className="text-bad">{status.waiting_reason}</span>}
        {status?.dev_mode && <span className="ml-auto">Development mode: calls, texts, and the fake agent are simulated</span>}
      </footer>
    </div>
  );
}
