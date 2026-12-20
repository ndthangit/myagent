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

function SessionsSidebar({
  sessions,
  activeId,
  loading,
  error,
  open,
  onClose,
  onSelect,
  onNew,
}: {
  sessions: SessionRecord[];
  activeId: string;
  loading: boolean;
  error: string | null;
  open: boolean;
  onClose: () => void;
  onSelect: (threadId: string) => void;
  onNew: () => void;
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
    setSidebarOpen(false);
  }

  function newSession() {
    setThreadId(createSessionId());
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
      />
      <Chat
        key={threadId}
        threadId={threadId}
        activeTitle={activeTitle}
        onThreadId={setThreadId}
        onSessionChanged={refreshSessions}
        onNewChat={newSession}
        onToggleSessions={() => setSidebarOpen((value) => !value)}
      />
    </div>
  );
}
