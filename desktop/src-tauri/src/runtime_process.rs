//! Lifecycle management for the bundled YUKTEVA runtime sidecar.
//!
//! The runtime is a loopback HTTP/SSE process (see `docs/RUNTIME_PROTOCOL.md`).
//! This module:
//!
//! * resolves the bundled executable (or, in debug builds only, a Python
//!   fallback from the repo);
//! * spawns it hidden with a per-launch bearer token in the environment and a
//!   journal path under the app's local data directory;
//! * waits for the `YUKTEVA_RUNTIME_READY` handshake line and verifies
//!   `GET /health` before reporting `ready`;
//! * watches the process and its health, restarting with bounded backoff and
//!   surfacing an honest `error` state when it keeps failing;
//! * contains the whole sidecar process tree in a Windows Job Object with
//!   `KILL_ON_JOB_CLOSE`, so closing the window or crashing the shell leaves no
//!   orphaned runtime behind.
//!
//! The token is never logged, emitted to the frontend, or written to disk.

use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Manager};

pub const READY_PREFIX: &str = "YUKTEVA_RUNTIME_READY ";
pub const STATUS_EVENT: &str = "runtime-status";
const TOKEN_ENV: &str = "YUKTEVA_RUNTIME_TOKEN";
const JOURNAL_ENV: &str = "YUKTEVA_RUNTIME_JOURNAL";
const READY_TIMEOUT: Duration = Duration::from_secs(10);
const HEALTH_INTERVAL: Duration = Duration::from_secs(5);
const HEALTH_TIMEOUT: Duration = Duration::from_millis(900);
const READY_HEALTH_ATTEMPTS: u32 = 25;
const HEALTH_FAILURE_LIMIT: u32 = 3;
const MAX_AUTO_RESTARTS: u32 = 3;
const MONITOR_WAIT: Duration = Duration::from_millis(250);
const FIRST_BACKOFF_MS: u64 = 300;
const STDERR_TAIL_LINES: usize = 20;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[cfg(windows)]
fn runtime_exe_name() -> &'static str {
  "yukteva-runtime.exe"
}

#[cfg(not(windows))]
fn runtime_exe_name() -> &'static str {
  "yukteva-runtime"
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeStatus {
  /// `starting`, `ready`, `restarting`, `error` or `stopped`.
  pub status: String,
  pub endpoint: Option<String>,
  pub port: Option<u16>,
  pub pid: Option<u32>,
  pub version: Option<String>,
  pub protocol_version: Option<u32>,
  pub phase: Option<u8>,
  pub mock: Option<bool>,
  pub turns_available: Option<bool>,
  pub restart_count: u32,
  pub error: Option<String>,
}

impl RuntimeStatus {
  fn state(name: &str) -> Self {
    Self {
      status: name.to_string(),
      endpoint: None,
      port: None,
      pid: None,
      version: None,
      protocol_version: None,
      phase: None,
      mock: None,
      turns_available: None,
      restart_count: 0,
      error: None,
    }
  }

  fn stopped() -> Self {
    Self::state("stopped")
  }
}

#[derive(Debug, Clone, Deserialize)]
struct ReadyLine {
  event: Option<String>,
  host: String,
  port: u16,
  #[serde(default)]
  pid: Option<u32>,
  #[serde(default)]
  version: Option<String>,
  #[serde(default)]
  protocol_version: Option<u32>,
  #[serde(default)]
  service: Option<String>,
}

#[derive(Debug, Clone, Default, Deserialize, PartialEq, Eq)]
struct HealthBody {
  status: Option<String>,
  version: Option<String>,
  protocol_version: Option<u32>,
  phase: Option<u8>,
  mock: Option<bool>,
  turns_available: Option<bool>,
}

fn parse_ready_line(line: &str) -> Result<ReadyLine, String> {
  let payload = line
    .strip_prefix(READY_PREFIX)
    .ok_or_else(|| "Runtime emitted an unexpected line before ready".to_string())?;
  let ready: ReadyLine = serde_json::from_str(payload.trim())
    .map_err(|error| format!("Runtime ready line is not valid JSON: {error}"))?;
  if ready.event.as_deref() != Some("ready") {
    return Err("Runtime ready line has an unexpected event name".to_string());
  }
  if !matches!(ready.host.as_str(), "127.0.0.1" | "localhost" | "::1") {
    return Err(format!("Runtime ready line advertised a non-loopback host: {}", ready.host));
  }
  if ready.port == 0 {
    return Err("Runtime ready line has port 0".to_string());
  }
  if let Some(service) = &ready.service {
    if service != "yukteva-runtime" {
      return Err(format!("Runtime ready line identified an unknown service: {service}"));
    }
  }
  Ok(ready)
}

fn find_header_end(raw: &[u8]) -> Option<usize> {
  raw.windows(4).position(|window| window == b"\r\n\r\n")
}

fn parse_health_response(raw: &str) -> Result<HealthBody, String> {
  let (head, body) = raw
    .split_once("\r\n\r\n")
    .ok_or_else(|| "Health response was malformed".to_string())?;
  let status_line = head.lines().next().unwrap_or("");
  let mut parts = status_line.split_whitespace();
  let version = parts.next().unwrap_or("");
  let code = parts.next().unwrap_or("");
  if !version.starts_with("HTTP/1.") || code != "200" {
    return Err(format!("Health check returned: {status_line}"));
  }
  let health: HealthBody = serde_json::from_str(body.trim())
    .map_err(|error| format!("Health response was not valid JSON: {error}"))?;
  if health.status.as_deref() != Some("ok") {
    return Err(format!("Health check reported status {:?}", health.status));
  }
  Ok(health)
}

fn probe_health(port: u16, token: &str, timeout: Duration) -> Result<HealthBody, String> {
  let address = SocketAddr::from(([127, 0, 0, 1], port));
  let mut stream = TcpStream::connect_timeout(&address, timeout)
    .map_err(|error| format!("Could not connect to runtime: {error}"))?;
  let _ = stream.set_read_timeout(Some(timeout));
  let _ = stream.set_write_timeout(Some(timeout));
  let request = format!(
    "GET /health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {token}\r\nConnection: close\r\n\r\n"
  );
  stream
    .write_all(request.as_bytes())
    .map_err(|error| format!("Could not send health request: {error}"))?;

  let mut buffer: Vec<u8> = Vec::with_capacity(512);
  let mut chunk = [0u8; 1024];
  let head_end = loop {
    let read = stream
      .read(&mut chunk)
      .map_err(|error| format!("Health request failed: {error}"))?;
    if read == 0 {
      break None;
    }
    buffer.extend_from_slice(&chunk[..read]);
    if let Some(index) = find_header_end(&buffer) {
      break Some(index);
    }
    if buffer.len() > 64 * 1024 {
      return Err("Health response headers were too large".to_string());
    }
  };
  let Some(head_end) = head_end else {
    return Err("Health check closed before sending headers".to_string());
  };
  let head = String::from_utf8_lossy(&buffer[..head_end]).to_string();
  let content_length = head.lines().find_map(|line| {
    let (name, value) = line.split_once(':')?;
    if name.trim().eq_ignore_ascii_case("content-length") {
      value.trim().parse::<usize>().ok()
    } else {
      None
    }
  });
  let body_start = head_end + 4;
  if let Some(length) = content_length {
    while buffer.len() < body_start + length {
      let read = stream
        .read(&mut chunk)
        .map_err(|error| format!("Health response body failed: {error}"))?;
      if read == 0 {
        break;
      }
      buffer.extend_from_slice(&chunk[..read]);
      if buffer.len() > 1024 * 1024 {
        return Err("Health response body was too large".to_string());
      }
    }
    let end = (body_start + length).min(buffer.len());
    let raw = format!("{}\r\n\r\n{}", head, String::from_utf8_lossy(&buffer[body_start..end]));
    parse_health_response(&raw)
  } else {
    // No Content-Length: read until the server closes or the timeout hits.
    loop {
      match stream.read(&mut chunk) {
        Ok(0) => break,
        Ok(read) => {
          buffer.extend_from_slice(&chunk[..read]);
          if buffer.len() > 1024 * 1024 {
            return Err("Health response body was too large".to_string());
          }
        }
        Err(_) => break,
      }
    }
    let raw = format!(
      "{}\r\n\r\n{}",
      head,
      String::from_utf8_lossy(&buffer[body_start..])
    );
    parse_health_response(&raw)
  }
}

#[derive(Debug)]
struct RuntimeCommandSpec {
  program: PathBuf,
  args: Vec<String>,
  cwd: Option<PathBuf>,
  description: String,
}

impl RuntimeCommandSpec {
  fn new(program: PathBuf, args: Vec<String>, cwd: Option<PathBuf>, description: String) -> Self {
    Self {
      program,
      args,
      cwd,
      description,
    }
  }
}

fn exe_spec(path: PathBuf, description: String) -> RuntimeCommandSpec {
  RuntimeCommandSpec::new(
    path,
    vec![
      "--host".to_string(),
      "127.0.0.1".to_string(),
      "--port".to_string(),
      "0".to_string(),
    ],
    None,
    description,
  )
}

fn candidate_runtime_paths(resource_dir: Option<&Path>, exe_dir: Option<&Path>) -> Vec<PathBuf> {
  let mut candidates = Vec::new();
  let exe_name = runtime_exe_name();
  for root in [resource_dir, exe_dir].into_iter().flatten() {
    candidates.push(root.join("runtime").join(exe_name));
    candidates.push(root.join("runtime").join("yukteva-runtime").join(exe_name));
    candidates.push(root.join(exe_name));
  }
  candidates
}

fn resolve_runtime_command(app: &AppHandle) -> Result<RuntimeCommandSpec, String> {
  if let Some(raw) = std::env::var_os("YUKTEVA_RUNTIME_EXE") {
    let path = PathBuf::from(raw);
    if !path.is_file() {
      return Err(format!("YUKTEVA_RUNTIME_EXE does not exist: {}", path.display()));
    }
    return Ok(exe_spec(path, "configured runtime executable".to_string()));
  }

  let resource_dir = app.path().resource_dir().ok();
  let exe_dir = std::env::current_exe()
    .ok()
    .and_then(|path| path.parent().map(Path::to_path_buf));
  for candidate in candidate_runtime_paths(resource_dir.as_deref(), exe_dir.as_deref()) {
    if candidate.is_file() {
      return Ok(exe_spec(candidate, "bundled runtime".to_string()));
    }
  }

  // Development convenience only: debug builds may fall back to the repo's
  // Python runtime. Release builds must ship the bundled executable.
  if cfg!(debug_assertions) {
    let repo_root = Path::new(env!("CARGO_MANIFEST_DIR"))
      .parent()
      .and_then(Path::parent)
      .map(Path::to_path_buf);
    if let Some(root) = repo_root {
      if root.join("runtime").join("server.py").is_file() {
        let python = std::env::var_os("YUKTEVA_PYTHON")
          .map(PathBuf::from)
          .unwrap_or_else(|| PathBuf::from(if cfg!(windows) { "python.exe" } else { "python3" }));
        return Ok(RuntimeCommandSpec::new(
          python,
          vec![
            "-m".to_string(),
            "runtime.server".to_string(),
            "--host".to_string(),
            "127.0.0.1".to_string(),
            "--port".to_string(),
            "0".to_string(),
          ],
          Some(root),
          "development Python runtime".to_string(),
        ));
      }
    }
  }

  Err(format!(
    "Bundled runtime executable was not found next to {} (looked for runtime/{})",
    app.path().resource_dir().map(|p| p.display().to_string()).unwrap_or_else(|_| "?".to_string()),
    runtime_exe_name()
  ))
}

// ---------------------------------------------------------------------------
// Windows Job Object containment
// ---------------------------------------------------------------------------

#[cfg(windows)]
mod job {
  use std::ffi::c_void;
  use std::os::windows::io::AsRawHandle;
  use std::process::Child;

  use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
  use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
    SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
  };

  /// Owns a Job Object configured with `KILL_ON_JOB_CLOSE`. Closing the handle
  /// terminates the sidecar and every descendant process it spawned.
  pub struct JobHandle {
    handle: isize,
  }

  // The handle is only closed/read through kernel APIs that accept it from any
  // thread; ownership is serialized by the manager's mutex.
  unsafe impl Send for JobHandle {}

  impl JobHandle {
    pub fn create_for_child(child: &Child) -> Result<Self, String> {
      unsafe {
        let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if handle.is_null() {
          return Err(format!(
            "CreateJobObjectW failed: {}",
            std::io::Error::last_os_error()
          ));
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let configured = SetInformationJobObject(
          handle,
          JobObjectExtendedLimitInformation,
          &info as *const _ as *const c_void,
          std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        if configured == 0 {
          let error = std::io::Error::last_os_error();
          CloseHandle(handle);
          return Err(format!("SetInformationJobObject failed: {error}"));
        }
        let process_handle = child.as_raw_handle() as HANDLE;
        let assigned = AssignProcessToJobObject(handle, process_handle);
        if assigned == 0 {
          let error = std::io::Error::last_os_error();
          CloseHandle(handle);
          return Err(format!("AssignProcessToJobObject failed: {error}"));
        }
        Ok(Self {
          handle: handle as isize,
        })
      }
    }

    fn close_inner(&mut self) {
      if self.handle != 0 {
        unsafe {
          CloseHandle(self.handle as HANDLE);
        }
        self.handle = 0;
      }
    }

    pub fn close(mut self) {
      self.close_inner();
    }
  }

  impl Drop for JobHandle {
    fn drop(&mut self) {
      self.close_inner();
    }
  }
}

#[cfg(not(windows))]
mod job {
  use std::process::Child;

  pub struct JobHandle;

  impl JobHandle {
    pub fn create_for_child(_child: &Child) -> Result<Self, String> {
      Ok(Self)
    }

    pub fn close(self) {}
  }
}

use job::JobHandle;

#[cfg(windows)]
fn kill_process_tree(pid: u32) {
  let mut command = Command::new("taskkill");
  command
    .args(["/PID", &pid.to_string(), "/T", "/F"])
    .stdin(Stdio::null())
    .stdout(Stdio::null())
    .stderr(Stdio::null());
  #[cfg(windows)]
  {
    use std::os::windows::process::CommandExt;
    command.creation_flags(CREATE_NO_WINDOW);
  }
  let _ = command.status();
}

#[cfg(not(windows))]
fn kill_process_tree(_pid: u32) {}

// ---------------------------------------------------------------------------
// Manager
// ---------------------------------------------------------------------------

struct Inner {
  status: RuntimeStatus,
  job: Option<JobHandle>,
  current_pid: Option<u32>,
}

pub struct RuntimeManager {
  app: AppHandle,
  token: String,
  journal_path: PathBuf,
  inner: Mutex<Inner>,
  stop: AtomicBool,
  restart_requested: AtomicBool,
  signal: Mutex<u64>,
  signal_cv: Condvar,
  started: AtomicBool,
}

fn lock_or_recover<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
  match mutex.lock() {
    Ok(guard) => guard,
    Err(poisoned) => poisoned.into_inner(),
  }
}

impl RuntimeManager {
  pub fn new(app: AppHandle) -> Self {
    let journal_path = app
      .path()
      .app_local_data_dir()
      .or_else(|_| app.path().app_data_dir())
      .map(|dir| dir.join("journal").join("turn_events.jsonl"))
      .unwrap_or_else(|_| std::env::temp_dir().join("yukteva-journal").join("turn_events.jsonl"));
    let token = format!("{}{}", uuid::Uuid::new_v4().simple(), uuid::Uuid::new_v4().simple());
    Self {
      app,
      token,
      journal_path,
      inner: Mutex::new(Inner {
        status: RuntimeStatus::state("starting"),
        job: None,
        current_pid: None,
      }),
      stop: AtomicBool::new(false),
      restart_requested: AtomicBool::new(false),
      signal: Mutex::new(0),
      signal_cv: Condvar::new(),
      started: AtomicBool::new(false),
    }
  }

  pub fn start(self: &Arc<Self>) {
    if self.started.swap(true, Ordering::SeqCst) {
      return;
    }
    let manager = Arc::clone(self);
    let spawned = thread::Builder::new()
      .name("yukteva-runtime-supervisor".to_string())
      .spawn(move || supervisor_loop(manager));
    if let Err(error) = spawned {
      log::error!("failed to start runtime supervisor thread: {error}");
      self.update_status(
        RuntimeStatus {
          status: "error".to_string(),
          error: Some(format!("Could not start the runtime supervisor: {error}")),
          ..RuntimeStatus::state("error")
        },
        true,
      );
    }
  }

  pub fn snapshot(&self) -> RuntimeStatus {
    lock_or_recover(&self.inner).status.clone()
  }

  /// Per-launch bearer token for the loopback bridge. Never log or emit it.
  pub(crate) fn token(&self) -> &str {
    &self.token
  }

  pub fn request_restart(&self) -> Result<(), String> {
    if self.stop.load(Ordering::SeqCst) {
      return Err("Runtime is shutting down".to_string());
    }
    self.restart_requested.store(true, Ordering::SeqCst);
    // Kill the current process immediately so the supervisor observes the
    // change instead of waiting for the next health interval.
    self.kill_current();
    self.notify();
    Ok(())
  }

  pub fn shutdown(&self) {
    self.stop.store(true, Ordering::SeqCst);
    self.kill_current();
    {
      let mut inner = lock_or_recover(&self.inner);
      inner.status = RuntimeStatus::stopped();
    }
    self.notify();
  }

  fn notify(&self) {
    let mut generation = lock_or_recover(&self.signal);
    *generation = generation.wrapping_add(1);
    self.signal_cv.notify_all();
  }

  fn wait_pulse(&self, timeout: Duration) {
    let generation = lock_or_recover(&self.signal);
    let _ = self.signal_cv.wait_timeout(generation, timeout);
  }

  fn update_status(&self, status: RuntimeStatus, emit: bool) {
    {
      let mut inner = lock_or_recover(&self.inner);
      inner.status = status.clone();
    }
    if emit {
      let _ = self.app.emit(STATUS_EVENT, &status);
    }
  }

  fn set_process(&self, job: Option<JobHandle>, pid: u32) {
    let mut inner = lock_or_recover(&self.inner);
    if let Some(old) = inner.job.take() {
      old.close();
    }
    inner.job = job;
    inner.current_pid = Some(pid);
  }

  fn kill_current(&self) {
    let (job, pid) = {
      let mut inner = lock_or_recover(&self.inner);
      (inner.job.take(), inner.current_pid.take())
    };
    if let Some(job) = job {
      job.close();
    } else if let Some(pid) = pid {
      kill_process_tree(pid);
    }
  }

  fn release_job(&self) {
    let job = {
      let mut inner = lock_or_recover(&self.inner);
      inner.current_pid = None;
      inner.job.take()
    };
    if let Some(job) = job {
      job.close();
    }
  }
}

impl Drop for RuntimeManager {
  fn drop(&mut self) {
    self.stop.store(true, Ordering::SeqCst);
    self.kill_current();
    self.notify();
  }
}

// ---------------------------------------------------------------------------
// Spawn / handshake
// ---------------------------------------------------------------------------

struct SpawnedRuntime {
  child: Child,
  ready: ReadyLine,
  health: HealthBody,
}

fn spawn_stdout_reader(mut stdout: std::process::ChildStdout, sender: mpsc::Sender<String>) {
  thread::spawn(move || {
    let mut line = String::new();
    let mut reader = BufReader::new(&mut stdout);
    let mut sent_ready = false;
    loop {
      line.clear();
      match reader.read_line(&mut line) {
        Ok(0) => break,
        Ok(_) => {
          let trimmed = line.trim_end_matches(['\r', '\n']).to_string();
          if !sent_ready && trimmed.starts_with(READY_PREFIX) {
            sent_ready = true;
            let _ = sender.send(trimmed);
          } else if !trimmed.trim().is_empty() {
            log::debug!(target: "yukteva::runtime", "stdout: {trimmed}");
          }
        }
        Err(error) => {
          log::debug!(target: "yukteva::runtime", "stdout read error: {error}");
          break;
        }
      }
    }
  });
}

fn spawn_stderr_reader(stderr: std::process::ChildStderr, tail: Arc<Mutex<VecDeque<String>>>) {
  thread::spawn(move || {
    let reader = BufReader::new(stderr);
    for line in reader.lines().map_while(Result::ok) {
      let trimmed = line.trim().to_string();
      if trimmed.is_empty() {
        continue;
      }
      {
        let mut buffer = lock_or_recover(&tail);
        if buffer.len() >= STDERR_TAIL_LINES {
          buffer.pop_front();
        }
        buffer.push_back(trimmed.clone());
      }
      log::debug!(target: "yukteva::runtime", "stderr: {trimmed}");
    }
  });
}

fn stderr_summary(tail: &Arc<Mutex<VecDeque<String>>>) -> String {
  let buffer = lock_or_recover(tail);
  match buffer.back() {
    Some(line) => format!(" (stderr: {line})"),
    None => String::new(),
  }
}

fn abort_spawn(manager: &RuntimeManager, mut child: Child) {
  manager.kill_current();
  let _ = child.kill();
  let _ = child.wait();
  manager.release_job();
}

fn spawn_runtime(manager: &Arc<RuntimeManager>) -> Result<SpawnedRuntime, String> {
  let spec = resolve_runtime_command(&manager.app)?;
  if let Some(parent) = manager.journal_path.parent() {
    std::fs::create_dir_all(parent)
      .map_err(|error| format!("Could not create journal directory {}: {error}", parent.display()))?;
  }

  let mut command = Command::new(&spec.program);
  command
    .args(&spec.args)
    .env(TOKEN_ENV, &manager.token)
    .env(JOURNAL_ENV, &manager.journal_path)
    .stdin(Stdio::null())
    .stdout(Stdio::piped())
    .stderr(Stdio::piped());
  if let Some(cwd) = &spec.cwd {
    command.current_dir(cwd);
  }
  #[cfg(windows)]
  {
    use std::os::windows::process::CommandExt;
    command.creation_flags(CREATE_NO_WINDOW);
  }

  let mut child = command
    .spawn()
    .map_err(|error| format!("Failed to start {} ({}): {error}", spec.description, spec.program.display()))?;

  let job = match JobHandle::create_for_child(&child) {
    Ok(job) => Some(job),
    Err(error) => {
      log::warn!("runtime job object unavailable, falling back to taskkill: {error}");
      None
    }
  };
  let pid = child.id();
  manager.set_process(job, pid);

  let stdout = child.stdout.take();
  let stderr = child.stderr.take();
  let (sender, receiver) = mpsc::channel::<String>();
  let stderr_tail = Arc::new(Mutex::new(VecDeque::<String>::with_capacity(STDERR_TAIL_LINES)));
  if let Some(stdout) = stdout {
    spawn_stdout_reader(stdout, sender);
  }
  if let Some(stderr) = stderr {
    spawn_stderr_reader(stderr, Arc::clone(&stderr_tail));
  }

  let line = match receiver.recv_timeout(READY_TIMEOUT) {
    Ok(line) => line,
    Err(RecvTimeoutError::Timeout) => {
      let tail = stderr_summary(&stderr_tail);
      abort_spawn(manager, child);
      return Err(format!(
        "Runtime did not report ready within {} seconds{tail}",
        READY_TIMEOUT.as_secs()
      ));
    }
    Err(RecvTimeoutError::Disconnected) => {
      let exit = child.try_wait().ok().flatten();
      let tail = stderr_summary(&stderr_tail);
      abort_spawn(manager, child);
      let code = exit
        .map(|status| match status.code() {
          Some(code) => format!("exit code {code}"),
          None => "terminated".to_string(),
        })
        .unwrap_or_else(|| "closed stdout".to_string());
      return Err(format!("Runtime exited before reporting ready ({code}){tail}"));
    }
  };

  let ready = match parse_ready_line(&line) {
    Ok(ready) => ready,
    Err(error) => {
      abort_spawn(manager, child);
      return Err(error);
    }
  };

  let mut last_error = String::new();
  let mut health: Option<HealthBody> = None;
  for attempt in 0..READY_HEALTH_ATTEMPTS {
    if manager.stop.load(Ordering::SeqCst) || manager.restart_requested.load(Ordering::SeqCst) {
      break;
    }
    match probe_health(ready.port, &manager.token, HEALTH_TIMEOUT) {
      Ok(body) => {
        health = Some(body);
        break;
      }
      Err(error) => {
        last_error = error;
        if attempt + 1 < READY_HEALTH_ATTEMPTS {
          thread::sleep(Duration::from_millis(40));
        }
      }
    }
  }
  let Some(health) = health else {
    abort_spawn(manager, child);
    if manager.stop.load(Ordering::SeqCst) {
      return Err("Runtime was stopped while starting".to_string());
    }
    return Err(if last_error.is_empty() {
      "Runtime did not answer the health check after reporting ready".to_string()
    } else {
      format!("Runtime did not pass its health check after reporting ready: {last_error}")
    });
  };

  if manager.stop.load(Ordering::SeqCst) || manager.restart_requested.load(Ordering::SeqCst) {
    abort_spawn(manager, child);
    return Err("Runtime was stopped while starting".to_string());
  }

  Ok(SpawnedRuntime { child, ready, health })
}

// ---------------------------------------------------------------------------
// Supervisor / watchdog
// ---------------------------------------------------------------------------

fn monitor_runtime(manager: &Arc<RuntimeManager>, child: &mut Child, port: u16) -> String {
  let mut health_failures = 0u32;
  let mut next_health = Instant::now() + HEALTH_INTERVAL;
  loop {
    if manager.stop.load(Ordering::SeqCst) {
      return "Runtime stop requested".to_string();
    }
    if manager.restart_requested.load(Ordering::SeqCst) {
      return "Runtime restart requested".to_string();
    }
    match child.try_wait() {
      Ok(Some(status)) => {
        return match status.code() {
          Some(code) => format!("Runtime exited unexpectedly (exit code {code})"),
          None => "Runtime exited unexpectedly".to_string(),
        };
      }
      Ok(None) => {}
      Err(error) => return format!("Could not poll the runtime process: {error}"),
    }

    let now = Instant::now();
    if now >= next_health {
      next_health = now + HEALTH_INTERVAL;
      match probe_health(port, &manager.token, HEALTH_TIMEOUT) {
        Ok(health) => {
          health_failures = 0;
          let current = manager.snapshot();
          let changed = health.version != current.version
            || health.protocol_version != current.protocol_version
            || health.phase != current.phase
            || health.mock != current.mock
            || health.turns_available != current.turns_available;
          if changed {
            let mut updated = current;
            if health.version.is_some() {
              updated.version = health.version;
            }
            if health.protocol_version.is_some() {
              updated.protocol_version = health.protocol_version;
            }
            updated.phase = health.phase;
            updated.mock = health.mock;
            updated.turns_available = health.turns_available;
            manager.update_status(updated, true);
          }
        }
        Err(error) => {
          health_failures += 1;
          log::warn!(
            "runtime health check failed ({health_failures}/{HEALTH_FAILURE_LIMIT}): {error}"
          );
          if health_failures >= HEALTH_FAILURE_LIMIT {
            manager.kill_current();
            return format!(
              "Runtime failed {health_failures} consecutive health checks: {error}"
            );
          }
        }
      }
    }
    manager.wait_pulse(MONITOR_WAIT);
  }
}

fn wait_backoff(manager: &RuntimeManager, duration: Duration) {
  let deadline = Instant::now() + duration;
  while Instant::now() < deadline {
    if manager.stop.load(Ordering::SeqCst) || manager.restart_requested.load(Ordering::SeqCst) {
      return;
    }
    manager.wait_pulse(Duration::from_millis(100));
  }
}

fn wait_for_manual_restart_or_stop(manager: &RuntimeManager) {
  loop {
    if manager.stop.load(Ordering::SeqCst) {
      return;
    }
    if manager.restart_requested.swap(false, Ordering::SeqCst) {
      return;
    }
    manager.wait_pulse(Duration::from_millis(500));
  }
}

fn status_for_launch(restart_count: u32, launched: &SpawnedRuntime) -> RuntimeStatus {
  RuntimeStatus {
    status: "ready".to_string(),
    endpoint: Some(format!("http://127.0.0.1:{}", launched.ready.port)),
    port: Some(launched.ready.port),
    pid: launched.ready.pid.or(Some(launched.child.id())),
    version: launched
      .ready
      .version
      .clone()
      .or_else(|| launched.health.version.clone()),
    protocol_version: launched
      .ready
      .protocol_version
      .or(launched.health.protocol_version),
    phase: launched.health.phase,
    mock: launched.health.mock,
    turns_available: launched.health.turns_available,
    restart_count,
    error: None,
  }
}

fn supervisor_loop(manager: Arc<RuntimeManager>) {
  let mut restart_count: u32 = 0;
  loop {
    if manager.stop.load(Ordering::SeqCst) {
      break;
    }
    if manager.restart_requested.swap(false, Ordering::SeqCst) {
      manager.kill_current();
      restart_count = 0;
    }

    let starting_state = if restart_count == 0 { "starting" } else { "restarting" };
    manager.update_status(
      RuntimeStatus {
        status: starting_state.to_string(),
        restart_count,
        ..RuntimeStatus::state(starting_state)
      },
      restart_count > 0 || manager.started.load(Ordering::SeqCst),
    );

    match spawn_runtime(&manager) {
      Ok(mut launched) => {
        let ready_status = status_for_launch(restart_count, &launched);
        manager.update_status(ready_status, true);
        let port = launched.ready.port;
        let reason = monitor_runtime(&manager, &mut launched.child, port);
        manager.release_job();
        let _ = launched.child.kill();
        let _ = launched.child.wait();
        if manager.stop.load(Ordering::SeqCst) {
          break;
        }
        if manager.restart_requested.swap(false, Ordering::SeqCst) {
          restart_count = 0;
          continue;
        }

        restart_count += 1;
        if restart_count > MAX_AUTO_RESTARTS {
          manager.update_status(
            RuntimeStatus {
              status: "error".to_string(),
              restart_count: MAX_AUTO_RESTARTS,
              error: Some(format!(
                "{reason}. Automatic restart limit ({MAX_AUTO_RESTARTS}) reached."
              )),
              ..RuntimeStatus::state("error")
            },
            true,
          );
          wait_for_manual_restart_or_stop(&manager);
          if manager.stop.load(Ordering::SeqCst) {
            break;
          }
          restart_count = 0;
          continue;
        }
        manager.update_status(
          RuntimeStatus {
            status: "restarting".to_string(),
            restart_count,
            error: Some(reason),
            ..RuntimeStatus::state("restarting")
          },
          true,
        );
        let delay = FIRST_BACKOFF_MS * (1u64 << (restart_count - 1).min(3));
        wait_backoff(&manager, Duration::from_millis(delay));
      }
      Err(error) => {
        if manager.stop.load(Ordering::SeqCst) {
          break;
        }
        if manager.restart_requested.swap(false, Ordering::SeqCst) {
          restart_count = 0;
          continue;
        }
        restart_count += 1;
        if restart_count > MAX_AUTO_RESTARTS {
          manager.update_status(
            RuntimeStatus {
              status: "error".to_string(),
              restart_count: MAX_AUTO_RESTARTS,
              error: Some(format!(
                "{error}. Automatic restart limit ({MAX_AUTO_RESTARTS}) reached."
              )),
              ..RuntimeStatus::state("error")
            },
            true,
          );
          wait_for_manual_restart_or_stop(&manager);
          if manager.stop.load(Ordering::SeqCst) {
            break;
          }
          restart_count = 0;
          continue;
        }
        manager.update_status(
          RuntimeStatus {
            status: "restarting".to_string(),
            restart_count,
            error: Some(error),
            ..RuntimeStatus::state("restarting")
          },
          true,
        );
        let delay = FIRST_BACKOFF_MS * (1u64 << (restart_count - 1).min(3));
        wait_backoff(&manager, Duration::from_millis(delay));
      }
    }
  }
  manager.update_status(RuntimeStatus::stopped(), false);
}

// ---------------------------------------------------------------------------
// Tauri commands
// ---------------------------------------------------------------------------

#[tauri::command]
pub fn runtime_status(state: tauri::State<'_, Arc<RuntimeManager>>) -> RuntimeStatus {
  state.snapshot()
}

#[tauri::command]
pub fn runtime_restart(state: tauri::State<'_, Arc<RuntimeManager>>) -> Result<(), String> {
  state.request_restart()
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
  use super::*;

  #[test]
  fn parses_a_valid_ready_line() {
    let line = format!(
      "{READY_PREFIX}{}",
      r#"{"event":"ready","host":"127.0.0.1","port":51234,"pid":4242,"service":"yukteva-runtime","version":"0.4.0","protocol_version":1}"#
    );
    let ready = parse_ready_line(&line).expect("valid ready line");
    assert_eq!(ready.host, "127.0.0.1");
    assert_eq!(ready.port, 51234);
    assert_eq!(ready.pid, Some(4242));
    assert_eq!(ready.version.as_deref(), Some("0.4.0"));
    assert_eq!(ready.protocol_version, Some(1));
  }

  #[test]
  fn rejects_bad_ready_lines() {
    assert!(parse_ready_line("not a ready line").is_err());
    assert!(parse_ready_line(&format!("{READY_PREFIX}not-json")).is_err());
    assert!(parse_ready_line(&format!(
      "{READY_PREFIX}{}",
      r#"{"event":"other","host":"127.0.0.1","port":1234}"#
    ))
    .is_err());
    assert!(parse_ready_line(&format!(
      "{READY_PREFIX}{}",
      r#"{"event":"ready","host":"0.0.0.0","port":1234}"#
    ))
    .is_err());
    assert!(parse_ready_line(&format!(
      "{READY_PREFIX}{}",
      r#"{"event":"ready","host":"127.0.0.1","port":0}"#
    ))
    .is_err());
    assert!(parse_ready_line(&format!(
      "{READY_PREFIX}{}",
      r#"{"event":"ready","host":"127.0.0.1","port":1234,"service":"other"}"#
    ))
    .is_err());
  }

  #[test]
  fn parses_health_responses_honestly() {
    let ok = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}";
    // `{}` has no status field, so it is not an honest ok payload.
    assert!(parse_health_response(ok).is_err());

    let ok = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{\"status\":\"ok\",\"phase\":4,\"mock\":false,\"turns_available\":true,\"version\":\"0.4.0\",\"protocol_version\":1}";
    let health = parse_health_response(ok).expect("valid health");
    assert_eq!(health.status.as_deref(), Some("ok"));
    assert_eq!(health.phase, Some(4));
    assert_eq!(health.mock, Some(false));
    assert_eq!(health.turns_available, Some(true));
    assert_eq!(health.version.as_deref(), Some("0.4.0"));
    assert_eq!(health.protocol_version, Some(1));

    let unauthorized = "HTTP/1.1 401 Unauthorized\r\nContent-Length: 2\r\n\r\n{}";
    assert!(parse_health_response(unauthorized).is_err());
    assert!(parse_health_response("not http").is_err());
    let not_ok = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{\"status\":\"degraded\"}";
    assert!(parse_health_response(not_ok).is_err());
  }

  #[test]
  fn candidate_paths_cover_resource_and_exe_layouts() {
    let paths = candidate_runtime_paths(
      Some(Path::new("res")),
      Some(Path::new("exe")),
    );
    let exe_name = runtime_exe_name();
    let expected: Vec<PathBuf> = vec![
      Path::new("res").join("runtime").join(exe_name),
      Path::new("res").join("runtime").join("yukteva-runtime").join(exe_name),
      Path::new("res").join(exe_name),
      Path::new("exe").join("runtime").join(exe_name),
      Path::new("exe").join("runtime").join("yukteva-runtime").join(exe_name),
      Path::new("exe").join(exe_name),
    ];
    assert_eq!(paths, expected);
  }

  #[test]
  fn status_serializes_with_camel_case_fields() {
    let status = RuntimeStatus {
      status: "ready".to_string(),
      endpoint: Some("http://127.0.0.1:1234".to_string()),
      port: Some(1234),
      pid: Some(99),
      version: Some("0.4.0".to_string()),
      protocol_version: Some(1),
      phase: Some(4),
      mock: Some(false),
      turns_available: Some(true),
      restart_count: 1,
      error: None,
    };
    let value = serde_json::to_value(&status).expect("serialize");
    assert_eq!(value["status"], "ready");
    assert_eq!(value["protocolVersion"], 1);
    assert_eq!(value["turnsAvailable"], true);
    assert_eq!(value["restartCount"], 1);
  }
}
