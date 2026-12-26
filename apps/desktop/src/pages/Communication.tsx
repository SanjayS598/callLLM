import { useState } from "react";
import type { Go } from "../App";
import { api, type Call, type ConfigInfo, type Message, type Notice, useLive } from "../api";
import { when } from "../format";
import { Act, Empty, Problem } from "../ui";

function TaskLink({ id, go }: { id: number | null; go: Go }) {
  return id ? <button type="button" className="underline hover:text-ink" onClick={() => go("Tasks", id)}>Task {id}</button> : null;
}

export default function Communication({ go }: { go: Go }) {
  const calls = useLive<Call[]>("/calls");
  const messages = useLive<Message[]>("/messages");
  const notices = useLive<Notice[]>("/notifications");
  const info = useLive<ConfigInfo>("/config", () => false);
  const [text, setText] = useState("");
  const simulated = info.data?.simulated;
  return (
    <div className="grid grid-cols-1 gap-10 lg:grid-cols-2 [&>*]:min-w-0">
      <section className="space-y-3">
        <h1>Texts</h1>
        <Problem>{messages.error}</Problem>
        <div className="flex gap-2">
          <input className="field" aria-label="Message" placeholder={simulated ? "Pretend to text CallLLM" : "Text your own phone"} value={text} onChange={(e) => setText(e.target.value)} />
          <Act disabled={!text.trim()} run={async () => { await api("POST", simulated ? "/dev/sms" : "/test/sms", { body: text }); setText(""); await messages.reload(); }}>{simulated ? "Simulate" : "Send"}</Act>
        </div>
        <ul className="space-y-2">
          {messages.data?.map((m) => (
            <li key={m.id} className={`max-w-[85%] rounded border border-line p-2.5 text-sm ${m.direction === "inbound" ? "ml-auto bg-raised" : "bg-panel"}`}>
              <p className="whitespace-pre-wrap">{m.body}</p>
              <p className="mt-1 flex gap-3 text-xs text-dim"><span>{when(m.created_at)}</span><span className={["failed", "undelivered", "unknown"].includes(m.status) ? "text-bad" : ""}>{m.simulated ? "simulated" : m.status}</span><TaskLink id={m.task_id} go={go} /></p>
            </li>
          ))}
        </ul>
        {messages.data && !messages.data.length && <Empty>No texts yet.</Empty>}
      </section>
      <div className="space-y-8">
        <section>
          <div className="mb-2 flex items-center justify-between"><h1>Calls</h1><Act run={async () => { await api("POST", "/test/call"); await calls.reload(); }}>{simulated ? "Simulate a call" : "Call me"}</Act></div>
          {calls.data?.map((c) => {
            const missed = !!c.ended_at && !c.authenticated;
            return (
              <details key={c.id} className="border-t border-line py-2 text-sm">
                <summary className="cursor-pointer">{c.direction === "inbound" ? "You called" : "CallLLM called you"}, {when(c.created_at)} <span className={missed ? "text-bad" : "text-dim"}>{missed ? (c.direction === "inbound" ? "ended without a PIN" : "missed") : c.status}{c.simulated && ", simulated"}</span></summary>
                <div className="space-y-1 py-2 pl-4 text-dim"><TaskLink id={c.task_id} go={go} />{c.transcript.map((t, i) => <p key={i}>{t.role === "tool" ? `Used ${t.text.replaceAll("_", " ")}` : `CallLLM: ${t.text}`}</p>)}{!c.transcript.length && <p>No transcript.</p>}</div>
              </details>
            );
          })}
          {calls.data && !calls.data.length && <Empty>No calls yet.</Empty>}
        </section>
        <section>
          <h2 className="mb-2">Notification delivery</h2>
          {notices.data?.slice(0, 30).map((n) => <div key={n.id} className="border-t border-line py-2 text-sm"><p className="truncate">{n.body}</p><p className="text-xs text-dim">{n.channel}, <span className={["failed", "skipped", "unknown"].includes(n.status) ? "text-bad" : ""}>{n.status}</span>{n.error && `. ${n.error}`}</p></div>)}
          {notices.data && !notices.data.length && <Empty>Nothing has been sent yet.</Empty>}
        </section>
      </div>
    </div>
  );
}
