import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { useStream } from "@langchain/react";

const API_URL = import.meta.env.VITE_AGENT_API_URL ?? "http://localhost:2026";
const ASSISTANT_ID = import.meta.env.VITE_ASSISTANT_ID ?? "agent";
const ACTIVE_SESSION_KEY = "deep-agent.active-session";

type StreamMessage = {
  id?: string;
  type?: string;
  content?: unknown;
  text?: string;
  getType?: () => string;
};

type SessionRecord = {
  thread_id: string;
  status: "idle" | "busy" | "interrupted" | "error" | string;
  metadata?: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

type UsageModel = {
  model: string;
  requests: number;
  input_tokens: number;
  output_tokens: number;
};

type UsageSummary = {
  requests: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  models: UsageModel[];
  started_at: string | null;
  updated_at: string | null;
};

type CronRecord = {
  cron_id: string;
  assistant_id: string;
  thread_id: string | null;
  schedule: string;
  created_at: string;
  updated_at: string;
  next_run_date: string | null;
  end_time: string | null;
  enabled: boolean;
  metadata?: Record<string, unknown>;
  payload?: Record<string, unknown>;
};

type ScheduleFrequency = "hourly" | "daily" | "weekdays" | "weekly" | "custom";
type Page = "chat" | "usage" | "schedules";

function createSessionId() {
  return crypto.randomUUID();
}

function initialSessionId() {
  try {
    return localStorage.getItem(ACTIVE_SESSION_KEY) || createSessionId();
  } catch {
    return createSessionId();
  }
}

function messageType(message: StreamMessage) {
  return message.type ?? message.getType?.() ?? "assistant";
}

function messageText(message: StreamMessage) {
  if (typeof message.text === "string" && message.text) return message.text;
  if (typeof message.content === "string") return message.content;
  if (Array.isArray(message.content)) {
    return message.content
      .map((block) => {
        if (typeof block === "string") return block;
        if (block && typeof block === "object" && "text" in block) {
          return String((block as { text: unknown }).text ?? "");
        }
        return "";
      })
      .join("");
  }
  return "";
}

function sessionTitle(session: SessionRecord) {
  const configured = session.metadata?.thread_name;
  if (typeof configured === "string" && configured.trim()) return configured.trim();
  return "Cuộc trò chuyện chưa đặt tên";
}

function sessionTime(value: string) {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "";
  return new Intl.DateTimeFormat("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(parsed);
}

function formatNumber(value: number) {
  return new Intl.NumberFormat("vi-VN").format(value);
}

function formatDateTime(value: string | null) {
  if (!value) return "Chưa có dữ liệu";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "Chưa có dữ liệu";
  return new Intl.DateTimeFormat("vi-VN", {
    dateStyle: "short",
    timeStyle: "medium",
  }).format(parsed);
}

async function apiError(response: Response) {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
  } catch {
    // Fall back to the status when the server does not return JSON.
  }
  return `HTTP ${response.status}`;
}

function cronName(cron: CronRecord) {
  const name = cron.metadata?.name;
  return typeof name === "string" && name.trim() ? name.trim() : "Lịch chưa đặt tên";
}

function cronPrompt(cron: CronRecord) {
  const input = cron.payload?.input;
  if (!input || typeof input !== "object" || !("messages" in input)) return "";
  const messages = (input as { messages?: unknown }).messages;
  if (!Array.isArray(messages)) return "";
  const first = messages[0];
  if (!first || typeof first !== "object" || !("content" in first)) return "";
  const content = (first as { content?: unknown }).content;
  return typeof content === "string" ? content : "";
}

function scheduleExpression(
  frequency: ScheduleFrequency,
  time: string,
  weekday: string,
  custom: string,
) {
  if (frequency === "custom") return custom.trim();
  if (frequency === "hourly") return "0 * * * *";
  const [hour = "9", minute = "0"] = time.split(":");
  if (frequency === "daily") return `${Number(minute)} ${Number(hour)} * * *`;
  if (frequency === "weekdays") return `${Number(minute)} ${Number(hour)} * * 1-5`;
  return `${Number(minute)} ${Number(hour)} * * ${weekday}`;
}

function SessionsSidebar({
  sessions,
  activeId,
  loading,
  error,
  open,
  onClose,
  onSelect,
  onNew,
  page,
  onPage,
}: {
  sessions: SessionRecord[];
  activeId: string;
  loading: boolean;
  error: string | null;
  open: boolean;
  onClose: () => void;
  onSelect: (threadId: string) => void;
  onNew: () => void;
  page: Page;
  onPage: (page: Page) => void;
}) {
  return (
    <>
      <aside className={`session-sidebar ${open ? "session-sidebar-open" : ""}`}>
        <div className="sidebar-heading">
          <div>
            <span className="sidebar-eyebrow">LỊCH SỬ</span>
            <h2>Phiên làm việc</h2>
          </div>
          <button className="sidebar-close" type="button" onClick={onClose} aria-label="Đóng danh sách phiên">×</button>
        </div>

        <nav className="sidebar-nav" aria-label="Điều hướng chính">
          <button
            className={page === "chat" ? "sidebar-nav-active" : ""}
            type="button"
            onClick={() => onPage("chat")}
          >
            <span aria-hidden="true">◆</span> Hội thoại
          </button>
          <button
            className={page === "usage" ? "sidebar-nav-active" : ""}
            type="button"
            onClick={() => onPage("usage")}
          >
            <span aria-hidden="true">▥</span> Thống kê sử dụng
          </button>
          <button
            className={page === "schedules" ? "sidebar-nav-active" : ""}
            type="button"
            onClick={() => onPage("schedules")}
          >
            <span aria-hidden="true">◷</span> Lịch chạy agent
          </button>
        </nav>

        <button className="sidebar-new" type="button" onClick={onNew}>
          <span aria-hidden="true">＋</span> Phiên mới
        </button>

        <div className="session-list" aria-live="polite">
          {loading && sessions.length === 0 && <p className="session-empty">Đang tải các phiên…</p>}
          {error && <p className="session-error">{error}</p>}
          {!loading && !error && sessions.length === 0 && (
            <p className="session-empty">Chưa có phiên nào đã lưu.</p>
          )}
          {sessions.map((session) => (
            <button
              className={`session-item ${session.thread_id === activeId ? "session-item-active" : ""}`}
              key={session.thread_id}
              type="button"
              onClick={() => onSelect(session.thread_id)}
              title={sessionTitle(session)}
            >
              <span className="session-title">{sessionTitle(session)}</span>
              <span className="session-meta">
                <span>{sessionTime(session.updated_at)}</span>
                <span className={`session-status session-status-${session.status}`}>{session.status}</span>
              </span>
            </button>
          ))}
        </div>

        <div className="sidebar-footnote">
          <span className="database-dot" /> State được lưu trong PostgreSQL
        </div>
      </aside>
      {open && <button className="sidebar-overlay" type="button" onClick={onClose} aria-label="Đóng danh sách phiên" />}
    </>
  );
}

function UsageDashboard({ onToggleSessions }: { onToggleSessions: () => void }) {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const response = await fetch(`${API_URL}/admin/usage`);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setUsage((await response.json()) as UsageSummary);
      setError(null);
    } catch (refreshError) {
      setError(`Không tải được thống kê (${String(refreshError)})`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const interval = window.setInterval(() => void refresh(), 10_000);
    return () => window.clearInterval(interval);
  }, [refresh]);

  const totals = usage ?? {
    requests: 0,
    input_tokens: 0,
    output_tokens: 0,
    total_tokens: 0,
    models: [],
    started_at: null,
    updated_at: null,
  };

  return (
    <section className="usage-pane">
      <header className="topbar usage-topbar">
        <div className="brand">
          <button className="sessions-toggle" type="button" onClick={onToggleSessions} aria-label="Mở thanh điều hướng">☰</button>
          <div className="brand-mark usage-brand-mark" aria-hidden="true">▥</div>
          <div className="brand-copy">
            <h1>Thống kê sử dụng model</h1>
            <p><span className="status-dot" /> Tự động cập nhật mỗi 10 giây</p>
          </div>
        </div>
        <button className="new-chat usage-refresh" type="button" onClick={() => void refresh()} disabled={loading}>
          <span aria-hidden="true">↻</span> Làm mới
        </button>
      </header>

      <main className="usage-dashboard">
        <div className="usage-heading">
          <div>
            <p className="eyebrow">LLM USAGE OVERVIEW</p>
            <h2>Lưu lượng model</h2>
            <p>Số liệu cộng dồn từ router, synthesis và tất cả specialist worker.</p>
          </div>
          <div className="usage-updated">
            <span>Cập nhật gần nhất</span>
            <strong>{formatDateTime(totals.updated_at)}</strong>
          </div>
        </div>

        {error && <div className="usage-error">{error}</div>}

        <section className="metric-grid" aria-label="Tổng quan sử dụng">
          <article className="metric-card metric-card-primary">
            <span>Requests đã gọi</span>
            <strong>{formatNumber(totals.requests)}</strong>
            <small>Tất cả model</small>
          </article>
          <article className="metric-card">
            <span>Input tokens</span>
            <strong>{formatNumber(totals.input_tokens)}</strong>
            <small>Prompt và context</small>
          </article>
          <article className="metric-card">
            <span>Output tokens</span>
            <strong>{formatNumber(totals.output_tokens)}</strong>
            <small>Nội dung model trả về</small>
          </article>
          <article className="metric-card">
            <span>Tổng tokens</span>
            <strong>{formatNumber(totals.total_tokens)}</strong>
            <small>Input + output</small>
          </article>
        </section>

        <section className="model-usage-card">
          <div className="model-usage-heading">
            <div>
              <h3>Requests theo model</h3>
              <p>Bắt đầu ghi nhận: {formatDateTime(totals.started_at)}</p>
            </div>
            <span>{totals.models.length} model</span>
          </div>
          <div className="model-table-wrap">
            <table className="model-table">
              <thead>
                <tr>
                  <th>Model</th>
                  <th>Requests</th>
                  <th>Input tokens</th>
                  <th>Output tokens</th>
                  <th>Tổng tokens</th>
                </tr>
              </thead>
              <tbody>
                {totals.models.map((model) => (
                  <tr key={model.model}>
                    <td><span className="model-dot" />{model.model}</td>
                    <td>{formatNumber(model.requests)}</td>
                    <td>{formatNumber(model.input_tokens)}</td>
                    <td>{formatNumber(model.output_tokens)}</td>
                    <td>{formatNumber(model.input_tokens + model.output_tokens)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!loading && totals.models.length === 0 && (
              <div className="usage-empty">Chưa có request model nào được ghi nhận.</div>
            )}
            {loading && !usage && <div className="usage-empty">Đang tải thống kê…</div>}
          </div>
        </section>
      </main>
    </section>
  );
}

function ScheduleDashboard({ onToggleSessions }: { onToggleSessions: () => void }) {
  const [crons, setCrons] = useState<CronRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  const [frequency, setFrequency] = useState<ScheduleFrequency>("daily");
  const [time, setTime] = useState("09:00");
  const [weekday, setWeekday] = useState("1");
  const [customCron, setCustomCron] = useState("0 9 * * *");
  const [timezone, setTimezone] = useState(
    () => Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Ho_Chi_Minh",
  );

  const refresh = useCallback(async () => {
    try {
      const response = await fetch(`${API_URL}/runs/crons/search`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          assistant_id: ASSISTANT_ID,
          limit: 100,
          offset: 0,
          sort_by: "next_run_date",
          sort_order: "asc",
        }),
      });
      if (!response.ok) throw new Error(await apiError(response));
      setCrons((await response.json()) as CronRecord[]);
      setError(null);
    } catch (refreshError) {
      setError(`Không tải được lịch chạy (${String(refreshError)})`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const interval = window.setInterval(() => void refresh(), 30_000);
    return () => window.clearInterval(interval);
  }, [refresh]);

  async function createSchedule(event: FormEvent) {
    event.preventDefault();
    const instruction = prompt.trim();
    const title = name.trim();
    const schedule = scheduleExpression(frequency, time, weekday, customCron);
    if (!title || !instruction || !schedule || saving) return;

    setSaving(true);
    setError(null);
    let createdId: string | null = null;
    try {
      // Creating an enabled Aegra cron fires it immediately. Create disabled,
      // then enable it so its first run happens at the requested time.
      const createResponse = await fetch(`${API_URL}/runs/crons`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          assistant_id: ASSISTANT_ID,
          schedule,
          timezone: timezone.trim() || "UTC",
          enabled: false,
          on_run_completed: "keep",
          metadata: { name: title },
          input: { messages: [{ type: "human", content: instruction }] },
        }),
      });
      if (!createResponse.ok) throw new Error(await apiError(createResponse));
      const created = (await createResponse.json()) as CronRecord;
      createdId = created.cron_id;

      const enableResponse = await fetch(`${API_URL}/runs/crons/${created.cron_id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: true }),
      });
      if (!enableResponse.ok) throw new Error(await apiError(enableResponse));

      setName("");
      setPrompt("");
      await refresh();
    } catch (createError) {
      if (createdId) {
        await fetch(`${API_URL}/runs/crons/${createdId}`, { method: "DELETE" }).catch(() => undefined);
      }
      setError(`Không tạo được lịch (${String(createError)})`);
    } finally {
      setSaving(false);
    }
  }

  async function toggleSchedule(cron: CronRecord) {
    setBusyId(cron.cron_id);
    setError(null);
    try {
      const response = await fetch(`${API_URL}/runs/crons/${cron.cron_id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !cron.enabled }),
      });
      if (!response.ok) throw new Error(await apiError(response));
      await refresh();
    } catch (toggleError) {
      setError(`Không cập nhật được lịch (${String(toggleError)})`);
    } finally {
      setBusyId(null);
    }
  }

  async function deleteSchedule(cron: CronRecord) {
    if (!window.confirm(`Xóa lịch “${cronName(cron)}”?`)) return;
    setBusyId(cron.cron_id);
    setError(null);
    try {
      const response = await fetch(`${API_URL}/runs/crons/${cron.cron_id}`, { method: "DELETE" });
      if (!response.ok) throw new Error(await apiError(response));
      await refresh();
    } catch (deleteError) {
      setError(`Không xóa được lịch (${String(deleteError)})`);
    } finally {
      setBusyId(null);
    }
  }

  const expression = scheduleExpression(frequency, time, weekday, customCron);

  return (
    <section className="schedule-pane">
      <header className="topbar">
        <div className="brand">
          <button className="sessions-toggle" type="button" onClick={onToggleSessions} aria-label="Mở thanh điều hướng">☰</button>
          <div className="brand-mark schedule-brand-mark" aria-hidden="true">◷</div>
          <div className="brand-copy">
            <h1>Lịch chạy agent</h1>
            <p><span className="status-dot" /> Scheduler lưu lịch bền vững trong PostgreSQL</p>
          </div>
        </div>
        <button className="new-chat" type="button" onClick={() => void refresh()} disabled={loading}>
          <span aria-hidden="true">↻</span> Làm mới
        </button>
      </header>

      <main className="schedule-dashboard">
        <section className="schedule-form-card">
          <div className="schedule-section-heading">
            <p className="eyebrow">NEW SCHEDULE</p>
            <h2>Tạo lịch tự động</h2>
            <p>Mỗi lần đến hạn, agent nhận yêu cầu dưới đây và lưu kết quả thành một phiên mới.</p>
          </div>

          <form className="schedule-form" onSubmit={createSchedule}>
            <label className="schedule-field schedule-field-wide">
              <span>Tên lịch</span>
              <input value={name} onChange={(event) => setName(event.target.value)} placeholder="Ví dụ: Báo cáo thị trường buổi sáng" maxLength={200} required />
            </label>
            <label className="schedule-field schedule-field-wide">
              <span>Yêu cầu gửi cho agent</span>
              <textarea value={prompt} onChange={(event) => setPrompt(event.target.value)} placeholder="Mô tả chính xác công việc agent cần thực hiện..." rows={4} maxLength={8000} required />
            </label>
            <label className="schedule-field">
              <span>Tần suất</span>
              <select value={frequency} onChange={(event) => setFrequency(event.target.value as ScheduleFrequency)}>
                <option value="hourly">Mỗi giờ</option>
                <option value="daily">Mỗi ngày</option>
                <option value="weekdays">Thứ 2 – Thứ 6</option>
                <option value="weekly">Mỗi tuần</option>
                <option value="custom">Cron tùy chỉnh</option>
              </select>
            </label>
            {frequency !== "hourly" && frequency !== "custom" && (
              <label className="schedule-field">
                <span>Giờ chạy</span>
                <input type="time" value={time} onChange={(event) => setTime(event.target.value)} required />
              </label>
            )}
            {frequency === "weekly" && (
              <label className="schedule-field">
                <span>Ngày chạy</span>
                <select value={weekday} onChange={(event) => setWeekday(event.target.value)}>
                  <option value="1">Thứ 2</option>
                  <option value="2">Thứ 3</option>
                  <option value="3">Thứ 4</option>
                  <option value="4">Thứ 5</option>
                  <option value="5">Thứ 6</option>
                  <option value="6">Thứ 7</option>
                  <option value="0">Chủ nhật</option>
                </select>
              </label>
            )}
            {frequency === "custom" && (
              <label className="schedule-field">
                <span>Biểu thức cron (5 phần)</span>
                <input value={customCron} onChange={(event) => setCustomCron(event.target.value)} placeholder="0 9 * * *" required />
              </label>
            )}
            <label className="schedule-field">
              <span>Múi giờ IANA</span>
              <input value={timezone} onChange={(event) => setTimezone(event.target.value)} placeholder="Asia/Ho_Chi_Minh" required />
            </label>
            <div className="schedule-submit-row schedule-field-wide">
              <span>Lịch cron: <code>{expression || "—"}</code></span>
              <button type="submit" disabled={saving || !name.trim() || !prompt.trim() || !expression}>
                {saving ? "Đang tạo…" : "Tạo lịch"}
              </button>
            </div>
          </form>
        </section>

        {error && <div className="usage-error schedule-error">{error}</div>}

        <section className="schedule-list-card">
          <div className="schedule-list-heading">
            <div>
              <h3>Các lịch hiện có</h3>
              <p>Lịch được kiểm tra định kỳ; thời điểm chạy thực tế có thể trễ tối đa một chu kỳ kiểm tra.</p>
            </div>
            <span>{crons.length} lịch</span>
          </div>
          <div className="schedule-list" aria-live="polite">
            {loading && crons.length === 0 && <p className="usage-empty">Đang tải lịch…</p>}
            {!loading && crons.length === 0 && <p className="usage-empty">Chưa có lịch chạy agent.</p>}
            {crons.map((cron) => (
              <article className={`schedule-item ${cron.enabled ? "" : "schedule-item-disabled"}`} key={cron.cron_id}>
                <div className="schedule-item-main">
                  <div className="schedule-item-title">
                    <span className={`schedule-state ${cron.enabled ? "schedule-state-on" : ""}`} />
                    <h4>{cronName(cron)}</h4>
                    <span>{cron.enabled ? "Đang bật" : "Đã tạm dừng"}</span>
                  </div>
                  <p>{cronPrompt(cron) || "Không đọc được nội dung yêu cầu"}</p>
                  <div className="schedule-item-meta">
                    <code>{cron.schedule}</code>
                    <span>{typeof cron.payload?.timezone === "string" ? cron.payload.timezone : "UTC"}</span>
                    <span>Lần tới: {cron.enabled ? formatDateTime(cron.next_run_date) : "—"}</span>
                  </div>
                </div>
                <div className="schedule-actions">
                  <button type="button" onClick={() => void toggleSchedule(cron)} disabled={busyId === cron.cron_id}>
                    {cron.enabled ? "Tạm dừng" : "Bật lại"}
                  </button>
                  <button className="schedule-delete" type="button" onClick={() => void deleteSchedule(cron)} disabled={busyId === cron.cron_id}>
                    Xóa
                  </button>
                </div>
              </article>
            ))}
          </div>
        </section>
      </main>
    </section>
  );
}

function Chat({
  threadId,
  activeTitle,
  onThreadId,
  onSessionChanged,
  onNewChat,
  onToggleSessions,
}: {
  threadId: string;
  activeTitle: string;
  onThreadId: (threadId: string) => void;
  onSessionChanged: () => Promise<void>;
  onNewChat: () => void;
  onToggleSessions: () => void;
}) {
  const [input, setInput] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  const stream = useStream({
    apiUrl: API_URL,
    assistantId: ASSISTANT_ID,
    threadId,
    onThreadId,
    queue: "server",
    onCompleted: () => {
      void onSessionChanged();
    },
  });

  const visibleMessages = (stream.messages as StreamMessage[]).filter((message) => {
    const type = messageType(message);
    return type === "human" || type === "user" || type === "ai" || type === "assistant";
  });

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [visibleMessages.length, stream.isLoading]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const content = input.trim();
    if (!content || stream.isLoading || stream.isThreadLoading) return;
    setInput("");
    try {
      await stream.submit({ messages: [{ type: "human", content }] });
    } finally {
      await onSessionChanged();
    }
  }

  return (
    <section className="chat-pane">
      <header className="topbar">
        <div className="brand">
          <button className="sessions-toggle" type="button" onClick={onToggleSessions} aria-label="Mở danh sách phiên">☰</button>
          <div className="brand-mark" aria-hidden="true">D</div>
          <div className="brand-copy">
            <h1>{activeTitle}</h1>
            <p><span className="status-dot" /> {stream.isThreadLoading ? "Đang tải state…" : "Aegra đang sẵn sàng"}</p>
          </div>
        </div>
        <button className="new-chat" type="button" onClick={onNewChat}>
          <span aria-hidden="true">＋</span> Cuộc trò chuyện mới
        </button>
      </header>

      <main className="chat" aria-live="polite">
        {stream.isThreadLoading ? (
          <div className="thread-loading"><span /><span /><span /> Đang khôi phục hội thoại và context</div>
        ) : visibleMessages.length === 0 ? (
          <section className="welcome">
            <div className="orb"><span>✦</span></div>
            <p className="eyebrow">ORCHESTRATOR · SPECIALIST AGENTS · SELF-HOSTED</p>
            <h2>Bạn muốn bắt đầu với điều gì?</h2>
            <p className="welcome-copy">
              Orchestrator phân phối yêu cầu cho các agent chuyên biệt và tổng hợp kết quả thành một câu trả lời thống nhất.
            </p>
            <div className="suggestions">
              {["Lập kế hoạch cho một dự án mới", "Phân tích một vấn đề phức tạp", "Giúp tôi viết tài liệu kỹ thuật"].map((text) => (
                <button key={text} type="button" onClick={() => setInput(text)}>{text}<span>↗</span></button>
              ))}
            </div>
          </section>
        ) : (
          <div className="messages">
            {visibleMessages.map((message, index) => {
              const type = messageType(message);
              const human = type === "human" || type === "user";
              return (
                <article className={`message ${human ? "message-user" : "message-agent"}`} key={message.id ?? index}>
                  {!human && <div className="avatar" aria-hidden="true">D</div>}
                  <div className="message-body">
                    <span className="message-label">{human ? "Bạn" : "Synthesis Agent"}</span>
                    <div className="message-content">{messageText(message)}</div>
                  </div>
                </article>
              );
            })}
            {stream.isLoading && (
              <div className="thinking"><span /><span /><span /> Các agent đang xử lý</div>
            )}
            {stream.error != null && <div className="stream-error">Không thể tiếp tục phiên: {String(stream.error)}</div>}
            <div ref={endRef} />
          </div>
        )}
      </main>

      <footer className="composer-wrap">
        <form className="composer" onSubmit={submit}>
          <textarea
            aria-label="Tin nhắn"
            rows={1}
            placeholder="Nhắn tiếp trong phiên hiện tại..."
            value={input}
            disabled={stream.isThreadLoading}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
          />
          {stream.isLoading ? (
            <button className="send stop" type="button" onClick={() => void stream.stop()} aria-label="Dừng">■</button>
          ) : (
            <button className="send" type="submit" disabled={!input.trim() || stream.isThreadLoading} aria-label="Gửi">↑</button>
          )}
        </form>
        <p>Enter để gửi · State và context sẽ tiếp tục trong session này</p>
      </footer>
    </section>
  );
}

export default function App() {
  const [threadId, setThreadId] = useState(initialSessionId);
  const [sessions, setSessions] = useState<SessionRecord[]>([]);
  const [sessionsLoading, setSessionsLoading] = useState(true);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [page, setPage] = useState<Page>("chat");

  const refreshSessions = useCallback(async () => {
    try {
      const response = await fetch(`${API_URL}/threads/search`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          metadata: { graph_id: ASSISTANT_ID },
          limit: 100,
          offset: 0,
          sort_by: "updated_at",
          sort_order: "desc",
        }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const records = (await response.json()) as SessionRecord[];
      setSessions(records);
      setSessionsError(null);
    } catch (error) {
      setSessionsError(`Không tải được lịch sử session (${String(error)})`);
    } finally {
      setSessionsLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshSessions();
    const interval = window.setInterval(() => void refreshSessions(), 15_000);
    return () => window.clearInterval(interval);
  }, [refreshSessions]);

  useEffect(() => {
    try {
      localStorage.setItem(ACTIVE_SESSION_KEY, threadId);
    } catch {
      // The chat still works when browser storage is unavailable.
    }
  }, [threadId]);

  function chooseSession(id: string) {
    setThreadId(id);
    setPage("chat");
    setSidebarOpen(false);
  }

  function newSession() {
    setThreadId(createSessionId());
    setPage("chat");
    setSidebarOpen(false);
  }

  function choosePage(nextPage: Page) {
    setPage(nextPage);
    setSidebarOpen(false);
  }

  const active = sessions.find((session) => session.thread_id === threadId);
  const activeTitle = active ? sessionTitle(active) : "Phiên mới";

  return (
    <div className="app-shell">
      <SessionsSidebar
        sessions={sessions}
        activeId={threadId}
        loading={sessionsLoading}
        error={sessionsError}
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onSelect={chooseSession}
        onNew={newSession}
        page={page}
        onPage={choosePage}
      />
      {page === "chat" ? (
        <Chat
          key={threadId}
          threadId={threadId}
          activeTitle={activeTitle}
          onThreadId={setThreadId}
          onSessionChanged={refreshSessions}
          onNewChat={newSession}
          onToggleSessions={() => setSidebarOpen((value) => !value)}
        />
      ) : page === "usage" ? (
        <UsageDashboard onToggleSessions={() => setSidebarOpen((value) => !value)} />
      ) : (
        <ScheduleDashboard onToggleSessions={() => setSidebarOpen((value) => !value)} />
      )}
    </div>
  );
}
