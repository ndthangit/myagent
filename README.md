# Deep Agent Server + Aegra + React

Một agent server tự host gồm:

- **Deep Agents (Python)**: các agent chuyên biệt có tool, model và workspace riêng.
- **Aegra Agent Server**: API tương thích LangGraph, thread/run bền vững trên PostgreSQL; không cần LangSmith.
- **Redis Streams**: SSE và hàng đợi run bền vững.
- **Redis Pub/Sub**: fan-out request từ orchestrator đến specialist và fan-in kết quả về synthesis agent.
- **React + Vite**: giao diện chat, danh sách session đã lưu, lịch chạy agent và stream phản hồi theo thời gian thực.

## Kiến trúc

```text
Browser (React :3000)
        |
        | Agent Protocol / SSE
        v
Aegra API (:2026) ---- Redis Streams (SSE + durable run queue)
        |                         |
        v                         v
 Router agent  ---- Redis Pub/Sub ---- Specialist workers
        |              fan-out          | researcher (model riêng)
        |                               | analyst    (model riêng)
        |              fan-in           | coder      (model riêng)
        +--------- Synthesis agent <----+ writer     (model riêng)
                          |
                          +---- PostgreSQL (threads, messages, runs, checkpoints)
                          +---- Redis context cache (rebuildable, có TTL)
                          +---- isolated workspace volume
                           +---- Langfuse Web/Worker -> ClickHouse + MinIO
```

## Chạy nhanh bằng Docker

Yêu cầu: Docker Desktop hoặc Docker Engine có Compose.

1. Tạo file môi trường:

   ```powershell
   Copy-Item .env.example .env
   ```

2. Mở `.env`, thay `OPENAI_API_KEY=sk-...` bằng API key thật. Cấu hình model của từng vai trò trong `llm-config.toml`:

   ```dotenv
   [agents.orchestrator]
   model = "openai:gpt-4.1-mini"

   [agents.coder]
   model = "openai:gpt-4.1"
   ```

3. Khởi động toàn bộ stack:

   ```powershell
   docker compose up --build
   ```

4. Mở:

   - Chat UI: http://localhost:3000
   - Langfuse UI: http://localhost:3100
   - Aegra API docs: http://localhost:2026/docs
   - Health check: http://localhost:2026/health

Dừng stack bằng `docker compose down`. Dữ liệu hội thoại vẫn nằm trong Docker volume. Chỉ dùng `docker compose down -v` khi bạn chủ động muốn xóa toàn bộ dữ liệu.

Giao diện bên trái lấy danh sách từ Aegra `POST /threads/search`. Chọn một session sẽ hydrate messages và checkpoint state từ PostgreSQL, sau đó mọi câu hỏi tiếp theo tiếp tục trên cùng `thread_id`. Session đang mở được giữ trong `localStorage`, vì vậy reload trình duyệt không tạo hội thoại mới. Nút **Phiên mới** mới tạo UUID khác.

Trang **Lịch chạy agent** dùng cron scheduler của Aegra. Bạn có thể đặt lịch mỗi giờ, mỗi ngày, các ngày làm việc, mỗi tuần hoặc nhập biểu thức cron 5 phần. Lịch và lần chạy tiếp theo được lưu trong PostgreSQL; mỗi lần đến hạn tạo một session mới và giữ kết quả trong lịch sử. Tạo lịch qua UI không chạy agent ngay lập tức: lần chạy đầu tiên chỉ bắt đầu khi lịch đến hạn.

Context gửi cho orchestrator/specialist được cache trong Redis theo `session_uuid`. PostgreSQL checkpoint luôn là nguồn dữ liệu chuẩn; cache miss, hết TTL hoặc Redis tạm lỗi sẽ tự dựng lại context từ messages đã lưu, không làm mất hội thoại.

## Chạy ở chế độ phát triển

Yêu cầu: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 20+ và Docker cho PostgreSQL.

Terminal 1 — agent server:

```powershell
Copy-Item .env.example .env
# Điền OPENAI_API_KEY trong .env
uv sync --locked
docker compose up -d postgres redis specialist_worker
uv run aegra dev --no-db-check --app deep_agent_server.server:app
```

Terminal 2 — React:

```powershell
Set-Location frontend
npm install
npm run dev
```

UI dev chạy tại http://localhost:5173 và gọi Aegra tại http://localhost:2026.

## Cấu hình chính

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `LLM_CONFIG_FILE` | `llm-config.toml` | File model và endpoint của mọi agent |
| `OPENAI_API_KEY` | tùy provider | Secret được tham chiếu bởi `api_key_env` |
| `LOCAL_LLM_API_KEY` | tùy endpoint | Ví dụ secret cho LLM nội bộ |
| `PORT` | `2026` | Cổng Aegra API |
| `FRONTEND_PORT` | `3000` | Cổng giao diện khi chạy Compose |
| `PUBLIC_AGENT_API_URL` | `http://localhost:2026` | URL Aegra mà trình duyệt truy cập |
| `LANGSMITH_TRACING` | `false` | Giữ LangSmith tracing ở trạng thái tắt |
| `REDIS_STREAM_PREFIX` | `aegra:sse:` | Prefix của stream cho từng run |
| `REDIS_STREAM_MAX_EVENTS` | `10000` | Số event tối đa giữ lại trên mỗi stream |
| `REDIS_STREAM_TTL_SECONDS` | `600` | Thời gian giữ stream sau event cuối |
| `REDIS_WORKER_STREAM_KEY` | `aegra:jobs:stream` | Stream hàng đợi run |
| `REDIS_WORKER_GROUP` | `aegra-workers` | Consumer group của worker |
| `WORKER_COUNT` | `2` | Số vòng lặp worker trên mỗi container worker |
| `N_JOBS_PER_WORKER` | `4` | Số run song song trên mỗi vòng lặp worker |
| `REDIS_AGENT_CHANNEL_PREFIX` | `agents` | Prefix channel Pub/Sub giữa các agent |
| `SPECIALIST_MAX_CONCURRENCY` | `4` | Task specialist song song trên mỗi container |
| `SPECIALIST_RESPONSE_TIMEOUT_SECONDS` | `180` | Thời gian orchestrator chờ specialist |
| `SPECIALIST_CLAIM_TTL_SECONDS` | `600` | TTL khóa chống xử lý trùng giữa các replica |
| `CRON_ENABLED` | `true` | Bật scheduler chạy các lịch đã lưu |
| `CRON_POLL_INTERVAL_SECONDS` | `60` | Chu kỳ kiểm tra lịch đến hạn; run có thể trễ tối đa khoảng thời gian này |
| `CRON_MAX_PER_USER` | `100` | Số lịch tối đa của mỗi người dùng; `0` để bỏ giới hạn |
| `AGENT_WORKSPACE_PREFIX` | `agent-workspaces` | Namespace gốc của workspace |
| `AGENT_SESSION_CONTEXT_CACHE_ENABLED` | `true` | Bật cache context hội thoại trong Redis |
| `AGENT_SESSION_CONTEXT_CACHE_PREFIX` | `agents:session-context:` | Prefix key cache theo session UUID |
| `AGENT_SESSION_CONTEXT_CACHE_TTL_SECONDS` | `604800` | TTL cache context (7 ngày); state PostgreSQL không bị xóa theo TTL này |
| `AGENT_SESSION_CONTEXT_MAX_CHARS` | `20000` | Giới hạn context render đưa vào mỗi lượt orchestration |

Khi deploy lên máy chủ, đặt `PUBLIC_AGENT_API_URL` thành URL công khai của Aegra trước khi build frontend. Đồng thời cập nhật `http.cors.allow_origins` trong `aegra.json` thành domain frontend thật.

## Tùy biến agent

- Graph: `src/deep_agent_server/graph.py`
- Model và LLM API: `llm-config.toml`
- Model factory: `src/deep_agent_server/llm_factory.py`
- Registry và model specialist: `src/deep_agent_server/agent_registry.py`
- Pub/Sub dispatcher: `src/deep_agent_server/pubsub_dispatcher.py`
- Specialist worker: `src/deep_agent_server/specialist_worker.py`
- System prompt: `src/deep_agent_server/prompts.py`
- Custom tools: `src/deep_agent_server/tools.py`
- Cấu hình Aegra: `aegra.json`
- React UI: `frontend/src/App.tsx`

Thêm agent mới bằng cách khai báo agent trong `SPECIALISTS`, thêm tên vào schema route và thêm bảng `[agents.<name>]` trong `llm-config.toml`. Mỗi specialist được tạo bằng `create_deep_agent`; tool `get_current_time` là ví dụ để thêm tool nghiệp vụ riêng cho từng agent.

## Kết nối LLM nội bộ OpenAI-compatible

Model factory hỗ trợ OpenAI, Ollama, vLLM, LM Studio, LocalAI hoặc gateway nội bộ có API tương thích `POST /v1/chat/completions`. Model và URL API được cấu hình tập trung trong `llm-config.toml`; secret vẫn nằm trong `.env`.

```toml
[defaults]
base_url = "http://host.docker.internal:11434/v1"
api_key_env = "LOCAL_LLM_API_KEY"
timeout_seconds = 120
max_retries = 2

[agents.orchestrator]
model = "qwen2.5:14b"
temperature = 0.0
structured_method = "json_schema"
skills_mode = "configured"
skills = ["orchestrator-routing"]
system_prompt = """Route each request to the smallest useful specialist set."""

[agents.researcher]
model = "llama3.1:8b"
skills_mode = "configured"
skills = ["research-evidence"]
system_prompt = """Research the task and separate facts from assumptions."""

[agents.analyst]
model = "qwen2.5:14b"

[agents.coder]
model = "qwen2.5-coder:14b"
skills_mode = "configured"
skills = ["software-implementation"]
system_prompt = """Design and implement precise, tested software changes."""

[agents.writer]
model = "llama3.1:8b"

[agents.synthesis]
model = "qwen2.5:14b"
skills_mode = "configured"
skills = ["result-synthesis"]
system_prompt = """Combine specialist reports into one direct final answer."""
```

Secret tương ứng trong `.env`:

```dotenv
LOCAL_LLM_API_KEY=local-not-required
```

Mỗi role có thể ghi đè `model`, `base_url`, `api_key_env`, `timeout_seconds`, `max_retries`, `temperature`, `headers`, `extra_body`, `description`, `system_prompt`, `skills` và `skills_mode`. Trong Docker, `host.docker.internal` trỏ về máy host; với LLM trong cùng Compose network, dùng tên service như `http://vllm:8000/v1`.

`skills_mode` có ba giá trị:

- `configured`: chỉ dùng đúng skill trong mảng `skills` của role; đây là mặc định khi role có khai báo `skills`.
- `managed`: bỏ qua mảng TOML và dùng assignment được quản lý qua Skill API.
- `merge`: kết hợp danh sách TOML với assignment từ Skill API.

File mẫu gắn bộ skill tách biệt: orchestrator dùng `orchestrator-routing`, researcher dùng `research-evidence`, analyst dùng `risk-analysis`, coder dùng `software-implementation`, writer dùng `clear-writing`, và synthesis dùng `result-synthesis`. Danh sách rỗng `skills = []` cùng `skills_mode = "configured"` có nghĩa agent không nhận skill nào.

Router cần structured output. Đặt `structured_method` thành `json_schema`, `function_calling` hoặc `json_mode` tùy model server. Specialist Deep Agents cần model hỗ trợ tool calling để sử dụng filesystem và custom tools. Các biến môi trường cũ như `CODER_MODEL` và `CODER_OPENAI_BASE_URL` vẫn có thể ghi đè file khi cần deploy đặc biệt.

Sau khi sửa `llm-config.toml`, restart các process đang giữ model router/synthesis trong bộ nhớ:

```powershell
docker compose restart deep_agent_server agent_worker specialist_worker
```

## MCP riêng cho từng agent

MCP được khai báo một lần trong catalog `[mcp_servers.<name>]`, nhưng không tự động cấp cho mọi agent. Mỗi specialist chỉ nhận đúng các server nằm trong `mcp_servers` của role đó. Danh sách rỗng có nghĩa agent không kết nối MCP nào.

```toml
# Catalog dùng chung; secret chỉ tham chiếu tên biến môi trường.
[mcp_servers.product_docs]
enabled = true
url = "http://product-docs-mcp:8000/mcp"
auth_env = "PRODUCT_DOCS_MCP_TOKEN"

[mcp_servers.code_tools]
enabled = true
command = "python"
args = ["-m", "company_code_mcp"]
env_from = { CODE_API_KEY = "CODE_MCP_API_KEY" }

[agents.researcher]
mcp_servers = ["product_docs"]
mcp_failure_mode = "error"

[agents.coder]
mcp_servers = ["product_docs", "code_tools"]
mcp_failure_mode = "error"

[agents.analyst]
mcp_servers = []

[agents.writer]
mcp_servers = []
```

Các trường catalog được hỗ trợ:

- HTTP/Streamable HTTP: `url`, `headers`, `headers_env`, `auth_env`.
- Stdio: `command`, `args`, `env`, `env_from`. Command phải tồn tại bên trong image `specialist_worker`.
- `enabled = false` giữ cấu hình mẫu nhưng không cho phép agent sử dụng.
- `mcp_failure_mode = "error"` làm task thất bại khi MCP được gán nhưng không kết nối được; `"ignore"` cho phép agent tiếp tục mà không có MCP đó.
- `${ROLE}_MCP_SERVERS` có thể ghi đè danh sách bằng chuỗi phân cách dấu phẩy, ví dụ `CODER_MCP_SERVERS=product_docs,code_tools`.
- `${ROLE}_MCP_FAILURE_MODE` ghi đè chế độ lỗi của riêng role.

Với nhiều server, tool được tự động namespace theo tên catalog, ví dụ `product_docs_search`. Orchestrator và synthesis hiện là các node model chuyên route/compose, không phải tool-loop; vì vậy MCP được nạp cho các specialist Deep Agent (`researcher`, `analyst`, `coder`, `writer`). Giữ `mcp_servers = []` cho orchestrator/synthesis.

Project dùng MCP adapter chính thức qua `langchain[mcp]`. Tool discovery chỉ chạy nếu role có ít nhất một MCP được gán; agent không có MCP không khởi tạo FastMCP hay mở kết nối.

## Tạo và quản lý skill

Skill tuân theo Agent Skills/Deep Agents: mỗi skill có `SKILL.md` chứa `name`, `description` trong YAML frontmatter, phần hướng dẫn và tài nguyên tùy chọn trong `references/`, `scripts/` hoặc `assets/`. Nội dung đầy đủ chỉ được agent đọc khi mô tả skill phù hợp yêu cầu.

Catalog skill được giữ trong volume `agent_skills`. Các endpoint quản trị:

| Method | Endpoint | Chức năng |
|---|---|---|
| `GET` | `/admin/skills` | Liệt kê skill |
| `POST` | `/admin/skills` | Tạo skill |
| `GET` | `/admin/skills/{name}` | Đọc chi tiết |
| `PUT` | `/admin/skills/{name}` | Cập nhật và tăng version |
| `DELETE` | `/admin/skills/{name}` | Xóa skill |
| `PUT` | `/admin/skills/{name}/agents/{agent}` | Gắn skill vào agent |
| `DELETE` | `/admin/skills/{name}/agents/{agent}` | Gỡ skill khỏi agent |
| `GET` | `/admin/skills/agents/{agent}/assigned` | Skill đang bật của agent |

Ví dụ tạo skill và gắn thẳng vào `coder`:

```powershell
$headers = @{ "X-Skill-Admin-Token" = "change-this-token" }
$body = @{
  name = "review-python"
  description = "Review Python code for correctness and maintainability."
  instructions = "Review the requested Python code. Report concrete findings with file and line references."
  assigned_agents = @("coder")
  resources = @{
    "references/checklist.md" = "# Checklist`n- Correctness`n- Tests`n- Security"
  }
} | ConvertTo-Json -Depth 5

Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:2026/admin/skills `
  -Headers $headers `
  -ContentType "application/json" `
  -Body $body
```

Đặt `SKILL_ADMIN_TOKEN` trong `.env` khi server không chỉ chạy cục bộ. Worker đọc catalog ở đầu mỗi task, sao chép đúng các skill được gắn vào workspace của specialist rồi truyền `skills=["/skills/"]` cho Deep Agent. Vì vậy thay đổi skill có hiệu lực từ task kế tiếp, không cần restart worker; agent khác và session khác không ghi vào catalog gốc.

Role `orchestrator` và `synthesis` nhận nội dung skill trực tiếp trong system prompt; specialist nhận đúng thư mục skill của role qua Deep Agents. Các built-in skill được seed một lần vào catalog. Với `skills_mode = "configured"`, TOML là allowlist có thẩm quyền nên thao tác attach qua API không làm skill có hiệu lực cho role đó; chuyển sang `managed` hoặc `merge` nếu muốn quản lý assignment động qua API. Nội dung, trạng thái bật/tắt và tài nguyên của skill vẫn được quản lý qua cùng API.

## Container sandbox cho specialist

Mặc định specialist tiếp tục dùng `FilesystemBackend` và không có shell. Khi bật `AGENT_SANDBOX_BACKEND=container`, các role trong `AGENT_SANDBOX_ROLES` dùng container dùng một lần thông qua `ContainerSandboxBackend`; lúc đó Deep Agents mới expose tool `execute`. LLM loop và secret vẫn ở worker, còn filesystem/lệnh chạy trong container non-root, read-only, `network=none`, drop toàn bộ capability, có CPU/RAM/PID/disk/time limits.

`specialist_worker` không truy cập Docker socket. Chạy manager hẹp trên máy có Docker/Podman CLI và daemon đang hoạt động. Ví dụ PowerShell cho local development:

```powershell
$env:SANDBOX_MANAGER_BIND = "0.0.0.0"
$env:SANDBOX_MANAGER_TOKEN = "replace-with-a-long-random-local-token"
$env:SANDBOX_RUNTIME_BINARY = "docker"
.\.venv\Scripts\python.exe -m deep_agent_server.sandbox_manager
```

Sau đó đặt cùng token trong `.env`:

```dotenv
AGENT_SANDBOX_BACKEND=container
AGENT_SANDBOX_ROLES=coder
AGENT_SANDBOX_REQUIRED=true
SANDBOX_MANAGER_ENDPOINT=tcp://host.docker.internal:8090
SANDBOX_MANAGER_TOKEN=replace-with-a-long-random-local-token
```

Manager pull image `python:3.12-slim-bookworm` ở lần chạy đầu nếu máy chưa có image. Production phải pin `SANDBOX_IMAGE_DEFAULT`/`SANDBOX_IMAGE_CODER` bằng digest. RPC MVP dùng TCP + shared token, chỉ phù hợp trên host/network tin cậy; bổ sung mTLS hoặc Unix socket trước khi expose qua network production. Manager lỗi sẽ fail closed, không chạy command trong worker. Thiết kế, hardening và rollout checklist nằm trong `docs/sandbox-integration-plan.md`.

## Redis Pub/Sub giữa các agent

Router agent tạo tối đa một task cho mỗi specialist. Orchestrator subscribe response channel trước, sau đó publish đồng thời đến các channel `agents:requests:<agent>`. Mỗi request có `request_id` và mỗi task có `task_id`; synthesis chỉ nhận kết quả khớp correlation ID của run hiện tại.

Redis Pub/Sub phát message đến mọi subscriber, vì vậy mỗi specialist replica dùng `SET NX` trên `agents:claims:<task_id>` để chỉ một replica thực thi. Pub/Sub là transport thời gian thực và không lưu message khi không có subscriber. Dispatcher vì thế kiểm tra subscriber trước khi publish và trả lỗi rõ ràng nếu agent vắng mặt hoặc timeout. Redis Streams vẫn chịu trách nhiệm về độ bền của run Aegra bên ngoài.

Mỗi cuộc chat có một `session_uuid` dùng chung cho orchestrator, specialist và synthesis. Từ UUID này, hệ thống tạo `agent_thread_id = UUIDv5(session_uuid, agent_name)`, nên `researcher`, `analyst`, `coder` và `writer` chạy trên các logical thread riêng nhưng vẫn cùng thuộc một session. Payload task chứa cả mục tiêu/context chung của session và nhiệm vụ riêng; worker đưa hai UUID vào runtime config và prompt để agent biết rõ nó đang xử lý phần nào của session.

## Langfuse tracing theo session

Toàn bộ một phiên chat được gộp vào đúng một Langfuse trace. `trace_id` được tạo xác định từ `session_uuid`, sau đó truyền qua Redis Pub/Sub cùng task. Router, bước dispatch, từng specialist và synthesis là các observation riêng; callback LangChain ghi LLM/tool spans, token và latency bên dưới. Các specialist chạy ở process khác vẫn nối vào observation dispatch bằng W3C `parent_span_id`.

Bản Compose đã chứa Langfuse self-hosted, worker, PostgreSQL riêng, Redis riêng, ClickHouse và MinIO. Project cùng API key được khởi tạo tự động nên agent có thể gửi trace ngay khi stack healthy. Cấu hình phát triển tối thiểu trong `.env`:

```dotenv
LANGFUSE_TRACING_ENABLED=true
LANGFUSE_PUBLIC_URL=http://localhost:3100
LANGFUSE_INTERNAL_BASE_URL=http://langfuse-web:3000
LANGFUSE_SELF_HOST_PUBLIC_KEY=pk-lf-local-deep-agent
LANGFUSE_SELF_HOST_SECRET_KEY=sk-lf-local-deep-agent
LANGFUSE_INIT_USER_EMAIL=admin@local.dev
LANGFUSE_INIT_USER_PASSWORD=change-this-langfuse-password
```

Đăng nhập tại `http://localhost:3100` bằng tài khoản init ở trên. Hãy thay toàn bộ secret `LANGFUSE_*` có chữ `change` trong `.env` trước khi mở cổng ra ngoài máy local. Langfuse core Compose cần tài nguyên đáng kể; tài liệu chính thức khuyến nghị tối thiểu khoảng 4 CPU, 16 GiB RAM và 100 GiB disk cho một VM thử nghiệm.

Agent container luôn gọi URL nội bộ; `LANGFUSE_BASE_URL=http://localhost:3100` chỉ dành cho lúc chạy Python trực tiếp trên host. Khi `LANGFUSE_TRACING_ENABLED=false`, tracing là no-op và không làm gián đoạn agent. Giữ `OTEL_TARGETS=""` nếu chỉ dùng integration này để tránh export trùng cùng một LLM span qua cấu hình OTEL tổng quát của Aegra.

## Redis Streams và SSE

Mỗi run dùng một stream có key dạng `aegra:sse:<run_id>`. Agent ghi event bằng `XADD`; mỗi kết nối SSE đọc độc lập bằng `XREAD`, không dùng consumer group nên nhiều trình duyệt đều nhận được cùng một event. Khi client reconnect với `Last-Event-ID`, server dùng `XRANGE` để phát lại phần còn thiếu. Stream được trim gần đúng theo `REDIS_STREAM_MAX_EVENTS` và tự hết hạn theo `REDIS_STREAM_TTL_SECONDS`.

Redis trong Compose bật AOF với `appendfsync everysec`. Payload SSE và hàng đợi run đi qua Redis Streams; giao tiếp trực tiếp giữa orchestrator và specialist dùng Pub/Sub.

Hàng đợi run cũng dùng Redis Streams consumer group. API ghi run bằng `XADD`; worker nhận bằng `XREADGROUP` và chỉ `XACK` sau khi xử lý. Delivery bị treo được worker khác nhận lại bằng `XAUTOCLAIM`; lease/heartbeat trong PostgreSQL tiếp tục ngăn hai worker thực thi cùng một run. API chạy với `WORKER_COUNT=0`, còn service `agent_worker` xử lý nền độc lập.

Có thể tăng số container worker mà không mở thêm cổng HTTP:

```powershell
docker compose up --build --scale agent_worker=3 --scale specialist_worker=3
```

Mỗi cửa sổ chat tạo một `session_uuid` riêng và dùng server-side queue. Specialist workspace được ánh xạ thành đường dẫn bất biến theo hash của `(user_id, assistant_id, agent_thread_id, agent)`. Hai session hoặc hai specialist không thể dùng nhầm thư mục; các replica cùng xử lý một session vẫn nhìn thấy đúng workspace qua volume `agent_workspaces`.

## Kiểm tra build

```powershell
uv run python -m compileall -q src
uv run python -m unittest discover -s tests -v
Set-Location frontend
npm run build
```

Không cần `LANGSMITH_API_KEY`; thread, run và checkpoint do Aegra/PostgreSQL quản lý trong hạ tầng của bạn.
