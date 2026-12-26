import { type ReactNode, useState } from "react";
import { api, type Config, type ConfigInfo, type Status, type Usage, useLive } from "../api";
import { Act, Field, Problem } from "../ui";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="grid gap-4 border-t border-line pt-5 md:grid-cols-[180px_minmax(0,1fr)]"><h2>{title}</h2><div className="space-y-4">{children}</div></section>;
}

function Secret({ name, label, set, reload }: { name: string; label: string; set: boolean; reload: () => Promise<void> }) {
  const [value, setValue] = useState("");
  return (
    <div className="flex items-end gap-2">
      <div className="flex-1"><Field label={label}><input className="field" type="password" autoComplete="off" value={value} placeholder={set ? "Saved on the server" : "Not set"} onChange={(e) => setValue(e.target.value)} /></Field></div>
      <Act disabled={!value.trim()} run={async () => { await api("PUT", `/secrets/${name}`, { value }); setValue(""); await reload(); }}>{set ? "Replace" : "Save"}</Act>
    </div>
  );
}

export default function Settings({ status, reload: reloadStatus, disconnect }: { status?: Status; reload: () => Promise<void>; disconnect: () => Promise<void> }) {
  const { data, error, reload } = useLive<ConfigInfo>("/config", () => false, 5_000);
  const usage = useLive<Usage>("/usage", () => false, 60_000);
  // Only what the user changed here. Everything else follows the server, which others can change too.
  const [edits, setEdits] = useState<Partial<Config>>({});
  const [typedNumbers, setNumbers] = useState<string>();
  const [pin, setPin] = useState("");
  const [saved, setSaved] = useState(false);
  if (!data) return <Problem>{error}</Problem>;
  const form = { ...data.config, ...edits };
  const numbers = typedNumbers ?? data.config.authorized_numbers.join(", ");
  const set = <K extends keyof Config>(k: K, v: Config[K]) => { setSaved(false); setEdits((old) => ({ ...old, [k]: v })); };
  const text = (k: "public_url" | "twilio_number" | "realtime_model" | "voice" | "sms_model" | "timezone", placeholder = "") => <input className="field" value={form[k] ?? ""} placeholder={placeholder} onChange={(e) => set(k, (e.target.value || (["twilio_number", "sms_model"].includes(k) ? null : "")) as never)} />;
  const number = (k: "call_retries" | "max_call_minutes" | "monthly_budget_usd" | "transcript_days") => <input className="field" type="number" min={0} value={form[k]} onChange={(e) => set(k, Number(e.target.value))} />;
  const clock = (k: "quiet_start" | "quiet_end" | "digest_time") => <input className="field" type="time" value={form[k] ?? ""} onChange={(e) => set(k, (e.target.value || null) as never)} />;
  const save = async () => {
    const latest = await api<ConfigInfo>("GET", "/config");
    const listed = typedNumbers === undefined ? {} : { authorized_numbers: typedNumbers.split(",").map((n) => n.trim()).filter(Boolean) };
    await api("PUT", "/config", { ...latest.config, ...edits, ...listed });
    await reload();
    setEdits({});
    setNumbers(undefined);
    setSaved(true);
  };
  return (
    <div className="max-w-3xl space-y-6">
      <h1>Settings</h1>
      <Section title="Phone">
        <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={form.live_communication} onChange={(e) => set("live_communication", e.target.checked)} /><span>Allow real calls and texts<span className="block text-sm text-dim">Twilio and OpenAI bill you for these. While this is off, nothing is dialed or sent.</span></span></label>
        <Field label="Your phone numbers" hint="Only these can reach CallLLM. It calls and texts the first one. Separate with commas."><input className="field" value={numbers} placeholder="+1 202 555 0123" onChange={(e) => { setSaved(false); setNumbers(e.target.value); }} /></Field>
        <div className="grid grid-cols-2 gap-3"><Field label="Twilio number">{text("twilio_number", "+1 202 555 0199")}</Field><Field label="Public address" hint="From Tailscale Funnel.">{text("public_url", "https://box.example.ts.net:8443")}</Field></div>
        <div className="grid grid-cols-4 gap-3"><Field label="Quiet from">{clock("quiet_start")}</Field><Field label="Until">{clock("quiet_end")}</Field><Field label="Daily digest at">{clock("digest_time")}</Field><Field label="Call retries">{number("call_retries")}</Field></div>
        <Field label="Time zone">{text("timezone")}</Field>
      </Section>
      <Section title="Voice">
        <div className="grid grid-cols-2 gap-3"><Field label="Realtime model">{text("realtime_model")}</Field><Field label="Voice">{text("voice")}</Field><Field label="Longest call, in minutes">{number("max_call_minutes")}</Field><Field label="Model for texts" hint="Blank uses simple commands only.">{text("sms_model")}</Field></div>
      </Section>
      <Section title="Budget and privacy">
        <div className="grid grid-cols-2 gap-3"><Field label="Monthly limit, in dollars" hint={usage.data && `About $${usage.data.month_to_date_usd.toFixed(2)} used, plus $${usage.data.phone_number_monthly_usd.toFixed(2)} for the number. ${usage.data.note}`}>{number("monthly_budget_usd")}</Field><Field label="Keep history for, in days">{number("transcript_days")}</Field></div>
        <label className="flex items-center gap-2"><input type="checkbox" checked={form.store_transcripts} onChange={(e) => set("store_transcripts", e.target.checked)} />Save what CallLLM says on calls</label>
      </Section>
      <div className="flex items-center gap-3"><Act kind="btn-main" run={save}>Save changes</Act>{saved && <span role="status" className="text-sm text-good">Saved</span>}</div>
      <Section title="PIN">
        <div className="flex items-end gap-2"><div className="flex-1"><Field label="Phone PIN" hint="6 to 12 digits. CallLLM asks for it on every call."><input className="field" type="password" inputMode="numeric" autoComplete="off" value={pin} placeholder={data.pin_set ? "Set" : "Not set"} onChange={(e) => setPin(e.target.value)} /></Field></div><Act disabled={!pin} run={async () => { await api("PUT", "/pin", { pin }); setPin(""); await reload(); }}>{data.pin_set ? "Change PIN" : "Set PIN"}</Act></div>
      </Section>
      <Section title="Credentials">
        <p className="text-sm text-dim">Stored on the server. They can be replaced here but never read back.</p>
        <Secret name="twilio_account_sid" label="Twilio account SID" set={!!data.secrets.twilio_account_sid} reload={reload} />
        <Secret name="twilio_auth_token" label="Twilio auth token" set={!!data.secrets.twilio_auth_token} reload={reload} />
        <Secret name="openai_api_key" label="OpenAI API key" set={!!data.secrets.openai_api_key} reload={reload} />
      </Section>
      <Section title="Server">
        {status && <Field label="Agents running at once"><select className="field" value={status.max_concurrent_agents} onChange={async (e) => { await api("PUT", "/limits", { max_concurrent_agents: Number(e.target.value) }); await reloadStatus(); }}>{[1, 2, 3, 4, 5, 6, 7, 8].map((n) => <option key={n}>{n}</option>)}</select></Field>}
        <Act kind="btn-bad" confirm="Forget this server?" run={disconnect}>Disconnect</Act>
      </Section>
    </div>
  );
}
