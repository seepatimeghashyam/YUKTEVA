//! Token-safe HTTP/SSE bridge between the WebView and the local runtime.
//!
//! The frontend never sees the per-launch bearer token or the raw loopback
//! socket. Every command here builds the authenticated request in Rust using
//! `RuntimeManager`'s token and forwards only JSON payloads / decoded SSE
//! frames to the WebView. The token is never logged, emitted, or written to
//! disk.
//!
//! Commands mirror the frozen v1 protocol (`docs/RUNTIME_PROTOCOL.md`):
//!
//! * JSON: conversations, messages, health, approvals, turn cancel
//! * SSE: `runtime_stream_start` / `runtime_stream_stop` run a background
//!   reader thread that emits `runtime-event` frames and `runtime-stream`
//!   lifecycle notices (`open`, `closed`, `error`) so the UI can reconnect
//!   after a runtime restart.

use std::collections::HashMap;
use std::io::{ErrorKind, Read, Write};
use std::net::{Shutdown, SocketAddr, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::Duration;

use base64::Engine as _;
use serde::Serialize;
use serde_json::Value;
use tauri::{AppHandle, Emitter, State};

use crate::runtime_process::RuntimeManager;

pub const EVENT_NAME: &str = "runtime-event";
pub const STREAM_EVENT_NAME: &str = "runtime-stream";

const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
const REQUEST_TIMEOUT: Duration = Duration::from_secs(15);
const HEALTH_TIMEOUT: Duration = Duration::from_secs(20);
const VOICE_STATUS_TIMEOUT: Duration = Duration::from_secs(15);
const VOICE_INSTALL_TIMEOUT: Duration = Duration::from_secs(15);
const VOICE_TRANSCRIBE_TIMEOUT: Duration = Duration::from_secs(90);
const VOICE_SPEAK_TIMEOUT: Duration = Duration::from_secs(120);
const SSE_IDLE_SLICE: Duration = Duration::from_millis(400);
const MAX_JSON_BODY: usize = 8 * 1024 * 1024;
const MAX_HEADER_BYTES: usize = 64 * 1024;
const MAX_SSE_FRAME: usize = 2 * 1024 * 1024;
/// 60 seconds of 16 kHz mono signed 16-bit PCM.
const MAX_VOICE_AUDIO_BYTES: usize = 60 * 16_000 * 2;
const MAX_VOICE_TEXT_CHARS: usize = 4_000;
const MAX_VOICE_WAV_BYTES: usize = 24 * 1024 * 1024;
/// Matches the legacy `/api/upload` cap (12 MiB decoded image bytes).
const MAX_ATTACHMENT_BYTES: usize = 12 * 1024 * 1024;
const ATTACHMENT_TIMEOUT: Duration = Duration::from_secs(30);
const STUDY_TIMEOUT: Duration = Duration::from_secs(60);
const MODEL_TIMEOUT: Duration = Duration::from_secs(60);

#[derive(Debug, Clone, Serialize)]
pub struct BridgeError {
  pub code: String,
  pub message: String,
  #[serde(skip_serializing_if = "Option::is_none")]
  pub details: Option<Value>,
}

impl BridgeError {
  pub fn new(code: &str, message: impl Into<String>) -> Self {
    Self {
      code: code.to_string(),
      message: message.into(),
      details: None,
    }
  }
}

impl std::fmt::Display for BridgeError {
  fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
    write!(f, "{}", self.message)
  }
}

impl std::error::Error for BridgeError {}

struct Target {
  port: u16,
  token: String,
}

impl std::fmt::Debug for Target {
  fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
    f.debug_struct("Target").field("port", &self.port).finish()
  }
}

struct StreamControl {
  conversation_id: String,
  stop: AtomicBool,
  socket: Mutex<Option<TcpStream>>,
}

impl StreamControl {
  fn new(conversation_id: &str) -> Self {
    Self {
      conversation_id: conversation_id.to_string(),
      stop: AtomicBool::new(false),
      socket: Mutex::new(None),
    }
  }

  fn request_stop(&self) {
    self.stop.store(true, Ordering::SeqCst);
    let socket = lock_or_recover(&self.socket).take();
    if let Some(socket) = socket {
      let _ = socket.shutdown(Shutdown::Both);
    }
  }
}

fn lock_or_recover<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
  match mutex.lock() {
    Ok(guard) => guard,
    Err(poisoned) => poisoned.into_inner(),
  }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct RuntimeEventPayload {
  stream_id: String,
  conversation_id: String,
  event: Value,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct RuntimeStreamPayload {
  stream_id: String,
  conversation_id: String,
  state: String,
  error: Option<String>,
}

pub struct RuntimeBridge {
  app: AppHandle,
  manager: Arc<RuntimeManager>,
  streams: Mutex<HashMap<String, Arc<StreamControl>>>,
}

impl RuntimeBridge {
  pub fn new(app: AppHandle, manager: Arc<RuntimeManager>) -> Self {
    Self {
      app,
      manager,
      streams: Mutex::new(HashMap::new()),
    }
  }

  fn target(&self) -> Result<Target, BridgeError> {
    let snapshot = self.manager.snapshot();
    if snapshot.status != "ready" {
      return Err(BridgeError::new(
        "runtime_unavailable",
        format!(
          "The local runtime is {}.",
          snapshot.status.replace('_', " ")
        ),
      ));
    }
    let Some(port) = snapshot.port else {
      return Err(BridgeError::new(
        "runtime_unavailable",
        "The local runtime did not report a port.",
      ));
    };
    Ok(Target {
      port,
      token: self.manager.token().to_string(),
    })
  }

  fn stop_stream(&self, stream_id: &str) {
    let control = lock_or_recover(&self.streams).remove(stream_id);
    if let Some(control) = control {
      control.request_stop();
    }
  }
}

// ---------------------------------------------------------------------------
// Validation / HTTP helpers
// ---------------------------------------------------------------------------

fn valid_id(value: &str) -> bool {
  let count = value.chars().count();
  if count == 0 || count > 128 {
    return false;
  }
  value
    .chars()
    .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ':' | '-'))
}

fn check_id(value: &str, field: &str) -> Result<(), BridgeError> {
  if valid_id(value) {
    Ok(())
  } else {
    Err(BridgeError::new(
      "invalid_request",
      format!("{field} is not a valid runtime id"),
    ))
  }
}

fn find_header_end(raw: &[u8]) -> Option<usize> {
  raw.windows(4).position(|window| window == b"\r\n\r\n")
}

fn find_sse_separator(buffer: &[u8]) -> Option<(usize, usize)> {
  let mut index = 0usize;
  while index + 1 < buffer.len() {
    if buffer[index] == b'\n' && buffer[index + 1] == b'\n' {
      return Some((index, 2));
    }
    if index + 3 < buffer.len() && &buffer[index..index + 4] == b"\r\n\r\n" {
      return Some((index, 4));
    }
    index += 1;
  }
  None
}

fn parse_status_line(head: &str) -> Result<u16, BridgeError> {
  let line = head.lines().next().unwrap_or("");
  let mut parts = line.split_whitespace();
  let version = parts.next().unwrap_or("");
  let code = parts.next().unwrap_or("");
  if !version.starts_with("HTTP/1.") {
    return Err(BridgeError::new(
      "invalid_response",
      "The local runtime returned a malformed response.",
    ));
  }
  code
    .parse::<u16>()
    .map_err(|_| BridgeError::new("invalid_response", "The local runtime returned no status code."))
}

fn header_value(head: &str, wanted: &str) -> Option<String> {
  for line in head.lines().skip(1) {
    let Some((name, value)) = line.split_once(':') else {
      continue;
    };
    if name.trim().eq_ignore_ascii_case(wanted) {
      return Some(value.trim().to_string());
    }
  }
  None
}

fn error_from_body(status: u16, body: &[u8]) -> BridgeError {
  if let Ok(parsed) = serde_json::from_slice::<Value>(body) {
    if let Some(error) = parsed.get("error") {
      let code = error
        .get("code")
        .and_then(Value::as_str)
        .unwrap_or("runtime_error");
      let message = error
        .get("message")
        .and_then(Value::as_str)
        .unwrap_or("The local runtime rejected the request.");
      return BridgeError {
        code: code.to_string(),
        message: message.to_string(),
        details: error.get("details").cloned(),
      };
    }
  }
  BridgeError::new(
    "runtime_error",
    format!("The local runtime returned HTTP {status}."),
  )
}

fn open_request_typed(
  target: &Target,
  method: &str,
  path: &str,
  body: Option<&[u8]>,
  content_type: Option<&str>,
  accept: &str,
  timeout: Duration,
) -> Result<(TcpStream, Vec<u8>, String), BridgeError> {
  let address = SocketAddr::from(([127, 0, 0, 1], target.port));
  let mut stream = TcpStream::connect_timeout(&address, CONNECT_TIMEOUT).map_err(|error| {
    BridgeError::new(
      "runtime_unavailable",
      format!("Could not connect to the local runtime: {error}"),
    )
  })?;
  let _ = stream.set_read_timeout(Some(timeout));
  let _ = stream.set_write_timeout(Some(timeout));
  let _ = stream.set_nodelay(true);

  let mut request = format!(
    "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nAuthorization: Bearer {}\r\nAccept: {accept}\r\nConnection: close\r\n",
    target.port, target.token
  );
  if let Some(bytes) = body {
    request.push_str(&format!(
      "Content-Type: {}\r\nContent-Length: {}\r\n",
      content_type.unwrap_or("application/json"),
      bytes.len()
    ));
  }
  request.push_str("\r\n");
  stream.write_all(request.as_bytes()).map_err(|error| {
    BridgeError::new(
      "runtime_unavailable",
      format!("Could not send the request to the local runtime: {error}"),
    )
  })?;
  if let Some(bytes) = body {
    stream.write_all(bytes).map_err(|error| {
      BridgeError::new(
        "runtime_unavailable",
        format!("Could not send the request body to the local runtime: {error}"),
      )
    })?;
  }
  let _ = stream.flush();

  let mut buffer: Vec<u8> = Vec::with_capacity(4096);
  let head_end = loop {
    if let Some(index) = find_header_end(&buffer) {
      break index;
    }
    if buffer.len() > MAX_HEADER_BYTES {
      return Err(BridgeError::new(
        "invalid_response",
        "The local runtime response headers were too large.",
      ));
    }
    let mut chunk = [0u8; 4096];
    match stream.read(&mut chunk) {
      Ok(0) => {
        return Err(BridgeError::new(
          "runtime_unavailable",
          "The local runtime closed the connection before replying.",
        ))
      }
      Ok(read) => buffer.extend_from_slice(&chunk[..read]),
      Err(error) if error.kind() == ErrorKind::Interrupted => continue,
      Err(error) => {
        return Err(BridgeError::new(
          "runtime_unavailable",
          format!("The request to the local runtime failed: {error}"),
        ))
      }
    }
  };
  let head = String::from_utf8_lossy(&buffer[..head_end]).to_string();
  let leftover = buffer[head_end + 4..].to_vec();
  Ok((stream, leftover, head))
}

fn open_request(
  target: &Target,
  method: &str,
  path: &str,
  body: Option<&[u8]>,
  timeout: Duration,
) -> Result<(TcpStream, Vec<u8>, String), BridgeError> {
  open_request_typed(
    target,
    method,
    path,
    body,
    Some("application/json"),
    "application/json, text/event-stream",
    timeout,
  )
}

fn read_response_body(
  mut stream: TcpStream,
  mut body: Vec<u8>,
  head: &str,
  max_bytes: usize,
) -> Result<Vec<u8>, BridgeError> {
  let content_length = header_value(head, "content-length").and_then(|value| value.parse::<usize>().ok());

  loop {
    if let Some(length) = content_length {
      if body.len() >= length {
        body.truncate(length);
        break;
      }
    }
    let mut chunk = [0u8; 8192];
    match stream.read(&mut chunk) {
      Ok(0) => break,
      Ok(read) => {
        body.extend_from_slice(&chunk[..read]);
        if body.len() > max_bytes {
          return Err(BridgeError::new(
            "invalid_response",
            "The local runtime response was too large.",
          ));
        }
      }
      Err(error) if error.kind() == ErrorKind::Interrupted => continue,
      Err(error) if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {
        if content_length.is_none() && !body.is_empty() {
          break;
        }
        return Err(BridgeError::new(
          "runtime_timeout",
          "The local runtime did not answer in time.",
        ));
      }
      Err(error) => {
        if content_length.is_none() {
          break;
        }
        return Err(BridgeError::new(
          "runtime_unavailable",
          format!("Reading the runtime response failed: {error}"),
        ));
      }
    }
  }
  Ok(body)
}

fn request_raw(
  target: &Target,
  method: &str,
  path: &str,
  body: Option<&[u8]>,
  content_type: Option<&str>,
  timeout: Duration,
  max_body: usize,
) -> Result<Vec<u8>, BridgeError> {
  let (stream, leftover, head) =
    open_request_typed(target, method, path, body, content_type, "application/json, audio/wav", timeout)?;
  let status = parse_status_line(&head)?;
  let body = read_response_body(stream, leftover, &head, max_body)?;
  if status >= 400 {
    return Err(error_from_body(status, &body));
  }
  Ok(body)
}

fn request_json(
  target: &Target,
  method: &str,
  path: &str,
  payload: Option<&Value>,
  timeout: Duration,
) -> Result<Value, BridgeError> {
  let body_bytes = match payload {
    Some(value) => Some(serde_json::to_vec(value).map_err(|error| {
      BridgeError::new("invalid_request", format!("Could not encode request: {error}"))
    })?),
    None => None,
  };
  let body = request_raw(
    target,
    method,
    path,
    body_bytes.as_deref(),
    Some("application/json"),
    timeout,
    MAX_JSON_BODY,
  )?;
  if body.is_empty() {
    return Ok(Value::Null);
  }
  serde_json::from_slice(&body).map_err(|error| {
    BridgeError::new(
      "invalid_response",
      format!("The local runtime returned invalid JSON: {error}"),
    )
  })
}

fn parse_sse_frame(frame: &str) -> Option<Value> {
  let mut data_lines: Vec<&str> = Vec::new();
  for raw in frame.lines() {
    let line = raw.trim_end_matches('\r');
    if line.is_empty() || line.starts_with(':') {
      continue;
    }
    if let Some(rest) = line.strip_prefix("data:") {
      data_lines.push(rest.strip_prefix(' ').unwrap_or(rest));
    }
  }
  if data_lines.is_empty() {
    return None;
  }
  let payload = data_lines.join("\n");
  serde_json::from_str::<Value>(&payload).ok()
}

async fn on_blocking<T, F>(job: F) -> Result<T, BridgeError>
where
  T: Send + 'static,
  F: FnOnce() -> Result<T, BridgeError> + Send + 'static,
{
  match tauri::async_runtime::spawn_blocking(job).await {
    Ok(result) => result,
    Err(error) => Err(BridgeError::new(
      "internal_error",
      format!("The runtime bridge task failed: {error}"),
    )),
  }
}

// ---------------------------------------------------------------------------
// JSON commands
// ---------------------------------------------------------------------------

#[tauri::command]
pub async fn runtime_health(state: State<'_, Arc<RuntimeBridge>>) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(&target, "GET", "/health", None, HEALTH_TIMEOUT)
  })
  .await
}

#[tauri::command]
pub async fn runtime_conversations_list(
  state: State<'_, Arc<RuntimeBridge>>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(&target, "GET", "/v1/conversations", None, REQUEST_TIMEOUT)
  })
  .await
}

#[tauri::command]
pub async fn runtime_conversation_create(
  state: State<'_, Arc<RuntimeBridge>>,
  title: String,
  agent: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    if agent != "parth" && agent != "nala" {
      return Err(BridgeError::new(
        "invalid_request",
        "agent must be 'parth' or 'nala'",
      ));
    }
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      "/v1/conversations",
      Some(&serde_json::json!({ "title": title, "agent": agent })),
      REQUEST_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_conversation_get(
  state: State<'_, Arc<RuntimeBridge>>,
  conversation_id: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    check_id(&conversation_id, "conversation_id")?;
    let target = bridge.target()?;
    request_json(
      &target,
      "GET",
      &format!("/v1/conversations/{conversation_id}"),
      None,
      REQUEST_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_conversation_rename(
  state: State<'_, Arc<RuntimeBridge>>,
  conversation_id: String,
  title: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    check_id(&conversation_id, "conversation_id")?;
    let target = bridge.target()?;
    request_json(
      &target,
      "PATCH",
      &format!("/v1/conversations/{conversation_id}"),
      Some(&serde_json::json!({ "title": title })),
      REQUEST_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_conversations_export(
  state: State<'_, Arc<RuntimeBridge>>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(
      &target,
      "GET",
      "/v1/conversations/export",
      None,
      REQUEST_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_conversations_import(
  state: State<'_, Arc<RuntimeBridge>>,
  bundle: Value,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      "/v1/conversations/import",
      Some(&bundle),
      REQUEST_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_conversation_delete(
  state: State<'_, Arc<RuntimeBridge>>,
  conversation_id: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    check_id(&conversation_id, "conversation_id")?;
    let target = bridge.target()?;
    request_json(
      &target,
      "DELETE",
      &format!("/v1/conversations/{conversation_id}"),
      None,
      REQUEST_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_messages_list(
  state: State<'_, Arc<RuntimeBridge>>,
  conversation_id: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    check_id(&conversation_id, "conversation_id")?;
    let target = bridge.target()?;
    request_json(
      &target,
      "GET",
      &format!("/v1/conversations/{conversation_id}/messages"),
      None,
      REQUEST_TIMEOUT,
    )
  })
  .await
}

fn normalize_send_attachments(raw: Option<Value>) -> Result<Option<Vec<Value>>, BridgeError> {
  let Some(value) = raw else {
    return Ok(None);
  };
  if value.is_null() {
    return Ok(None);
  }
  let items = value.as_array().ok_or_else(|| {
    BridgeError::new("invalid_request", "attachments must be a list")
  })?;
  if items.is_empty() {
    return Ok(None);
  }
  if items.len() > 1 {
    return Err(BridgeError::new(
      "invalid_request",
      "at most one image can be attached per message",
    ));
  }
  let mut normalized = Vec::with_capacity(items.len());
  for item in items {
    let object = item.as_object().ok_or_else(|| {
      BridgeError::new("invalid_request", "each attachment must be an object")
    })?;
    let id = object.get("id").and_then(Value::as_str).unwrap_or("");
    check_id(id, "attachments.id")?;
    let kind = object.get("kind").and_then(Value::as_str).unwrap_or("image");
    if kind != "image" {
      return Err(BridgeError::new(
        "invalid_request",
        "only image attachments are supported",
      ));
    }
    let name = object
      .get("name")
      .and_then(Value::as_str)
      .map(str::trim)
      .unwrap_or("");
    if name.is_empty() {
      return Err(BridgeError::new(
        "invalid_request",
        "attachment name must be a non-empty string",
      ));
    }
    let name: String = name.chars().take(200).collect();
    normalized.push(serde_json::json!({
      "id": id,
      "kind": "image",
      "name": name,
    }));
  }
  Ok(Some(normalized))
}

fn decode_attachment_data(encoded: &str) -> Result<Vec<u8>, BridgeError> {
  let trimmed = encoded.trim();
  let payload = if let Some(rest) = trimmed.strip_prefix("data:") {
    rest.split_once(',').map(|(_, data)| data).unwrap_or("")
  } else {
    trimmed
  };
  if payload.is_empty() {
    return Err(BridgeError::new(
      "invalid_request",
      "Image data must not be empty.",
    ));
  }
  let bytes = base64::engine::general_purpose::STANDARD
    .decode(payload)
    .map_err(|_| BridgeError::new("invalid_request", "Image data is not valid base64."))?;
  if bytes.is_empty() {
    return Err(BridgeError::new(
      "invalid_request",
      "Image data must not be empty.",
    ));
  }
  if bytes.len() > MAX_ATTACHMENT_BYTES {
    return Err(BridgeError::new(
      "invalid_request",
      "Image is too large (12 MiB maximum).",
    ));
  }
  Ok(bytes)
}

fn validate_attachment_name(name: &str) -> Result<String, BridgeError> {
  let trimmed = name.trim();
  if trimmed.is_empty() {
    return Err(BridgeError::new(
      "invalid_request",
      "Image name must not be empty.",
    ));
  }
  if trimmed.chars().count() > 255 {
    return Err(BridgeError::new(
      "invalid_request",
      "Image name must be at most 255 characters.",
    ));
  }
  Ok(trimmed.to_string())
}

fn attachment_mime(name: &str) -> &'static str {
  let lower = name.to_ascii_lowercase();
  if lower.ends_with(".png") {
    "image/png"
  } else if lower.ends_with(".jpg") || lower.ends_with(".jpeg") {
    "image/jpeg"
  } else if lower.ends_with(".webp") {
    "image/webp"
  } else if lower.ends_with(".gif") {
    "image/gif"
  } else if lower.ends_with(".bmp") {
    "image/bmp"
  } else {
    "application/octet-stream"
  }
}

#[tauri::command]
pub async fn runtime_message_send(
  state: State<'_, Arc<RuntimeBridge>>,
  conversation_id: String,
  text: String,
  user_message_id: String,
  assistant_message_id: String,
  attachments: Option<Value>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    check_id(&conversation_id, "conversation_id")?;
    check_id(&user_message_id, "user_message_id")?;
    check_id(&assistant_message_id, "assistant_message_id")?;
    let attachments = normalize_send_attachments(attachments)?;
    let mut payload = serde_json::json!({
      "text": text,
      "user_message_id": user_message_id,
      "assistant_message_id": assistant_message_id,
    });
    if let Some(attachments) = attachments {
      payload["attachments"] = Value::Array(attachments);
    }
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      &format!("/v1/conversations/{conversation_id}/messages"),
      Some(&payload),
      REQUEST_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_approval_resolve(
  state: State<'_, Arc<RuntimeBridge>>,
  approval_id: String,
  decision: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    check_id(&approval_id, "approval_id")?;
    if decision != "allow" && decision != "deny" {
      return Err(BridgeError::new(
        "invalid_request",
        "decision must be 'allow' or 'deny'",
      ));
    }
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      &format!("/v1/approvals/{approval_id}"),
      Some(&serde_json::json!({ "decision": decision })),
      REQUEST_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_turn_cancel(
  state: State<'_, Arc<RuntimeBridge>>,
  turn_id: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    check_id(&turn_id, "turn_id")?;
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      &format!("/v1/turns/{turn_id}/cancel"),
      None,
      REQUEST_TIMEOUT,
    )
  })
  .await
}

// ---------------------------------------------------------------------------
// Voice commands (additive: local sherpa-onnx STT/TTS through the runtime)
// ---------------------------------------------------------------------------

fn decode_voice_audio(encoded: &str) -> Result<Vec<u8>, BridgeError> {
  let trimmed = encoded.trim();
  if trimmed.is_empty() {
    return Err(BridgeError::new(
      "invalid_request",
      "Audio payload must not be empty.",
    ));
  }
  let audio = base64::engine::general_purpose::STANDARD
    .decode(trimmed)
    .map_err(|_| BridgeError::new("invalid_request", "Audio payload is not valid base64."))?;
  if audio.is_empty() {
    return Err(BridgeError::new(
      "invalid_request",
      "Audio payload must not be empty.",
    ));
  }
  if audio.len() > MAX_VOICE_AUDIO_BYTES {
    return Err(BridgeError::new(
      "invalid_request",
      "Audio payload is too large (60 seconds maximum).",
    ));
  }
  if audio.len() % 2 != 0 {
    return Err(BridgeError::new(
      "invalid_request",
      "Audio payload must be 16-bit PCM samples.",
    ));
  }
  Ok(audio)
}

fn validate_voice_text(text: &str) -> Result<&str, BridgeError> {
  let trimmed = text.trim();
  if trimmed.is_empty() {
    return Err(BridgeError::new(
      "invalid_request",
      "Text must not be empty.",
    ));
  }
  if trimmed.chars().count() > MAX_VOICE_TEXT_CHARS {
    return Err(BridgeError::new(
      "invalid_request",
      format!("Text must be at most {MAX_VOICE_TEXT_CHARS} characters."),
    ));
  }
  Ok(trimmed)
}

fn validate_voice_component(component: &str) -> Result<(), BridgeError> {
  if matches!(component, "stt" | "tts" | "all") {
    Ok(())
  } else {
    Err(BridgeError::new(
      "invalid_request",
      "component must be 'stt', 'tts' or 'all'",
    ))
  }
}

fn parse_json_body(body: &[u8]) -> Result<Value, BridgeError> {
  if body.is_empty() {
    return Ok(Value::Null);
  }
  serde_json::from_slice(body).map_err(|error| {
    BridgeError::new(
      "invalid_response",
      format!("The local runtime returned invalid JSON: {error}"),
    )
  })
}

#[tauri::command]
pub async fn runtime_voice_status(
  state: State<'_, Arc<RuntimeBridge>>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(&target, "GET", "/v1/voice/status", None, VOICE_STATUS_TIMEOUT)
  })
  .await
}

#[tauri::command]
pub async fn runtime_voice_transcribe(
  state: State<'_, Arc<RuntimeBridge>>,
  audio_base64: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let audio = decode_voice_audio(&audio_base64)?;
    let target = bridge.target()?;
    let body = request_raw(
      &target,
      "POST",
      "/v1/voice/transcribe",
      Some(&audio),
      Some("application/octet-stream"),
      VOICE_TRANSCRIBE_TIMEOUT,
      MAX_JSON_BODY,
    )?;
    parse_json_body(&body)
  })
  .await
}

#[tauri::command]
pub async fn runtime_voice_speak(
  state: State<'_, Arc<RuntimeBridge>>,
  text: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let trimmed = validate_voice_text(&text)?;
    let payload = serde_json::to_vec(&serde_json::json!({ "text": trimmed })).map_err(|error| {
      BridgeError::new("invalid_request", format!("Could not encode request: {error}"))
    })?;
    let target = bridge.target()?;
    let wav = request_raw(
      &target,
      "POST",
      "/v1/voice/speak",
      Some(&payload),
      Some("application/json"),
      VOICE_SPEAK_TIMEOUT,
      MAX_VOICE_WAV_BYTES,
    )?;
    if wav.is_empty() {
      return Err(BridgeError::new(
        "invalid_response",
        "The runtime returned no audio.",
      ));
    }
    Ok(serde_json::json!({
      "audioBase64": base64::engine::general_purpose::STANDARD.encode(&wav),
      "mime": "audio/wav",
      "bytes": wav.len(),
    }))
  })
  .await
}

#[tauri::command]
pub async fn runtime_voice_install(
  state: State<'_, Arc<RuntimeBridge>>,
  component: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    validate_voice_component(&component)?;
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      "/v1/voice/install",
      Some(&serde_json::json!({ "component": component })),
      VOICE_INSTALL_TIMEOUT,
    )
  })
  .await
}

// ---------------------------------------------------------------------------
// Legacy-parity commands (additive: attachments, study, models, settings)
// ---------------------------------------------------------------------------

#[tauri::command]
pub async fn runtime_attachment_upload(
  state: State<'_, Arc<RuntimeBridge>>,
  name: String,
  data: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let name = validate_attachment_name(&name)?;
    let bytes = decode_attachment_data(&data)?;
    let encoded = base64::engine::general_purpose::STANDARD.encode(&bytes);
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      "/v1/attachments",
      Some(&serde_json::json!({ "name": name, "data": encoded })),
      ATTACHMENT_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_attachment_get(
  state: State<'_, Arc<RuntimeBridge>>,
  attachment_id: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    check_id(&attachment_id, "attachment_id")?;
    let target = bridge.target()?;
    let blob = request_raw(
      &target,
      "GET",
      &format!("/v1/attachments/{attachment_id}"),
      None,
      None,
      REQUEST_TIMEOUT,
      MAX_ATTACHMENT_BYTES,
    )?;
    if blob.is_empty() {
      return Err(BridgeError::new(
        "invalid_response",
        "The runtime returned an empty attachment.",
      ));
    }
    Ok(serde_json::json!({
      "mime": attachment_mime(&attachment_id),
      "data": base64::engine::general_purpose::STANDARD.encode(&blob),
      "bytes": blob.len(),
    }))
  })
  .await
}

#[tauri::command]
pub async fn runtime_study_get(
  state: State<'_, Arc<RuntimeBridge>>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(&target, "GET", "/v1/study", None, STUDY_TIMEOUT)
  })
  .await
}

#[tauri::command]
pub async fn runtime_study_action(
  state: State<'_, Arc<RuntimeBridge>>,
  action: String,
  payload: Option<Value>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    if !matches!(
      action.as_str(),
      "start" | "open" | "next" | "review" | "checklist" | "grade" | "exam" | "off"
    ) {
      return Err(BridgeError::new("invalid_request", "Unknown study action."));
    }
    let payload = payload.unwrap_or_else(|| serde_json::json!({}));
    if !payload.is_object() {
      return Err(BridgeError::new(
        "invalid_request",
        "Study payload must be an object.",
      ));
    }
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      &format!("/v1/study/{action}"),
      Some(&payload),
      STUDY_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_models_list(
  state: State<'_, Arc<RuntimeBridge>>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(&target, "GET", "/v1/models", None, MODEL_TIMEOUT)
  })
  .await
}

#[tauri::command]
pub async fn runtime_model_set(
  state: State<'_, Arc<RuntimeBridge>>,
  model: String,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let model = model.trim();
    if model.is_empty() || model.chars().count() > 200 {
      return Err(BridgeError::new(
        "invalid_request",
        "model must be a non-empty string",
      ));
    }
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      "/v1/models/current",
      Some(&serde_json::json!({ "model": model })),
      MODEL_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_model_unload(
  state: State<'_, Arc<RuntimeBridge>>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      "/v1/models/unload",
      None,
      MODEL_TIMEOUT,
    )
  })
  .await
}

#[tauri::command]
pub async fn runtime_settings_get(
  state: State<'_, Arc<RuntimeBridge>>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let target = bridge.target()?;
    request_json(&target, "GET", "/v1/settings", None, REQUEST_TIMEOUT)
  })
  .await
}

#[tauri::command]
pub async fn runtime_settings_update(
  state: State<'_, Arc<RuntimeBridge>>,
  tools: Option<bool>,
  think: Option<bool>,
) -> Result<Value, BridgeError> {
  let bridge = Arc::clone(state.inner());
  on_blocking(move || {
    let mut payload = serde_json::Map::new();
    if let Some(tools) = tools {
      payload.insert("tools".to_string(), Value::Bool(tools));
    }
    if let Some(think) = think {
      payload.insert("think".to_string(), Value::Bool(think));
    }
    let target = bridge.target()?;
    request_json(
      &target,
      "POST",
      "/v1/settings",
      Some(&Value::Object(payload)),
      REQUEST_TIMEOUT,
    )
  })
  .await
}

// ---------------------------------------------------------------------------
// SSE stream commands
// ---------------------------------------------------------------------------

fn emit_stream_state(
  app: &AppHandle,
  stream_id: &str,
  conversation_id: &str,
  state: &str,
  error: Option<String>,
) {
  let _ = app.emit(
    STREAM_EVENT_NAME,
    RuntimeStreamPayload {
      stream_id: stream_id.to_string(),
      conversation_id: conversation_id.to_string(),
      state: state.to_string(),
      error,
    },
  );
}

fn run_sse_stream(
  bridge: Arc<RuntimeBridge>,
  target: Target,
  conversation_id: String,
  stream_id: String,
  after_event_id: Option<String>,
  control: Arc<StreamControl>,
) {
  let app = bridge.app.clone();
  let finish = |state: &str, error: Option<String>| {
    emit_stream_state(&app, &stream_id, &conversation_id, state, error);
    let mut streams = lock_or_recover(&bridge.streams);
    if let Some(existing) = streams.get(&stream_id) {
      if Arc::ptr_eq(existing, &control) {
        streams.remove(&stream_id);
      }
    }
  };

  let path = match after_event_id.as_deref() {
    Some(cursor) => format!("/v1/conversations/{conversation_id}/events?after_event_id={cursor}"),
    None => format!("/v1/conversations/{conversation_id}/events"),
  };
  let (mut stream, mut buffer, head) =
    match open_request(&target, "GET", &path, None, SSE_IDLE_SLICE) {
      Ok(parts) => parts,
      Err(error) => {
        if control.stop.load(Ordering::SeqCst) {
          finish("closed", None);
        } else {
          finish("error", Some(error.message));
        }
        return;
      }
    };

  if control.stop.load(Ordering::SeqCst) {
    let _ = stream.shutdown(Shutdown::Both);
    finish("closed", None);
    return;
  }

  let status = match parse_status_line(&head) {
    Ok(status) => status,
    Err(error) => {
      finish("error", Some(error.message));
      return;
    }
  };
  if status != 200 {
    // Error responses are small JSON bodies served with Content-Length.
    let mut body = buffer;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(1500)));
    let mut chunk = [0u8; 4096];
    while body.len() < MAX_HEADER_BYTES {
      match stream.read(&mut chunk) {
        Ok(0) => break,
        Ok(read) => body.extend_from_slice(&chunk[..read]),
        Err(_) => break,
      }
    }
    let error = error_from_body(status, &body);
    finish("error", Some(error.message));
    return;
  }

  if let Ok(clone) = stream.try_clone() {
    *lock_or_recover(&control.socket) = Some(clone);
  }
  emit_stream_state(&app, &stream_id, &conversation_id, "open", None);

  loop {
    // Drain every complete frame already buffered.
    loop {
      let Some((index, separator)) = find_sse_separator(&buffer) else {
        break;
      };
      let frame_bytes: Vec<u8> = buffer.drain(..index + separator).collect();
      let frame = String::from_utf8_lossy(&frame_bytes[..index]).to_string();
      if let Some(event) = parse_sse_frame(&frame) {
        let _ = app.emit(
          EVENT_NAME,
          RuntimeEventPayload {
            stream_id: stream_id.clone(),
            conversation_id: conversation_id.clone(),
            event,
          },
        );
      }
    }
    if control.stop.load(Ordering::SeqCst) {
      break;
    }
    if buffer.len() > MAX_SSE_FRAME {
      let _ = stream.shutdown(Shutdown::Both);
      finish("error", Some("The runtime event stream frame was too large.".to_string()));
      return;
    }
    let mut chunk = [0u8; 4096];
    match stream.read(&mut chunk) {
      Ok(0) => break,
      Ok(read) => buffer.extend_from_slice(&chunk[..read]),
      Err(error) if error.kind() == ErrorKind::Interrupted => continue,
      Err(error) if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {
        if control.stop.load(Ordering::SeqCst) {
          break;
        }
      }
      Err(error) => {
        if control.stop.load(Ordering::SeqCst) {
          break;
        }
        finish("error", Some(format!("The runtime event stream failed: {error}")));
        return;
      }
    }
  }

  finish("closed", None);
}

#[tauri::command]
pub async fn runtime_stream_start(
  state: State<'_, Arc<RuntimeBridge>>,
  conversation_id: String,
  stream_id: String,
  after_event_id: Option<String>,
) -> Result<(), BridgeError> {
  let bridge = Arc::clone(state.inner());
  check_id(&conversation_id, "conversation_id")?;
  if stream_id.is_empty() || stream_id.chars().count() > 128 {
    return Err(BridgeError::new("invalid_request", "stream_id is not valid"));
  }
  if let Some(cursor) = after_event_id.as_deref() {
    check_id(cursor, "after_event_id")?;
  }
  let target = bridge.target()?;

  // Replace any existing reader for this stream id or conversation before
  // starting a new one so switching conversations never leaves orphan readers.
  let replaced: Vec<Arc<StreamControl>> = {
    let mut streams = lock_or_recover(&bridge.streams);
    let mut removed = Vec::new();
    streams.retain(|_, control| {
      if control.conversation_id == conversation_id {
        removed.push(Arc::clone(control));
        false
      } else {
        true
      }
    });
    if let Some(previous) = streams.remove(&stream_id) {
      removed.push(previous);
    }
    streams.insert(stream_id.clone(), Arc::new(StreamControl::new(&conversation_id)));
    removed
  };
  for previous in replaced {
    previous.request_stop();
  }
  let control = match lock_or_recover(&bridge.streams).get(&stream_id) {
    Some(control) => Arc::clone(control),
    None => {
      return Err(BridgeError::new(
        "internal_error",
        "Could not register the runtime event reader.",
      ))
    }
  };

  let thread_bridge = Arc::clone(&bridge);
  let thread_stream_id = stream_id.clone();
  let spawned = thread::Builder::new()
    .name(format!("yukteva-sse-{}", stream_id.chars().take(16).collect::<String>()))
    .spawn(move || {
      run_sse_stream(
        thread_bridge,
        target,
        conversation_id,
        stream_id,
        after_event_id,
        control,
      );
    });
  if let Err(error) = spawned {
    let removed = lock_or_recover(&bridge.streams).remove(&thread_stream_id);
    if let Some(removed) = removed {
      removed.request_stop();
    }
    return Err(BridgeError::new(
      "internal_error",
      format!("Could not start the runtime event reader: {error}"),
    ));
  }
  Ok(())
}

#[tauri::command]
pub fn runtime_stream_stop(
  state: State<'_, Arc<RuntimeBridge>>,
  stream_id: String,
) -> Result<(), BridgeError> {
  state.stop_stream(&stream_id);
  Ok(())
}

#[cfg(test)]
mod tests {
  use super::*;

  #[test]
  fn validates_runtime_ids_conservatively() {
    assert!(valid_id("conv-abc123"));
    assert!(valid_id("turn-9f2c_1:2"));
    assert!(!valid_id(""));
    assert!(!valid_id("../../etc"));
    assert!(!valid_id("has space"));
    assert!(!valid_id(&"a".repeat(129)));
  }

  #[test]
  fn parses_sse_frames_and_skips_comments() {
    let event = parse_sse_frame(
      "id: conv-1:3\nevent: message.delta\ndata: {\"type\":\"message.delta\",\"data\":{\"text\":\"hi\"}}",
    )
    .expect("frame JSON");
    assert_eq!(event["type"], "message.delta");
    assert!(parse_sse_frame(": connected").is_none());
    assert!(parse_sse_frame(": ping").is_none());
  }

  #[test]
  fn finds_sse_separators() {
    assert_eq!(find_sse_separator(b"data: {}\n\nnext"), Some((8, 2)));
    assert_eq!(find_sse_separator(b"data: {}\r\n\r\nnext"), Some((8, 4)));
    assert_eq!(find_sse_separator(b"data: {}"), None);
  }

  #[test]
  fn maps_error_bodies_without_leaking_details() {
    let error = error_from_body(
      404,
      br#"{"error":{"code":"conversation_not_found","message":"Conversation 'x' was not found"}}"#,
    );
    assert_eq!(error.code, "conversation_not_found");
    assert_eq!(error.message, "Conversation 'x' was not found");
    let fallback = error_from_body(500, b"not json");
    assert_eq!(fallback.code, "runtime_error");
    assert!(fallback.message.contains("HTTP 500"));
  }

  #[test]
  fn error_serializes_with_code_and_message() {
    let value = serde_json::to_value(BridgeError::new("runtime_unavailable", "runtime is starting"))
      .expect("serialize");
    assert_eq!(value["code"], "runtime_unavailable");
    assert_eq!(value["message"], "runtime is starting");
    assert!(value.get("details").is_none());
  }

  #[test]
  fn validates_voice_audio_and_text_payloads() {
    assert_eq!(decode_voice_audio("aGVsbG8h").expect("audio"), b"hello!");
    assert_eq!(
      decode_voice_audio("not base64!!").expect_err("invalid").code,
      "invalid_request"
    );
    assert_eq!(
      decode_voice_audio("").expect_err("empty").code,
      "invalid_request"
    );
    // "abc" is 3 bytes: not a whole number of 16-bit samples.
    assert_eq!(
      decode_voice_audio("YWJj").expect_err("odd").code,
      "invalid_request"
    );
    let too_long = base64::engine::general_purpose::STANDARD.encode(vec![0u8; MAX_VOICE_AUDIO_BYTES + 2]);
    assert_eq!(
      decode_voice_audio(&too_long).expect_err("large").code,
      "invalid_request"
    );

    assert_eq!(validate_voice_text("  hello  ").expect("text"), "hello");
    assert_eq!(
      validate_voice_text("   ").expect_err("blank").code,
      "invalid_request"
    );
    let long_text = "a".repeat(MAX_VOICE_TEXT_CHARS + 1);
    assert_eq!(
      validate_voice_text(&long_text).expect_err("long").code,
      "invalid_request"
    );
    assert!(validate_voice_component("stt").is_ok());
    assert!(validate_voice_component("tts").is_ok());
    assert!(validate_voice_component("all").is_ok());
    assert!(validate_voice_component("video").is_err());
  }

  #[test]
  fn validates_attachment_payloads() {
    assert_eq!(decode_attachment_data("aGVsbG8h").expect("bytes"), b"hello!");
    assert_eq!(
      decode_attachment_data("data:image/png;base64,aGVsbG8h").expect("data url"),
      b"hello!"
    );
    assert_eq!(
      decode_attachment_data("not base64!!").expect_err("invalid").code,
      "invalid_request"
    );
    assert_eq!(
      decode_attachment_data("  ").expect_err("empty").code,
      "invalid_request"
    );
    assert_eq!(
      decode_attachment_data("data:image/png;base64,").expect_err("empty url").code,
      "invalid_request"
    );

    assert_eq!(validate_attachment_name(" photo.png ").expect("name"), "photo.png");
    assert_eq!(
      validate_attachment_name("   ").expect_err("blank").code,
      "invalid_request"
    );
    let long_name = "a".repeat(256);
    assert_eq!(
      validate_attachment_name(&long_name).expect_err("long").code,
      "invalid_request"
    );

    assert_eq!(attachment_mime("photo.PNG"), "image/png");
    assert_eq!(attachment_mime("photo.jpeg"), "image/jpeg");
    assert_eq!(attachment_mime("photo.webp"), "image/webp");
    assert_eq!(attachment_mime("photo.gif"), "image/gif");
    assert_eq!(attachment_mime("photo.bmp"), "image/bmp");
    assert_eq!(attachment_mime("photo.txt"), "application/octet-stream");
  }

  #[test]
  fn normalizes_send_attachments() {
    assert_eq!(normalize_send_attachments(None).expect("none"), None);
    assert_eq!(
      normalize_send_attachments(Some(Value::Null)).expect("null"),
      None
    );
    assert_eq!(
      normalize_send_attachments(Some(serde_json::json!([]))).expect("empty"),
      None
    );
    let normalized = normalize_send_attachments(Some(serde_json::json!([{
      "id": "20260101-abc-photo.png",
      "kind": "image",
      "name": " photo.png "
    }])))
    .expect("valid")
    .expect("list");
    assert_eq!(
      normalized,
      vec![serde_json::json!({
        "id": "20260101-abc-photo.png",
        "kind": "image",
        "name": "photo.png"
      })]
    );
    let two = serde_json::json!([
      {"id": "a.png", "kind": "image", "name": "a.png"},
      {"id": "b.png", "kind": "image", "name": "b.png"}
    ]);
    assert_eq!(
      normalize_send_attachments(Some(two)).expect_err("two").code,
      "invalid_request"
    );
    let bad_id = serde_json::json!([
      {"id": "../a.png", "kind": "image", "name": "a.png"}
    ]);
    assert_eq!(
      normalize_send_attachments(Some(bad_id)).expect_err("id").code,
      "invalid_request"
    );
    let bad_kind = serde_json::json!([
      {"id": "a.png", "kind": "file", "name": "a.png"}
    ]);
    assert_eq!(
      normalize_send_attachments(Some(bad_kind)).expect_err("kind").code,
      "invalid_request"
    );
    let bad_name = serde_json::json!([
      {"id": "a.png", "kind": "image", "name": "  "}
    ]);
    assert_eq!(
      normalize_send_attachments(Some(bad_name)).expect_err("name").code,
      "invalid_request"
    );
  }
}
