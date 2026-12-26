import type { Go } from "../App";
import { type Agent, type Approval, type Call, type ConfigInfo, type Message, type Status, type Task, type Usage, useLive } from "../api";
import { FINISHED, when } from "../format";
import { Empty, Lamp, Problem } from "../ui";
import { ApprovalRow } from "./Approvals";
import { TaskRow } from "./Tasks";

export default function Dashboard({ status, go }: { status?: Status; go: Go }) {
  const tasks = useLive<Task[]>("/tasks?limit=50");
  const approvals = useLive<Approval[]>("/approvals?status=pending");
  const calls = useLive<Call[]>("/calls?limit=4");
  const messages = useLive<Message[]>("/messages?limit=4");
  const agents = useLive<Agent[]>("/agents", () => false, 120_000);
  const usage = useLive<Usage>("/usage", () => false, 60_000);
  const config = useLive<ConfigInfo>("/config", () => false, 60_000);
  const open = tasks.data?.filter((t) => !FINISHED.includes(t.state)) ?? [];
  const done = tasks.data?.filter((t) => FINISHED.includes(t.state)).slice(0, 6) ?? [];
  const contact = [
    ...(calls.data ?? []).map((c) => ({ key: `c${c.id}`, at: c.created_at, text: `${c.direction === "inbound" ? "Call from you" : "Call to you"}, ${c.status}` })),
    ...(messages.data ?? []).map((m) => ({ key: `m${m.id}`, at: m.created_at, text: `${m.direction === "inbound" ? "You" : "CallLLM"}: ${m.body}` })),
  ].sort((a, b) => b.at.localeCompare(a.at)).slice(0, 5);
  const phone = phoneState(config.data);
  return (
    <div className="grid gap-x-10 gap-y-8 lg:grid-cols-[minmax(0,1fr)_240px]">
      <div className="min-w-0 space-y-8">
        <Problem>{tasks.error}</Problem>
        {!!approvals.data?.length && (
          <section className="space-y-3">
            <h2 className="flex items-center gap-2.5"><Lamp color="lamp" pulse />Waiting for you</h2>
            {approvals.data.map((a) => <ApprovalRow key={a.id} approval={a} go={go} onDone={approvals.reload} />)}
          </section>
        )}
        <section>
          <h2 className="mb-2">On the line</h2>
          {open.map((t) => <TaskRow key={t.id} task={t} go={go} />)}
          {tasks.data && !open.length && <Empty>Nothing is running. Call or text CallLLM, or create a task from the Tasks page.</Empty>}
        </section>
        {!!done.length && <section><h2 className="mb-2">Finished</h2>{done.map((t) => <TaskRow key={t.id} task={t} go={go} />)}</section>}
      </div>
      <aside className="space-y-7 text-sm">
        <section>
          <h2 className="mb-2">Phone</h2>
          <p className="flex items-start gap-2"><span className="mt-1.5 flex"><Lamp color={phone.ok ? "good" : "dim"} /></span>{phone.text}</p>
        </section>
        <section>
          <h2 className="mb-2">Agents</h2>
          {agents.data?.map((a) => {
            const ok = a.installed && a.authenticated !== false;
            return <p key={a.name} className="flex items-center gap-2 py-0.5"><Lamp color={ok ? "good" : "bad"} /><span className="capitalize">{a.name}</span><span className="text-dim">{ok ? "ready" : a.detail}</span></p>;
          })}
          {status && <p className="mt-1 text-dim">{status.running.length} of {status.max_concurrent_agents} slots in use</p>}
        </section>
        <section>
          <h2 className="mb-2">Estimated spend</h2>
          {usage.data && <p>${usage.data.month_to_date_usd.toFixed(2)} this month <span className="text-dim">of ${usage.data.budget_usd.toFixed(0)}</span></p>}
        </section>
        <section>
          <h2 className="mb-2">Recent contact</h2>
          {contact.map((c) => <p key={c.key} className="border-t border-line py-1.5 first-of-type:border-0"><span className="line-clamp-2">{c.text}</span><span className="text-xs text-dim">{when(c.at)}</span></p>)}
          {!contact.length && <p className="text-dim">No calls or texts yet.</p>}
        </section>
      </aside>
    </div>
  );
}

function phoneState(info?: ConfigInfo): { ok: boolean; text: string } {
  if (!info) return { ok: false, text: "Checking" };
  const { config, secrets, pin_set, simulated } = info;
  if (simulated) return { ok: false, text: "Simulated in development mode" };
  const missing = [
    !secrets.twilio_auth_token || !secrets.twilio_account_sid ? "Twilio credentials" : "", !config.twilio_number && "a Twilio number",
    !config.public_url && "a public address", !config.authorized_numbers.length && "your phone number", !pin_set && "a PIN",
    !secrets.openai_api_key && "an OpenAI key",
  ].filter(Boolean);
  if (missing.length) return { ok: false, text: `Not set up. Settings still needs ${missing.join(", ")}.` };
  return config.live_communication ? { ok: true, text: `Ready on ${config.twilio_number}` } : { ok: false, text: "Set up, but turned off in Settings" };
}
