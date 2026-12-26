import { useEffect, useState } from "react";
import { api, useLive, type Workspace } from "../api";
import { Act, AUTONOMY, Dialog, Empty, Field, NOTIFY, Pick, Problem } from "../ui";

export default function Workspaces() {
  const { data, error, reload } = useLive<Workspace[]>("/workspaces", () => false);
  const [editing, setEditing] = useState<Workspace | "new">();
  const close = () => { setEditing(undefined); void reload(); };
  return (
    <div className="max-w-4xl">
      <div className="mb-3 flex items-center justify-between"><h1>Workspaces</h1><button type="button" className="btn btn-main" onClick={() => setEditing("new")}>Add workspace</button></div>
      <Problem>{error}</Problem>
      {data?.map((w) => <Row key={w.id} ws={w} edit={() => setEditing(w)} />)}
      {data && !data.length && <Empty>No projects are registered. Add a folder from the server so agents have somewhere to work.</Empty>}
      {editing && <Editor ws={editing === "new" ? undefined : editing} onClose={close} />}
    </div>
  );
}

function Row({ ws, edit }: { ws: Workspace; edit: () => void }) {
  const git = useLive<{ branch: string | null; changes: string[] }>(ws.is_git ? `/workspaces/${ws.id}/git` : null, () => false, 60_000);
  const checks = ws.lint_commands.length + ws.test_commands.length + ws.build_commands.length;
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-4 border-t border-line py-3">
      <div className="min-w-0">
        <p className="font-medium">{ws.name}{!!ws.aliases.length && <span className="font-normal text-dim"> also “{ws.aliases.join("”, “")}”</span>}</p>
        <p className="truncate text-sm text-dim">{ws.path}</p>
        <p className="text-sm text-dim">
          <span className="capitalize">{ws.preferred_agent}</span>, {AUTONOMY[ws.autonomy as keyof typeof AUTONOMY].split(":")[0]!.toLowerCase()} mode.{" "}
          {ws.is_git ? git.data && `On ${git.data.branch}, ${git.data.changes.length} uncommitted.` : "Not a Git repository."}{" "}
          {!checks && <span className="text-bad">No checks set, so results can't be verified.</span>}
        </p>
      </div>
      <button type="button" className="btn" onClick={edit}>Edit</button>
    </div>
  );
}

const lines = (s: string) => s.split("\n").map((l) => l.trim()).filter(Boolean);
const LISTS = ["test_commands", "lint_commands", "build_commands", "setup_commands"] as const;

function Editor({ ws, onClose }: { ws?: Workspace; onClose: () => void }) {
  const [path, setPath] = useState(ws?.path ?? "");
  const [form, setForm] = useState({
    name: ws?.name ?? "", aliases: ws?.aliases.join(", ") ?? "", preferred_agent: ws?.preferred_agent ?? "claude", preferred_model: ws?.preferred_model ?? "",
    default_branch: ws?.default_branch ?? "", autonomy: ws?.autonomy ?? "developer", notification: ws?.notification ?? "desktop", instructions: ws?.instructions ?? "",
    test_commands: ws?.test_commands.join("\n") ?? "", lint_commands: ws?.lint_commands.join("\n") ?? "", build_commands: ws?.build_commands.join("\n") ?? "", setup_commands: ws?.setup_commands.join("\n") ?? "",
  });
  const [inPlace, setInPlace] = useState(ws?.allow_non_git ?? false);
  const set = (k: keyof typeof form) => (v: string) => setForm((f) => ({ ...f, [k]: v }));
  const save = async () => {
    const body = {
      ...form, aliases: form.aliases.split(",").map((s) => s.trim()).filter(Boolean), preferred_model: form.preferred_model || null, default_branch: form.default_branch || null,
      allow_non_git: inPlace, ...Object.fromEntries(LISTS.map((k) => [k, lines(form[k])])),
    };
    await (ws ? api("PATCH", `/workspaces/${ws.id}`, body) : api("POST", "/workspaces", { ...body, path }));
    onClose();
  };
  if (!path) return <Dialog title="Choose a folder on the server" onClose={onClose}><Browser onPick={(p) => { setPath(p); set("name")(p.split("/").pop() ?? ""); }} /></Dialog>;
  const input = (k: keyof typeof form, placeholder = "") => <input className="field" value={form[k]} placeholder={placeholder} onChange={(e) => set(k)(e.target.value)} />;
  const area = (k: keyof typeof form, placeholder = "") => <textarea className="field" rows={2} value={form[k]} placeholder={placeholder} onChange={(e) => set(k)(e.target.value)} />;
  return (
    <Dialog title={ws ? `Edit ${ws.name}` : "Add workspace"} onClose={onClose}>
      <div className="grid gap-4">
        <p className="text-sm break-all text-dim">{path}</p>
        <div className="grid grid-cols-2 gap-3"><Field label="Name">{input("name")}</Field><Field label="What you call it aloud" hint="Separate with commas.">{input("aliases", "marketplace, the store")}</Field></div>
        <div className="grid grid-cols-3 gap-3">
          <Field label="Agent"><Pick value={form.preferred_agent} onChange={set("preferred_agent")} options={{ claude: "Claude Code", codex: "Codex", ...(form.preferred_agent === "fake" && { fake: "Fake (development)" }) }} /></Field>
          <Field label="Model">{input("preferred_model", "Agent default")}</Field>
          <Field label="Start branches from">{input("default_branch", "Detected")}</Field>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Autonomy"><Pick value={form.autonomy} onChange={set("autonomy")} options={AUTONOMY} /></Field>
          <Field label="Tell me by"><Pick value={form.notification} onChange={set("notification")} options={NOTIFY} /></Field>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Test commands" hint="One per line. These decide whether work counts as complete.">{area("test_commands", "npm test")}</Field>
          <Field label="Build commands">{area("build_commands", "npm run build")}</Field>
          <Field label="Lint commands">{area("lint_commands")}</Field>
          <Field label="Setup commands" hint="Run once in each new checkout.">{area("setup_commands", "npm ci")}</Field>
        </div>
        <Field label="Instructions for agents">{area("instructions")}</Field>
        {(!ws || !ws.is_git) && <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={inPlace} onChange={(e) => setInPlace(e.target.checked)} />If this folder is not a Git repository, let agents edit it directly. Their changes can't be isolated or undone.</label>}
        <div className="flex justify-between">
          <Act kind="btn-main" disabled={!form.name.trim()} run={save}>{ws ? "Save changes" : "Add workspace"}</Act>
          {ws && <Act kind="btn-bad" confirm="Remove it? Files stay." run={async () => { await api("DELETE", `/workspaces/${ws.id}`); onClose(); }}>Remove</Act>}
        </div>
      </div>
    </Dialog>
  );
}

function Browser({ onPick }: { onPick: (path: string) => void }) {
  const [at, setAt] = useState<string | null>(null);
  const [data, setData] = useState<{ path: string | null; directories: string[] }>();
  const [error, setError] = useState("");
  useEffect(() => { setError(""); api<typeof data>("GET", `/directories${at ? `?path=${encodeURIComponent(at)}` : ""}`).then(setData, (e: Error) => setError(e.message)); }, [at]);
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 text-sm"><button type="button" className="btn" disabled={!at} onClick={() => setAt(null)}>Start over</button><span className="truncate text-dim">{at ?? "Allowed locations"}</span></div>
      <Problem>{error}</Problem>
      <ul className="max-h-80 overflow-auto border-y border-line">
        {data?.directories.map((d) => <li key={d} className="flex items-center justify-between gap-3 py-1"><button type="button" className="truncate py-0.5 text-left hover:underline" onClick={() => setAt(d)}>{at ? d.split("/").pop() : d}</button>{at && <button type="button" className="btn" onClick={() => onPick(d)}>Use this folder</button>}</li>)}
        {data && !data.directories.length && <li className="py-3 text-sm text-dim">No folders in here.</li>}
      </ul>
    </div>
  );
}
