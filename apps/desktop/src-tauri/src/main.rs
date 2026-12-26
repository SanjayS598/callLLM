#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use keyring::{Entry, Error};

fn entry() -> Result<Entry, String> {
    Entry::new("app.callllm.desktop", "server-token").map_err(|e| e.to_string())
}

#[tauri::command(async)]
fn load_token() -> Result<Option<String>, String> {
    match entry()?.get_password() {
        Ok(token) => Ok(Some(token)),
        Err(Error::NoEntry) => Ok(None),
        Err(e) => Err(e.to_string()),
    }
}

#[tauri::command(async)]
fn save_token(token: Option<String>) -> Result<(), String> {
    let entry = entry()?;
    match token {
        Some(token) => entry.set_password(&token).map_err(|e| e.to_string()),
        None => match entry.delete_credential() {
            Ok(()) | Err(Error::NoEntry) => Ok(()),
            Err(e) => Err(e.to_string()),
        },
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .invoke_handler(tauri::generate_handler![load_token, save_token])
        .run(tauri::generate_context!())
        .expect("could not start CallLLM");
}
