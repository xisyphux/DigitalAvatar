//! The desktop shell only hosts the web UI; all session logic lives in the frontend (`src/lib`).

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("error while running DigitalAvatar");
}
