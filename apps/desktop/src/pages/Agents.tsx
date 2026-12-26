import { type Agent, useLive } from "../api";
import { Act, Lamp, Problem } from "../ui";

const NAMES: Record<string, string> = { claude: "Claude Code", codex: "Codex", fake: "Fake agent" };

export default function Agents() {
  const { data, error, reload } = useLive<Agent[]>("/agents", () => false, 120_000);
  return (
    <div className="max-w-3xl">
      <div className="mb-3 flex items-center justify-between"><h1>Agents</h1><Act run={reload}>Check again</Act></div>
      <p className="mb-4 max-w-[70ch] text-sm text-dim">These are the agents installed on the server, using the accounts signed in there. Choose a default agent for each project under Workspaces.</p>
      <Problem>{error}</Problem>
      {!data && !error && <p className="text-sm text-dim">Checking the installed agents</p>}
      {data?.map((a) => {
        const ok = a.installed && a.authenticated !== false;
        return (
          <div key={a.name} className="grid grid-cols-[1fr_auto] gap-4 border-t border-line py-3">
            <div><p className="font-medium">{NAMES[a.name] ?? a.name}</p><p className="text-sm text-dim">{a.version ?? "Not installed"}{a.capabilities.length > 0 && `. Supports ${a.capabilities.join(", ")}.`}</p>{a.detail && <p className={`text-sm ${ok ? "text-dim" : "text-bad"}`}>{a.detail}</p>}</div>
            <p className="flex items-center gap-2 text-sm"><Lamp color={ok ? "good" : "bad"} />{!a.installed ? "Missing" : a.authenticated === false ? "Signed out" : a.authenticated === null ? "Installed" : "Ready"}</p>
          </div>
        );
      })}
    </div>
  );
}
