# Kế hoạch tích hợp container sandbox cho hệ thống Deep Agent

> Trạng thái: MVP application-side và Docker/Podman manager đã được triển khai; các phase hardening, gVisor, mTLS, egress allowlist và production canary vẫn là kế hoạch.
>
> Mục tiêu: cô lập filesystem và shell/code execution của từng task specialist bằng container dùng một lần, không yêu cầu KVM. Vòng lặp LLM, Redis, Langfuse và MCP đáng tin cậy tiếp tục chạy ở control plane.

## 1. Quyết định kiến trúc

### Lựa chọn đề xuất

- Dùng OCI container sandbox thông qua **rootless Docker Engine** hoặc **rootless Podman**.
- Mỗi task specialist được cấp một container sạch; container bị hủy sau task.
- Trên Linux production, có thể dùng **gVisor `runsc` với platform `systrap`** để tăng cách ly syscall mà vẫn không cần KVM.
- `specialist_worker` vẫn claim task từ Redis, tạo Deep Agent và gọi LLM như hiện tại.
- Thay `FilesystemBackend` bằng `ContainerSandboxBackend`, triển khai giao thức `deepagents.backends.sandbox.BaseSandbox`.
- Chỉ `sandbox-manager` được nói chuyện với container runtime. Không mount Docker/Podman socket vào API, agent worker hoặc container sandbox.
- Sandbox mặc định không có network, không có secret, không chạy privileged và không bind-mount workspace host.

Luồng mục tiêu:

```text
Browser/API
    |
    v
Aegra + orchestrator --Redis Pub/Sub--> specialist_worker
                                            |
                                            | ContainerSandboxBackend
                                            v
                                     sandbox-manager
                                            |
                           dedicated rootless Docker/Podman API
                                            |
                           one task / one disposable container
                                            |
                              shell + filesystem + user code
```

### Runtime theo môi trường

| Môi trường | Runtime đề xuất | Ghi chú |
|---|---|---|
| Windows development | Docker Desktop | Không cần `/dev/kvm`; chỉ dùng cho dev/test, không xem là ranh giới multi-tenant production |
| Linux development/CI | Rootless Docker hoặc Podman | Chạy contract/integration tests |
| Linux production cơ bản | Dedicated rootless Docker/Podman daemon | Cần cgroup v2, seccomp và AppArmor/SELinux phù hợp |
| Linux production hardened | Docker/containerd + gVisor `runsc`/`systrap` | Không cần KVM; cần kiểm tra tương thích workload và benchmark overhead |

### Vì sao không chạy toàn bộ specialist trong sandbox ngay

- API key LLM, Redis và Langfuse không đi vào môi trường thực thi code không tin cậy.
- Không phải khởi động toàn bộ Python/LangChain stack cho mỗi task.
- Giữ nguyên Redis correlation, tracing và phần lớn `specialist_worker.py`.
- Tập trung ranh giới ở phần rủi ro cao nhất: lệnh shell, dependency, file và code do model/user tạo.
- Có thể rollout theo từng role và tắt capability `execute` mà không đổi orchestration protocol.

Đây không phải ranh giới cho tool chạy trực tiếp trong process worker. MCP stdio và Python tool phải được coi là trusted, bị tắt, hoặc được bọc để chạy qua sandbox.

## 2. Mức bảo vệ và giới hạn

Container sandbox **dùng chung kernel với host runtime**, nên không mạnh bằng microVM. Rootless mode giảm hậu quả khi daemon/runtime bị khai thác; gVisor thêm một application kernel để giảm bề mặt syscall trực tiếp tới host. Dù vậy, production vẫn phải vá host kernel, runtime, gVisor và image thường xuyên.

Phương án này phù hợp khi:

- Mục tiêu chính là ngăn agent đọc file/secret host, giới hạn tài nguyên và dọn sạch môi trường sau task.
- Workload là code build/test thông thường, không yêu cầu kernel module, privileged container hay nested container runtime.
- Có thể chấp nhận shared-kernel threat model.

Không nên coi phương án này đủ cho hostile multi-tenant có yêu cầu cách ly tương đương VM nếu chưa có security review và adversarial testing phù hợp.

## 3. Hiện trạng và điểm chèn

### Hiện trạng repository

- `graph.py` fan-out task tới specialist qua Redis Pub/Sub rồi fan-in để synthesis.
- `specialist_worker.py` claim mỗi `task_id` bằng Redis `SET NX`, tạo workspace theo session/agent, materialize skill, nạp MCP tool rồi gọi `create_deep_agent`.
- Backend hiện tại là `FilesystemBackend(root_dir=workspace, virtual_mode=True)`. Nó giới hạn đường dẫn logic nhưng không phải sandbox thực thi.
- Workspace specialist nằm trên volume dùng chung và được định danh bằng hash của user, assistant, thread và agent.
- Compose có thể scale nhiều `specialist_worker`; các replica cùng nhìn thấy volume workspace.
- `AgentTaskEnvelope` và `AgentResultEnvelope` đang ở schema version 3; trạng thái kết quả gồm `ok`/`error`.
- MCP được discovery và gọi trong process `specialist_worker`; cấu hình hiện tại chưa gán MCP server nào cho specialist.

### Điểm tích hợp

Thay việc khởi tạo backend trong `SpecialistWorker._claim_and_process` bằng factory:

```text
filesystem mode -> FilesystemBackend (hành vi hiện tại, không có execute)
container mode  -> ContainerSandboxBackend -> sandbox-manager -> container
```

`BaseSandbox` đã cung cấp các thao tác file dựa trên primitive `execute`. Implementation mới cần cung cấp:

- `id`
- `execute` / `aexecute`
- `upload_files`
- `download_files`
- lifecycle `close`/`destroy` do ứng dụng bổ sung

Khi backend thỏa `SandboxBackendProtocol`, Deep Agents sẽ cung cấp tool `execute`. Đây là capability mới có chủ ý và phải được khóa theo role/policy.

## 4. Phạm vi

### Trong phạm vi bản đầu

- Sandbox filesystem và shell/code execution của specialist.
- Một container sạch cho một task.
- Image bất biến, pin bằng digest và chạy read-only.
- Đồng bộ workspace vào/ra container theo manifest; không bind-mount host workspace.
- CPU, memory, PID, disk, process, time và output limits.
- Rootless runtime và user namespace khi môi trường hỗ trợ.
- Drop toàn bộ Linux capabilities, `no-new-privileges`, seccomp và LSM profile.
- Network default-deny.
- Guest/container không nhận secret dài hạn.
- Audit log, metrics, feature flag, canary và rollback.

### Ngoài phạm vi bản đầu

- Chạy orchestrator, synthesis, Redis, PostgreSQL hoặc Langfuse trong sandbox.
- Đưa LLM inference vào sandbox.
- Sandbox MCP tool đang chạy ở host.
- Docker-in-Docker, privileged build, host PID/IPC/network namespace.
- GPU/device passthrough.
- Internet tự do trong sandbox.
- Container sống xuyên nhiều task hoặc dùng chung giữa tenant.
- Kubernetes migration.

## 5. Threat model và bất biến bảo mật

### Tài sản cần bảo vệ

- Secret của LLM, MCP, Redis, PostgreSQL, Langfuse và skill admin.
- Workspace của user/session/agent khác.
- Host filesystem, runtime socket, control plane và internal network.
- Tính sẵn sàng của host trước fork bomb, memory pressure, disk/output/network flood.

### Input không tin cậy

- Prompt và file do user cung cấp.
- Lệnh do model sinh ra.
- Repository/dependency được tải vào workspace.
- Stdout/stderr, archive, symlink và file do sandbox tạo.

### Bất biến

1. Agent/API/worker không có Docker socket, Podman socket hay quyền tạo container.
2. Sandbox không privileged, không host namespace, không host device và không capability.
3. Sandbox chạy bằng UID/GID không phải root, kể cả bên trong container nếu image cho phép.
4. Một task không đọc/ghi workspace của task, session hoặc tenant khác.
5. Sandbox không thấy environment/secret của worker hoặc manager.
6. Sandbox không kết nối Redis/PostgreSQL/Langfuse/control plane.
7. Root filesystem read-only; chỉ `/workspace` và `/tmp` được ghi với quota.
8. Mọi task có deadline cứng; timeout/cancel/crash đều dẫn tới kill và remove container.
9. Import/export chặn traversal, symlink escape, hardlink, device node và archive bomb.
10. Manager fail phải **fail closed**; không thực thi command trên host để fallback.

## 6. Thành phần cần bổ sung

### 6.1 `ContainerSandboxBackend`

Backend Python trong ứng dụng có trách nhiệm:

- Tạo sandbox theo `task_id`, role, image profile, resource/network policy và deadline.
- Chuyển command tới manager và map kết quả về `ExecuteResponse`.
- Upload/download file theo batch, có checksum và giới hạn.
- Dùng async I/O thật để không block event loop của specialist worker.
- Hủy sandbox idempotent trong `finally`, kể cả khi LLM/tool/cancellation lỗi.
- Không log raw environment, file content hoặc command output mặc định.

Backend không được gọi runtime socket trực tiếp. Mọi thao tác container đi qua manager có API hẹp và policy server-side.

### 6.2 `sandbox-manager`

Service nhỏ, tách khỏi API/worker. Manager có thể chạy trên host hoặc node sandbox riêng dưới một service account không đặc quyền.

API tối thiểu:

```text
CreateSandbox(request) -> sandbox_id, expires_at
Exec(sandbox_id, command, timeout, output_limit) -> exit_code, output, truncated
Upload(sandbox_id, files/stream, manifest)
Download(sandbox_id, paths/manifest) -> files/stream
Cancel(sandbox_id)
DestroySandbox(sandbox_id)
GetSandbox(sandbox_id) -> state, usage
Health/Ready
```

Yêu cầu:

- gRPC hoặc HTTP/2 nội bộ với mTLS; Unix socket nếu worker và manager cùng host.
- Idempotency key là `task_id`; retry không tạo hai container.
- AuthZ theo service identity, không dựa vào path/user ID tùy ý từ client.
- Server-side policy quyết định image, runtime, network, mounts và quota; client không truyền raw Docker options.
- Giới hạn request/message/file/output ngay tại transport.
- State machine: `creating -> ready -> busy -> stopping -> destroyed`, kèm `failed`.
- TTL/reaper độc lập với worker để dọn container orphan.

### 6.3 Dedicated rootless runtime

- Dùng một Docker/Podman daemon/socket riêng cho sandbox, không dùng daemon đang chạy control plane nếu có thể.
- Manager là client duy nhất có quyền vào socket.
- Runtime storage nằm trên volume/partition riêng có quota.
- Không expose runtime API qua public TCP.
- Không mount runtime socket vào chính sandbox.
- Trên Linux hardened, cấu hình OCI runtime `runsc` với `systrap`; giữ `runc` như compatibility mode có kiểm soát.

Rootless mode cần cấu hình subuid/subgid và cgroup v2/user delegation đúng. CI phải kiểm tra resource limit thực sự được enforce, không chỉ nhận config thành công.

### 6.4 Image pipeline

Tạo image profile tối thiểu:

- `sandbox-base`: POSIX shell, coreutils, CA bundle và sandbox helper.
- `sandbox-python`: base + Python/tooling đã pin.
- `sandbox-node`: base + Node/tooling đã pin, nếu cần.

Quy tắc image:

- Pin bằng digest; không dùng floating `latest` ở production.
- Chạy user non-root, không có sudo, daemon hay SSH.
- Không chứa secret hoặc credential baked-in.
- SBOM, vulnerability scan, signature/provenance và quy trình rollback.
- Package cache chỉ được cung cấp qua proxy read-only có policy, không mount cache host writable.

## 7. Cấu hình container bắt buộc

Baseline tương đương các option OCI/Docker sau; manager phải tạo chúng bằng API, không ghép shell command:

```text
read_only = true
user = non-root UID:GID
privileged = false
cap_drop = ALL
no_new_privileges = true
network = none
pid_mode = private
ipc_mode = private
uts_mode = private
user_namespace = enabled/rootless
seccomp = default hoặc profile hẹp hơn
apparmor/selinux = sandbox profile
tmpfs /tmp = noexec,nosuid,nodev,size=...
tmpfs /workspace = nosuid,nodev,size=...
memory, memory-swap, cpus, pids-limit, ulimits = bounded
```

Không cho phép:

- `--privileged`
- `--network=host`, `--pid=host`, `--ipc=host`
- `CAP_SYS_ADMIN`, `CAP_SYS_PTRACE`, `CAP_NET_ADMIN` hoặc `--cap-add`
- mount `/`, `/proc` host, `/sys` host, runtime socket hoặc device host
- custom seccomp unconfined/AppArmor unconfined
- user-supplied image hoặc raw runtime flags trong bản đầu

## 8. Lifecycle một task

1. Orchestrator publish task như hiện tại.
2. Specialist worker claim `task_id`.
3. Worker acquire **workspace lease** theo `(user_id, assistant_id, agent_thread_id, agent)`. Claim hiện tại chỉ chống cùng task chạy hai lần, chưa chống hai task khác nhau ghi đồng thời cùng workspace.
4. Worker materialize skill vào staging workspace.
5. Backend gọi `CreateSandbox`; manager resolve policy và image digest theo role.
6. Manager tạo container với rootfs read-only, no network, hard quotas và TTL.
7. Backend upload workspace/skill theo manifest vào writable area của container.
8. `create_deep_agent` chạy ở worker; file operation và `execute` đi qua sandbox backend.
9. Khi agent hoàn tất, backend download file thay đổi vào staging directory host.
10. Host validate path/type/size/checksum rồi commit workspace atomically.
11. Worker publish `AgentResultEnvelope` như hiện tại.
12. Trong `finally`, manager kill/remove container và temporary volume; worker release workspace lease.

Nếu task lỗi/timeout, mặc định không commit workspace thay đổi. Artifact chẩn đoán chỉ được giữ trong storage riêng, đã scrub, có quyền truy cập và TTL rõ ràng.

## 9. Workspace và file transfer

### Mô hình

- Workspace host hiện tại tiếp tục là source of truth ở giai đoạn đầu.
- Không bind-mount workspace host vào container.
- Mỗi task nhận bản copy riêng; chỉ export delta sau khi hoàn tất.
- File commit dùng staging + atomic rename.
- `/skills` chỉ đọc đối với agent và không commit thay đổi ngược lại.

### Validation

- Manifest chứa relative path chuẩn hóa, type, size, mode cho phép và SHA-256.
- Bản đầu từ chối symlink, hardlink, device, FIFO, socket và setuid/setgid.
- Giới hạn tổng bytes, số file, độ sâu path, độ dài tên và sparse-file apparent/real size.
- Không giải nén archive nếu chưa validate từng entry.
- Download vào directory mới do manager tạo; không ghi trực tiếp theo path do sandbox cung cấp.
- Container name, volume name và storage key lấy từ server-generated ID, không từ raw user input.

### Workspace lease

Dùng Redis lease với owner token, TTL và heartbeat. Release bằng compare-and-delete. Nếu worker chết, task mới chỉ tiếp tục sau khi lease hết hạn hoặc reaper xác nhận sandbox cũ đã bị hủy.

## 10. Network và secret

### Phase đầu: `network=none`

LLM loop và MCP chạy ở worker nên sandbox không cần network cho chức năng lõi. Command cần internet phải thất bại rõ ràng với policy reason.

### Phase sau: egress allowlist

Nếu coder cần package registry/source host:

- Dùng network riêng của sandbox manager, không attach vào Compose network của control plane.
- Default DROP; chặn private, loopback, link-local, metadata và control-plane CIDR.
- Chỉ cho DNS qua resolver kiểm soát và domain/IP/port allowlist.
- Có DNS rebinding protection, byte/request/rate limits và audit.
- Ưu tiên package/artifact proxy nội bộ read-only.
- Không inject credential dài hạn. Nếu bắt buộc, broker phát token scope hẹp, TTL ngắn.

MCP HTTP/stdio tiếp tục ở host trong bản đầu. Stdio MCP có thể thực thi command nên chỉ cho server trusted; phase sau có thể chạy MCP process trong sandbox riêng.

## 11. Resource policy baseline

Các giá trị sau dùng để bắt đầu benchmark, chưa phải production sizing cuối cùng:

| Hạng mục | Baseline | Khi vượt |
|---|---:|---|
| CPU | 1 CPU | cgroup throttle |
| RAM | 512 MiB | OOM kill sandbox, trả resource error |
| Memory + swap | 512 MiB | không cho vượt hard limit |
| Writable storage | 2 GiB | command lỗi, không làm đầy runtime disk |
| PID | 256 | từ chối fork mới |
| Open files | 1.024 | syscall lỗi |
| Một command | 120 giây | kill process group/container nếu cần |
| Toàn task | 165 giây | cancel + remove, nhỏ hơn dispatcher 180 giây |
| Stdout + stderr/command | 2 MiB inline | truncate/offload có hard cap |
| Workspace import/export | 256 MiB | từ chối trước transfer |
| Số file | 10.000 | từ chối manifest |

Docker/Podman mặc định không tự giới hạn tài nguyên đầy đủ; manager bắt buộc đặt explicit limits và CI phải chứng minh chúng có hiệu lực.

## 12. Cấu hình dự kiến

```dotenv
AGENT_SANDBOX_BACKEND=filesystem        # filesystem | container
AGENT_SANDBOX_REQUIRED=false            # production role sandboxed: true
AGENT_SANDBOX_ROLES=coder

SANDBOX_MANAGER_ENDPOINT=tcp://host.docker.internal:8090
SANDBOX_RUNTIME=docker                   # docker | podman
SANDBOX_OCI_RUNTIME=runc                 # runc | runsc
SANDBOX_GVISOR_PLATFORM=systrap          # không cần KVM
SANDBOX_PROFILE_DEFAULT=base
SANDBOX_PROFILE_CODER=python

SANDBOX_TASK_TIMEOUT_SECONDS=165
SANDBOX_COMMAND_TIMEOUT_SECONDS=120
SANDBOX_MEMORY_MIB=512
SANDBOX_CPU_LIMIT=1.0
SANDBOX_PIDS_LIMIT=256
SANDBOX_DISK_MIB=2048
SANDBOX_NETWORK_MODE=none                # none | allowlist
SANDBOX_WORKSPACE_MAX_BYTES=268435456
SANDBOX_OUTPUT_MAX_BYTES=2097152
SANDBOX_CLEANUP_GRACE_SECONDS=5
```

MVP hiện dùng length-prefixed JSON/TCP có shared token. Production phải bổ sung mTLS hoặc Unix socket trước khi go-live. Khi `AGENT_SANDBOX_REQUIRED=true`, manager lỗi phải trả error; không fallback sang local shell hay host execution.

## 13. Thay đổi dự kiến theo module

| Vị trí | Thay đổi dự kiến |
|---|---|
| `src/deep_agent_server/sandbox/config.py` | Parse/validate policy và environment |
| `src/deep_agent_server/sandbox/client.py` | Async authenticated client tới manager |
| `src/deep_agent_server/sandbox/container_backend.py` | `BaseSandbox` implementation |
| `src/deep_agent_server/sandbox/factory.py` | Chọn filesystem/container theo role/flag |
| `src/deep_agent_server/sandbox/workspace_sync.py` | Manifest, validation, staging, atomic commit |
| `src/deep_agent_server/specialist_worker.py` | Backend lifecycle, workspace lease và cleanup |
| `src/deep_agent_server/pubsub_protocol.py` | Chỉ đổi schema nếu cần policy/cancel metadata |
| `src/deep_agent_server/langfuse_tracing.py` | Sandbox lifecycle/exec metadata đã redact |
| `tests/test_container_sandbox_backend.py` | Contract test bằng fake manager |
| `tests/test_workspace_isolation.py` | Lease, traversal, symlink và cross-session tests |
| `infra/sandbox-manager/` | Manager API, runtime adapter và reaper |
| `infra/sandbox-images/` | Image build, SBOM, scan và signing |
| `infra/sandbox-profiles/` | seccomp, AppArmor/SELinux và role policies |

Không cần thay đổi `graph.py` trong bản đầu. Task envelope có thể giữ version 3 nếu policy được resolve ở worker/manager.

## 14. Failure model và cleanup

| Sự cố | Hành vi bắt buộc |
|---|---|
| Manager unavailable | Trả error; fail closed nếu sandbox required |
| Runtime create timeout | Remove partial container/volume; trả infrastructure error |
| Exec mất kết nối | Kill sandbox, không commit workspace |
| Command timeout | Kill process tree; kill container nếu không xác nhận đã sạch |
| Task cancel/timeout | Stop/kill/remove container và temporary storage |
| Worker crash | Manager TTL/reaper tự dọn orphan; workspace lease tự hết hạn |
| Manager restart | Reconcile containers mang label quản lý và xóa quá TTL |
| Runtime restart | Reconcile state; không coi task cũ là thành công |
| Output flood | Bounded stream/truncate; không đầy memory/disk/log host |
| Malicious export | Từ chối commit, remove sandbox, ghi security event |

Reason code nội bộ: `sandbox_unavailable`, `sandbox_timeout`, `resource_exhausted`, `policy_denied`, `runtime_failure`, `export_rejected`. Có thể map về `AgentResultEnvelope.status="error"` để giữ tương thích.

## 15. Observability và audit

Metrics:

- `sandbox_create_duration_seconds`, `sandbox_active`
- `sandbox_create_total{result,profile,runtime}`
- `sandbox_exec_duration_seconds`, `sandbox_exec_total{exit_reason}`
- `sandbox_destroy_duration_seconds`, `sandbox_orphan_total`
- CPU, peak memory, PIDs, block/network I/O
- workspace upload/download bytes và validation failures
- image pull/cache latency và runtime/gVisor errors

Audit fields:

- `sandbox_id`, `task_id`, `request_id`, `session_uuid`, `agent_thread_id`, role, worker ID
- image digest, policy version, runtime, OCI runtime, manager node
- lifecycle transition, deadline, exit reason và resource usage

Không log prompt, file content, secret, full environment hoặc raw command output mặc định. Command text trong Langfuse chỉ bật opt-in sau redaction.

## 16. Kế hoạch triển khai

### Phase 0 — Threat model và benchmark

- Chốt role nào được `execute`, network policy và dữ liệu được commit.
- Đo latency/task, workspace size, command duration và concurrency hiện tại.
- Chốt shared-kernel risk acceptance và production runtime.
- Chọn SLO/error budget.

Hoàn tất khi security review phê duyệt bất biến và có baseline p50/p95/capacity.

### Phase 1 — PoC sandbox-manager

- Manager adapter cho Docker hoặc Podman.
- Create/exec/upload/download/destroy, TTL và orphan reaper.
- Rootless runtime, read-only rootfs, no network và explicit quotas.
- Image `sandbox-base`/`sandbox-python` pin bằng digest.

Tiêu chí:

- 1.000 vòng create/destroy không còn container/volume/temp file orphan.
- Kill worker/manager/command ở từng stage vẫn cleanup được.
- Privilege, host namespace, runtime socket, secret và host path không xuất hiện trong sandbox.
- Fork bomb, OOM, disk fill và output flood bị giới hạn.

### Phase 2 — Deep Agents backend

- `ContainerSandboxBackend`, fake-manager contract suite và backend factory.
- Workspace manifest/staging/atomic commit.
- Workspace lease và `finally` cleanup.
- Correlation tracing xuyên worker-manager-runtime.

Tiêu chí:

- File tools cho kết quả tương đương backend hiện tại trên test corpus.
- `execute` chỉ chạy trong container.
- Hai session/agent không đọc file chéo.
- Manager lỗi không dẫn tới host execution.

### Phase 3 — Optional gVisor hardening

- Cài `runsc`, cấu hình `systrap`, tạo runtime profile riêng.
- Chạy compatibility suite cho Python/Node/build tools.
- Benchmark syscall, filesystem, process startup và memory overhead.
- Security review seccomp/LSM interaction.

Chỉ dùng `runc` cho workload không tương thích sau khi có exception policy; production hardened ưu tiên `runsc`.

### Phase 4 — Canary role `coder`

- Staging với network off.
- Production shadow create/destroy, sau đó canary 1%, 10%, 50%, 100%.
- Dashboard, alert, capacity, drain node, image rotation và rollback runbook.

Tiêu chí gợi ý:

- Không orphan sau soak test 72 giờ.
- Infrastructure error dưới SLO.
- p95 overhead trong budget.
- Security tests và incident drill đạt yêu cầu.

### Phase 5 — Egress allowlist và mở rộng role

- Thêm isolated network + proxy/allowlist.
- Chaos test DNS rebinding, metadata/internal CIDR và bandwidth exhaustion.
- Mở từng role; role không cần shell tiếp tục backend không-execute.
- Đánh giá sandbox MCP riêng nếu cần.

## 17. Chiến lược kiểm thử

### Unit/contract

- Exit code/output/truncation/timeout mapping.
- Idempotent create/destroy/retry.
- Config fail-fast, role policy và fail-closed.
- Manifest/path/Unicode/size/symlink/hardlink/device rejection.
- Workspace lease token/TTL/heartbeat/release.

### Integration

- File CRUD, binary/large file, cancellation và process-tree kill.
- Concurrent sandboxes và same-workspace serialization.
- OOM, PID exhaustion, disk full, runtime/manager restart.
- Xác minh sandbox không thấy host path, environment, runtime socket và control-plane network.
- Chạy cùng suite với Docker, Podman và `runsc` nếu được hỗ trợ.

### Security/adversarial

- Namespace/mount/capability escape attempts.
- `/proc`, `/sys`, cgroup và Unix socket probing.
- Archive bomb, sparse file, race/symlink swap và malicious filenames.
- Output flood, fork bomb, CPU burner và network attempts.
- Stale token/replay, guessed sandbox ID và cross-sandbox API auth.
- Malicious image/digest downgrade và policy bypass.

### End-to-end

- Orchestrator -> Redis -> coder -> sandbox -> synthesis.
- Task deadline nhỏ hơn dispatcher timeout.
- Langfuse trace vẫn nối đúng session/request/task.
- Rollback flag không cần đổi database/protocol.

## 18. Rollout và rollback

Thứ tự:

1. Fake manager trên mọi máy phát triển.
2. Docker Desktop local integration test.
3. Linux rootless Docker/Podman CI.
4. Staging `coder`, network off.
5. Production shadow rồi canary tăng dần.
6. gVisor và network capability rollout độc lập.

Rollback bằng `AGENT_SANDBOX_ROLES` hoặc `AGENT_SANDBOX_BACKEND`. Role đã cam kết sandbox phải fail closed; khi sandbox lỗi thì tắt `execute`, không chuyển sang `LocalShellBackend` hoặc chạy command trong worker.

## 19. Điều kiện go-live

- Agent/API/worker không có runtime socket hoặc quyền quản lý container.
- Dedicated runtime dùng rootless/user namespace hoặc có exception đã review.
- Sandbox non-root, capability drop-all, no-new-privileges, seccomp/LSM, read-only rootfs.
- Không host namespace/device/bind mount nhạy cảm.
- Network off hoặc egress policy đã test.
- Secret không đi vào sandbox.
- Quota enforce từ runtime/cgroup, không chỉ trong process.
- Orphan reaper/reconciliation qua chaos test.
- Workspace import/export qua security review.
- Image pin/sign/scan và patch process có owner.
- Có SLO, alert, capacity model, runbook và rollback drill.

## 20. Câu hỏi cần chốt trước implementation

1. Production dùng Docker rootless, Podman rootless hay gVisor `runsc`?
2. Shared-kernel container isolation có đáp ứng threat model/tenant hiện tại không?
3. Role nào thực sự cần `execute`?
4. Workspace, task duration và concurrency thực tế là bao nhiêu?
5. Coder có cần package registry/internet không; domain nào được phép?
6. Có cần giữ artifact khi task lỗi không; TTL và quyền truy cập thế nào?
7. Build workload có yêu cầu syscall/kernel feature không tương thích gVisor không?
8. Sandbox manager chạy cùng host hay trên pool node riêng?

## 21. Tài liệu tham khảo chính thức

- [Docker rootless mode](https://docs.docker.com/engine/security/rootless/)
- [Docker seccomp profiles](https://docs.docker.com/engine/security/seccomp/)
- [Docker resource constraints](https://docs.docker.com/engine/containers/resource_constraints/)
- [Docker runtime metrics](https://docs.docker.com/engine/containers/runmetrics/)
- [Podman rootless mode](https://docs.podman.io/en/latest/markdown/podman.1.html#rootless-mode)
- [gVisor security architecture](https://gvisor.dev/docs/architecture_guide/intro/)
- [gVisor platforms](https://gvisor.dev/docs/user_guide/platforms/)
- [gVisor production guide](https://gvisor.dev/docs/user_guide/production/)

Các quyết định chính bám theo tài liệu chính thức: rootless daemon/container giảm quyền host; seccomp giới hạn syscall; container resource limits phải được cấu hình tường minh; gVisor `systrap` không yêu cầu virtualization/KVM. Rootless, seccomp, cgroup và LSM phải được kiểm tra thực tế trên host production thay vì chỉ dựa vào cấu hình mong muốn.
