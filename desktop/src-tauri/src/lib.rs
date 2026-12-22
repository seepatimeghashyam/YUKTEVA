use std::sync::Arc;
use tauri::webview::{PermissionKind, PermissionResponse};
use tauri::{Manager, RunEvent};

#[cfg(not(target_os = "android"))]
use tauri_plugin_window_state::{StateFlags, WindowExt};

#[cfg(not(target_os = "android"))]
mod backend;
mod runtime_bridge;
mod runtime_process;

#[tauri::command]
fn check_pending_import(_app: tauri::AppHandle) -> Option<String> {
  None
}

pub fn run() {
  // WebView2 denies media capture unless the shell grants it. Only the
  // microphone (used by local speech-to-text capture) is allowed here; every
  // other permission keeps the platform default.
  let builder = tauri::Builder::default().on_permission_request(|_webview, kind| match kind {
    PermissionKind::Microphone => PermissionResponse::Allow,
    _ => PermissionResponse::Default,
  });

  let builder = builder;

  #[cfg(not(target_os = "android"))]
  let builder = builder
    .plugin(
      tauri_plugin_window_state::Builder::default()
        .with_state_flags(StateFlags::SIZE)
        .skip_initial_state("main")
        .build(),
    )
    .manage(Arc::new(backend::AppState::default()))
    .invoke_handler(tauri::generate_handler![
      check_pending_import,
      backend::conversations_list,
      backend::conversation_create,
      backend::message_send,
      backend::tool_call_result,
      backend::approval_resolve,
      backend::secrets_get,
      backend::secrets_set,
      runtime_process::runtime_status,
      runtime_process::runtime_restart,
      runtime_bridge::runtime_health,
      runtime_bridge::runtime_conversations_list,
      runtime_bridge::runtime_conversation_create,
      runtime_bridge::runtime_conversation_rename,
      runtime_bridge::runtime_conversations_export,
      runtime_bridge::runtime_conversations_import,
      runtime_bridge::runtime_conversation_get,
      runtime_bridge::runtime_conversation_delete,
      runtime_bridge::runtime_messages_list,
      runtime_bridge::runtime_message_send,
      runtime_bridge::runtime_approval_resolve,
      runtime_bridge::runtime_turn_cancel,
      runtime_bridge::runtime_stream_start,
      runtime_bridge::runtime_stream_stop,
      runtime_bridge::runtime_voice_status,
      runtime_bridge::runtime_voice_transcribe,
      runtime_bridge::runtime_voice_speak,
      runtime_bridge::runtime_voice_install,
      runtime_bridge::runtime_attachment_upload,
      runtime_bridge::runtime_attachment_get,
      runtime_bridge::runtime_study_get,
      runtime_bridge::runtime_study_action,
      runtime_bridge::runtime_models_list,
      runtime_bridge::runtime_model_set,
      runtime_bridge::runtime_model_unload,
      runtime_bridge::runtime_settings_get,
      runtime_bridge::runtime_settings_update,
    ]);

  builder
    .setup(|app| {
      if cfg!(debug_assertions) {
        app.handle().plugin(
          tauri_plugin_log::Builder::default()
            .level(log::LevelFilter::Info)
            .build(),
        )?;
      }

      #[cfg(not(target_os = "android"))]
      {
        // Register the runtime manager before the window appears so commands
        // and events are always available, but do not spawn the sidecar until
        // the first paint has been presented.
        let runtime = Arc::new(runtime_process::RuntimeManager::new(app.handle().clone()));
        app.manage(runtime.clone());
        app.manage(Arc::new(runtime_bridge::RuntimeBridge::new(
          app.handle().clone(),
          runtime.clone(),
        )));

        let window = app
          .get_webview_window("main")
          .ok_or_else(|| {
            std::io::Error::new(std::io::ErrorKind::NotFound, "main window not found")
          })?;
        if let Err(error) = window.restore_state(StateFlags::SIZE) {
          log::warn!("failed to restore main window size: {error}");
        }

        // A restored or default size can be larger than the usable screen on
        // scaled displays (for example 125% scaling on a 1536x960 panel).
        // Clamp the outer size to the monitor before centering and showing.
        if let Some(monitor) = window.current_monitor().ok().flatten() {
          let scale = monitor.scale_factor();
          let available_w = monitor.size().width as f64 / scale;
          let available_h = monitor.size().height as f64 / scale;
          let max_w = (available_w - 64.0).max(900.0);
          let max_h = (available_h - 96.0).max(600.0);

          let outer = window.outer_size().ok();
          let scale_now = window.scale_factor().unwrap_or(scale);
          let current_w = outer.map(|s| s.width as f64 / scale_now).unwrap_or(1200.0);
          let current_h = outer.map(|s| s.height as f64 / scale_now).unwrap_or(760.0);

          if current_w > max_w || current_h > max_h {
            let target_w = current_w.min(max_w);
            let target_h = current_h.min(max_h);
            if let Err(error) =
              window.set_size(tauri::LogicalSize::new(target_w, target_h))
            {
              log::warn!("failed to clamp main window size: {error}");
            }
            // Give the window manager a moment to apply the new size.
            std::thread::sleep(std::time::Duration::from_millis(30));
          }
        }

        if let Err(error) = window.center() {
          log::warn!("failed to center main window: {error}");
        }
        window.show()?;

        // Spawn the bundled runtime only after the window is visible so first
        // paint never waits on Python startup. The supervisor emits
        // `runtime-status` events and restarts the sidecar if it exits.
        runtime.start();
      }

      Ok(())
    })
    .build(tauri::generate_context!())
    .expect("error while building tauri application")
    .run(|app_handle, event| {
      if let RunEvent::Exit = event {
        if let Some(runtime) =
          app_handle.try_state::<Arc<runtime_process::RuntimeManager>>()
        {
          runtime.shutdown();
        }
      }
    });
}
