use std::collections::HashMap;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::{AppHandle, Emitter, Runtime, State};
use tokio::sync::Mutex;

pub struct AppState {
  pub conversations: Mutex<HashMap<String, Conversation>>,
  pub tool_calls: Mutex<HashMap<String, ToolCall>>,
  pub approvals: Mutex<HashMap<String, ApprovalRequest>>,
}

fn now_secs() -> u64 {
  SystemTime::now()
    .duration_since(UNIX_EPOCH)
    .map(|d| d.as_secs())
    .unwrap_or(0)
}

impl Default for AppState {
  fn default() -> Self {
    let now = now_secs();

    let mut conversations = HashMap::new();

    conversations.insert(
      "conv-arch".to_string(),
      Conversation {
        id: "conv-arch".to_string(),
        title: "System architecture".to_string(),
        agent: "parth".to_string(),
        messages: vec![
          Message {
            id: "u-arch-1".to_string(),
            role: "user".to_string(),
            content: "Summarize the architecture notes and how PARTH and NALA fit together.".to_string(),
            status: "done".to_string(),
            attachments: vec![],
            created_at: now.saturating_sub(420),
          },
          Message {
            id: "a-arch-1".to_string(),
            role: "assistant".to_string(),
            content: r#"## Three cooperating layers

YUKTEVA is split into **three layers**, each with a clear boundary:

1. **Interface** — the Tauri desktop shell, built with React and a light Rust core
2. **Orchestration** — `PARTH` for reasoning and research, `NALA` for engineering and tools
3. **Runtime** — adapters for models, tools, and explicit approvals

```ts
type AgentId = "parth" | "nala";

export function route(task: Task): AgentId {
  return task.kind === "research" ? "parth" : "nala";
}
```

> The desktop shell only talks to a replaceable backend boundary, so the development mock can be swapped for a real HTTP/SSE runtime without touching the UI.

| Layer | Owns | Talks to |
| --- | --- | --- |
| Interface | Layout, state, rendering | Backend boundary |
| Orchestration | Agent identity, routing | Model + tool runtime |
| Runtime | Tools, approvals, secrets | Local OS + providers |

- **PARTH** keeps a calm, research-first voice with gold accents
- **NALA** works close to code and tools with teal accents
- Tool calls never run silently — every action needs approval"#.to_string(),
            status: "done".to_string(),
            attachments: vec![],
            created_at: now.saturating_sub(400),
          },
        ],
        created_at: now.saturating_sub(420),
        updated_at: now.saturating_sub(400),
      },
    );

    conversations.insert(
      "conv-notes".to_string(),
      Conversation {
        id: "conv-notes".to_string(),
        title: "Reading list synthesis".to_string(),
        agent: "parth".to_string(),
        messages: vec![
          Message {
            id: "u-notes-1".to_string(),
            role: "user".to_string(),
            content: "Turn these notes on local-first software into three takeaways.".to_string(),
            status: "done".to_string(),
            attachments: vec![],
            created_at: now.saturating_sub(7300),
          },
          Message {
            id: "a-notes-1".to_string(),
            role: "assistant".to_string(),
            content: "Here are the three takeaways from your notes:\n\n1. **Own the data path** — local storage should be the source of truth, not a cache.\n2. **Sync is optional** — the app must stay useful when fully offline.\n3. **Make state visible** — users trust tools that show exactly what is stored and where.\n\nWant me to expand any of these into a short brief?".to_string(),
            status: "done".to_string(),
            attachments: vec![],
            created_at: now.saturating_sub(7280),
          },
        ],
        created_at: now.saturating_sub(7300),
        updated_at: now.saturating_sub(7280),
      },
    );

    conversations.insert(
      "conv-build".to_string(),
      Conversation {
        id: "conv-build".to_string(),
        title: "Windows release pipeline".to_string(),
        agent: "nala".to_string(),
        messages: vec![
          Message {
            id: "u-build-1".to_string(),
            role: "user".to_string(),
            content: "How should we ship the Windows installer for YUKTEVA?".to_string(),
            status: "done".to_string(),
            attachments: vec![],
            created_at: now.saturating_sub(960),
          },
          Message {
            id: "a-build-1".to_string(),
            role: "assistant".to_string(),
            content: r#"Use the Tauri bundler with the **NSIS** target and keep the build reproducible:

```powershell
# from desktop/src-tauri
cargo tauri build
```

The output lands in `src-tauri/target/release/bundle/`:

- `nsis/YUKTEVA_1.0.0_x64-setup.exe` — per-user installer, no admin prompt
- `yukteva.exe` — the standalone binary

Before tagging a release, build with `--debug` first to confirm the frontend is embedded and the app boots with no dev server running."#.to_string(),
            status: "done".to_string(),
            attachments: vec![],
            created_at: now.saturating_sub(940),
          },
        ],
        created_at: now.saturating_sub(960),
        updated_at: now.saturating_sub(940),
      },
    );

    conversations.insert(
      "conv-debug".to_string(),
      Conversation {
        id: "conv-debug".to_string(),
        title: "Debug MSVC link error".to_string(),
        agent: "nala".to_string(),
        messages: vec![
          Message {
            id: "u-debug-1".to_string(),
            role: "user".to_string(),
            content: "The GNU toolchain fails to link with an ordinal export error. What next?".to_string(),
            status: "done".to_string(),
            attachments: vec![],
            created_at: now.saturating_sub(86_500),
          },
          Message {
            id: "a-debug-1".to_string(),
            role: "assistant".to_string(),
            content: "Switch to the **MSVC** toolchain instead of GNU. The GNU linker hits a 65,535 export limit when linking Tauri on Windows.\n\n```powershell\nrustup default stable-x86_64-pc-windows-msvc\n```\n\nYou will also need the Visual Studio C++ build tools and the Windows SDK installed.".to_string(),
            status: "done".to_string(),
            attachments: vec![],
            created_at: now.saturating_sub(86_480),
          },
        ],
        created_at: now.saturating_sub(86_500),
        updated_at: now.saturating_sub(86_480),
      },
    );

    let mut tool_calls = HashMap::new();
    tool_calls.insert(
      "t1".to_string(),
      ToolCall {
        id: "t1".to_string(),
        tool: "web_search".to_string(),
        args: serde_json::json!({ "query": "architecture" }),
        status: "running".to_string(),
        result: None,
      },
    );

    let mut approvals = HashMap::new();
    approvals.insert(
      "ap1".to_string(),
      ApprovalRequest {
        id: "ap1".to_string(),
        tool: "run_command".to_string(),
        summary: "Run `git status`".to_string(),
        args: serde_json::json!({ "command": "git status" }),
        decision: None,
        deadline: now + 30,
      },
    );

    Self {
      conversations: Mutex::new(conversations),
      tool_calls: Mutex::new(tool_calls),
      approvals: Mutex::new(approvals),
    }
  }
}

// ---- Types ----

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Conversation {
  pub id: String,
  pub title: String,
  pub agent: String,
  pub messages: Vec<Message>,
  pub created_at: u64,
  pub updated_at: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
  pub id: String,
  pub role: String,
  pub content: String,
  pub status: String,
  pub attachments: Vec<Attachment>,
  pub created_at: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Attachment {
  pub id: String,
  pub kind: String,
  pub name: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolCall {
  pub id: String,
  pub tool: String,
  pub args: Value,
  pub status: String,
  pub result: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApprovalRequest {
  pub id: String,
  pub tool: String,
  pub summary: String,
  pub args: Value,
  pub decision: Option<String>,
  pub deadline: u64,
}

// ---- Commands ----

#[tauri::command]
pub async fn conversations_list(
  state: State<'_, Arc<AppState>>,
) -> Result<Vec<Conversation>, String> {
  let convs = state.conversations.lock().await;
  let mut list: Vec<Conversation> = convs.values().cloned().collect();
  list.sort_by(|a, b| b.updated_at.cmp(&a.updated_at));
  Ok(list)
}

#[tauri::command]
pub async fn conversation_create(
  title: String,
  agent: String,
  state: State<'_, Arc<AppState>>,
) -> Result<Conversation, String> {
  if agent != "parth" && agent != "nala" {
    return Err(format!("Unknown agent: {agent}"));
  }
  let now = now_secs();
  let id = format!("conv-{}", uuid::Uuid::new_v4());

  let conv = Conversation {
    id: id.clone(),
    title: if title.trim().is_empty() {
      "New conversation".to_string()
    } else {
      title
    },
    agent,
    messages: vec![],
    created_at: now,
    updated_at: now,
  };

  state.conversations.lock().await.insert(id, conv.clone());
  Ok(conv)
}

fn derive_title(text: &str) -> String {
  let line = text.lines().find(|l| !l.trim().is_empty()).unwrap_or("New conversation").trim();
  let mut title: String = line.chars().take(48).collect();
  if line.chars().count() > 48 {
    title.push('…');
  }
  title
}

fn mock_reply(agent: &str, prompt: &str) -> String {
  let name = if agent == "nala" { "NALA" } else { "PARTH" };
  let snippet: String = prompt
    .split_whitespace()
    .collect::<Vec<_>>()
    .join(" ")
    .chars()
    .take(120)
    .collect();
  format!(
    "Here's a **mock reply from {name}** to your message:\n\n> {snippet}\n\nThis response comes from YUKTEVA's built-in development adapter, so no model was called and nothing left your machine. When the real {name} runtime is connected over HTTP/SSE, its answers will stream into this same view.\n\n```ts\n// development adapter — clearly labeled, never presented as real\nconst runtime = \"mock\";\nexport const ready = runtime !== \"real\";\n```\n\n- **Streaming** works end to end\n- **Markdown and code** render with copy support\n- **Errors** surface honestly instead of faking success"
  )
}

async fn stream_mock_reply<R: Runtime>(
  app: AppHandle<R>,
  state: Arc<AppState>,
  conversation_id: String,
  message_id: String,
  agent: String,
  prompt: String,
) {
  let reply = mock_reply(&agent, &prompt);
  let chars: Vec<char> = reply.chars().collect();
  let chunk_size = 3usize;

  // Small initial delay so the typing indicator is visible.
  tokio::time::sleep(std::time::Duration::from_millis(220)).await;

  for chunk in chars.chunks(chunk_size) {
    tokio::time::sleep(std::time::Duration::from_millis(14)).await;
    let delta: String = chunk.iter().collect();

    {
      let mut convs = state.conversations.lock().await;
      if let Some(conv) = convs.get_mut(&conversation_id) {
        if let Some(msg) = conv.messages.iter_mut().find(|m| m.id == message_id) {
          msg.content.push_str(&delta);
        }
        conv.updated_at = now_secs();
      }
    }

    let _ = app.emit(
      "stream-delta",
      serde_json::json!({ "messageId": message_id, "text": delta }),
    );
  }

  {
    let mut convs = state.conversations.lock().await;
    if let Some(conv) = convs.get_mut(&conversation_id) {
      if let Some(msg) = conv.messages.iter_mut().find(|m| m.id == message_id) {
        msg.content = reply.clone();
        msg.status = "done".to_string();
      }
      conv.updated_at = now_secs();
    }
  }

  let _ = app.emit(
    "stream-done",
    serde_json::json!({ "messageId": message_id, "reply": reply }),
  );
}

#[tauri::command]
pub async fn message_send(
  conversation_id: String,
  text: String,
  user_message_id: String,
  assistant_message_id: String,
  state: State<'_, Arc<AppState>>,
  app: AppHandle,
) -> Result<Message, String> {
  let text = text.trim().to_string();
  if text.is_empty() {
    return Err("Message is empty".to_string());
  }

  let now = now_secs();

  let (agent, bot_msg) = {
    let mut convs = state.conversations.lock().await;
    let conv = convs
      .get_mut(&conversation_id)
      .ok_or_else(|| "Conversation not found".to_string())?;

    if conv.messages.iter().any(|m| m.id == assistant_message_id) {
      return Err("Duplicate message id".to_string());
    }

    let user_msg = Message {
      id: user_message_id,
      role: "user".to_string(),
      content: text.clone(),
      status: "done".to_string(),
      attachments: vec![],
      created_at: now,
    };
    conv.messages.push(user_msg);

    if conv.title == "New conversation" || conv.title.trim().is_empty() {
      conv.title = derive_title(&text);
    }

    let bot_msg = Message {
      id: assistant_message_id,
      role: "assistant".to_string(),
      content: String::new(),
      status: "streaming".to_string(),
      attachments: vec![],
      created_at: now.saturating_add(1),
    };
    conv.messages.push(bot_msg.clone());
    conv.updated_at = now;

    (conv.agent.clone(), bot_msg)
  };

  let state_arc = Arc::clone(state.inner());
  let app_handle = app.clone();
  let conv_id = conversation_id.clone();
  let msg_id = bot_msg.id.clone();
  let prompt = text;

  tauri::async_runtime::spawn(async move {
    stream_mock_reply(app_handle, state_arc, conv_id, msg_id, agent, prompt).await;
  });

  Ok(bot_msg)
}

#[tauri::command]
pub async fn tool_call_result(
  call_id: String,
  result: String,
  state: State<'_, Arc<AppState>>,
) -> Result<ToolCall, String> {
  let mut calls = state.tool_calls.lock().await;
  let call = calls.get_mut(&call_id).ok_or("Tool call not found")?;
  call.status = "done".to_string();
  call.result = Some(result);
  Ok(call.clone())
}

#[tauri::command]
pub async fn approval_resolve(
  approval_id: String,
  decision: String,
  state: State<'_, Arc<AppState>>,
) -> Result<ApprovalRequest, String> {
  if decision != "allow" && decision != "deny" {
    return Err("Decision must be 'allow' or 'deny'".to_string());
  }
  let mut approvals = state.approvals.lock().await;
  let approval = approvals.get_mut(&approval_id).ok_or("Approval not found")?;
  approval.decision = Some(decision);
  Ok(approval.clone())
}

#[tauri::command]
pub async fn secrets_get(key: String) -> Result<Option<String>, String> {
  use keyring::Entry;
  let entry = Entry::new("yukteva", &key).map_err(|e| e.to_string())?;
  match entry.get_password() {
    Ok(val) => Ok(Some(val)),
    Err(_) => Ok(None),
  }
}

#[tauri::command]
pub async fn secrets_set(key: String, value: String) -> Result<(), String> {
  use keyring::Entry;
  let entry = Entry::new("yukteva", &key).map_err(|e| e.to_string())?;
  entry.set_password(&value).map_err(|e| e.to_string())?;
  Ok(())
}
