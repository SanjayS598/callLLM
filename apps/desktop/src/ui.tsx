import { type ReactNode, useEffect, useRef, useState } from "react";
import type { TaskState } from "./api";
import { FILL, LABEL, stages, TEXT, tone } from "./format";

export function Lamp({ color, pulse }: { color: keyof typeof FILL; pulse?: boolean }) {
  return <span aria-hidden className={`inline-block size-2 shrink-0 rounded-full ${FILL[color]} ${pulse ? "animate-pulse" : ""}`} />;
}

export function StateTag({ state }: { state: TaskState }) {
  const color = tone(state);
  return (
    <span className={`inline-flex items-center gap-2 text-sm whitespace-nowrap ${TEXT[color]}`}>
      <Lamp color={color} pulse={color === "lamp"} />
      {LABEL[state]}
    </span>
  );
}

export function StageLine({ state }: { state: TaskState }) {
  const list = stages(state);
  if (!list.length) return null;
  return (
    <ol className="flex text-xs" aria-label="Stages reached">
      {list.map((s, i) => (
        <li key={s.name} aria-current={s.status === "now" ? "step" : undefined} className={`flex-1 ${s.status === "ahead" ? "text-dim" : ""}`}>
          <div className="mb-1.5 flex items-center">
            <span className={`size-2.5 rounded-full border-2 ${s.status === "ahead" ? "border-line" : s.status === "now" ? `border-transparent ${FILL[tone(state)]}` : "border-ink bg-ink"}`} />
            {i < list.length - 1 && <span className={`h-0.5 flex-1 ${s.status === "done" ? "bg-ink" : "bg-line"}`} />}
          </div>
          {s.name}
        </li>
      ))}
    </ol>
  );
}

export function Problem({ children }: { children: ReactNode }) {
  return children ? <p role="alert" className="text-sm text-bad">{children}</p> : null;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-6 text-sm text-dim">{children}</p>;
}

/** A button that runs async work, blocks double clicks, and shows what went wrong. */
export function Act({ run, children, kind = "", confirm, disabled }: { run: () => Promise<unknown>; children: ReactNode; kind?: string; confirm?: string; disabled?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [asking, setAsking] = useState(false);
  const go = async () => {
    setAsking(false);
    setBusy(true);
    setError("");
    try {
      await run();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <button type="button" className={`btn ${kind}`} disabled={busy || disabled} onClick={() => (confirm && !asking ? setAsking(true) : go())}>
        {asking ? confirm : children}
      </button>
      {asking && <button type="button" className="btn" onClick={() => setAsking(false)}>Keep</button>}
      <Problem>{error}</Problem>
    </span>
  );
}

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-sm font-medium">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-dim">{hint}</span>}
    </label>
  );
}

export function Pick({ value, onChange, options }: { value: string; onChange: (v: string) => void; options: Record<string, string> }) {
  return (
    <select className="field" value={value} onChange={(e) => onChange(e.target.value)}>
      {Object.entries(options).map(([v, text]) => <option key={v} value={v}>{text}</option>)}
    </select>
  );
}

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => ref.current?.showModal(), []);
  return (
    <dialog ref={ref} onClose={onClose} className="m-auto w-[min(680px,92vw)] rounded-lg border border-line bg-panel p-5 text-ink backdrop:bg-black/60">
      <div className="mb-4 flex items-center justify-between">
        <h2>{title}</h2>
        <button type="button" className="btn" onClick={() => ref.current?.close()}>Close</button>
      </div>
      {children}
    </dialog>
  );
}

export const AUTONOMY = { read_only: "Read only", developer: "Developer: edit and verify once", autonomous: "Autonomous: fix, retry, commit", extended: "Extended: autonomous, plus approved pushes" };
export const NOTIFY = { desktop: "Desktop only", call: "Phone call", sms: "Text message", both: "Call and text", failures: "Text, only for problems", digest: "Daily digest", none: "Nothing" };
