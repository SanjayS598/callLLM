import { useState } from "react";
import type { Go } from "../App";
import { api, type Approval, useLive } from "../api";
import { when } from "../format";
import { Act, Empty, Problem } from "../ui";

export function ApprovalRow({ approval: a, go, onDone }: { approval: Approval; go: Go; onDone: () => Promise<void> }) {
  const [answer, setAnswer] = useState("");
  const question = a.kind === "clarification";
  const decide = (allow: boolean) => async () => { await api("POST", `/approvals/${a.id}`, { allow, answer: answer.trim() || null }); await onDone(); };
  return (
    <div className="space-y-2 rounded border border-line border-l-lamp bg-panel p-4" style={{ borderLeftWidth: 3 }}>
      <div className="flex justify-between gap-4 text-sm text-dim">
        <button type="button" className="underline hover:text-ink" onClick={() => go("Tasks", a.task_id)}>Task {a.task_id}</button>
        <span>Expires {when(a.expires_at)}</span>
      </div>
      {question ? <p className="font-medium">{a.action}</p> : <pre className="log max-h-40">{a.action}</pre>}
      {a.reason && <p className="text-sm">{a.reason}</p>}
      {!question && <p className={`text-sm ${a.risk === "high" ? "text-bad" : "text-dim"}`}><span className="capitalize">{a.risk}</span> risk. {a.risk_detail}</p>}
      {question && <textarea className="field" aria-label="Your answer" rows={2} value={answer} onChange={(e) => setAnswer(e.target.value)} />}
      <div className="flex gap-2">
        <Act kind="btn-main" disabled={question && !answer.trim()} confirm={a.risk === "high" ? "Yes, allow it" : undefined} run={decide(true)}>{question ? "Send answer" : "Approve"}</Act>
        <Act run={decide(false)}>{question ? "Let the agent decide" : "Deny"}</Act>
      </div>
    </div>
  );
}

export default function Approvals({ go }: { go: Go }) {
  const { data, error, reload } = useLive<Approval[]>("/approvals");
  const pending = data?.filter((a) => a.status === "pending") ?? [];
  const past = data?.filter((a) => a.status !== "pending") ?? [];
  return (
    <div className="max-w-3xl space-y-8">
      <section className="space-y-3">
        <h1>Approvals</h1>
        <Problem>{error}</Problem>
        {pending.map((a) => <ApprovalRow key={a.id} approval={a} go={go} onDone={reload} />)}
        {data && !pending.length && <Empty>Nothing is waiting for you.</Empty>}
      </section>
      {!!past.length && (
        <section>
          <h2 className="mb-2">Decided</h2>
          {past.map((a) => (
            <div key={a.id} className="grid grid-cols-[minmax(0,1fr)_auto] gap-4 border-t border-line py-2 text-sm">
              <span className="truncate">{a.action}{a.answer && <span className="text-dim"> {a.answer}</span>}</span>
              <span className="text-dim"><span className={a.status === "approved" ? "text-good" : ""}>{a.status}</span>{a.decided_via && a.decided_via !== "system" && ` by ${a.decided_via}`}, {when(a.created_at)}</span>
            </div>
          ))}
        </section>
      )}
    </div>
  );
}
