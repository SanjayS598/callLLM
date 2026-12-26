import { invoke, isTauri } from "@tauri-apps/api/core";
import { isPermissionGranted, requestPermission, sendNotification } from "@tauri-apps/plugin-notification";
import type { Server } from "./api";

/** The token lives in the system keychain. A plain browser, used in development, keeps it for the session only. */
export async function loadServer(): Promise<Server | null> {
  const url = localStorage.getItem("server");
  if (!url) return null;
  const token = isTauri() ? await invoke<string | null>("load_token") : sessionStorage.getItem("token");
  return token ? { url, token } : null;
}

export async function saveServer(server: Server | null) {
  if (isTauri()) await invoke("save_token", { token: server?.token ?? null });
  else if (server) sessionStorage.setItem("token", server.token);
  else sessionStorage.removeItem("token");
  if (server) localStorage.setItem("server", server.url);
  else localStorage.removeItem("server");
}

export async function notify(title: string, body: string) {
  if (!isTauri()) return;
  if ((await isPermissionGranted()) || (await requestPermission()) === "granted") sendNotification({ title, body });
}
