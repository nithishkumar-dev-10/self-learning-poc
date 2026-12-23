import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";

import { ApiError, apiGet, apiPost, errorMessage } from "./api";
import { findCitations, safeSourceLinks, sourceShelf } from "./citations";
import KnowledgeRing from "./KnowledgeRing";
import type {
  ChatMode,
  Citation,
  KBEntry,
  LearningSummary,
  PendingEntry,
  PipelineRun,
  RingCounts,
} from "./types";

const EXPECTED_SEED_COUNT = 12;
const POLL_INTERVAL_MS = 1100;

const STARTER_QUESTIONS = [
  "What is the TDS rate on rent under Section 194-I?",
  "What is the TDS rate on professional fees under Section 194J?",
  "How is capital gains on property taxed?",
] as const;

const RING_LEGEND: Array<{
  key: keyof RingCounts;
  label: string;
  note: string;
}> = [
  { key: "seed", label: "Seed", note: "hand-written" },
  { key: "auto", label: "Auto", note: "learner-added" },
  { key: "pending", label: "Pending", note: "waiting review" },
  { key: "verified", label: "Verified", note: "human-signed" },
];

const STEP_LABELS: Record<string, string> = {
  gap_detector: "Gap detector",
  in_flight_guard: "In-flight guard",
  cooldown_guard: "Cooldown guard",
  scope_classifier: "Scope classifier",
  research: "Trusted research",
  synthesizer: "Synthesizer",
  validator: "Validator",
  kb_add: "Knowledge base add",
  re_ask: "Re-ask the bot",
  error: "Error",
  input: "Input check",
};

type Tone = "good" | "warm" | "danger" | "neutral";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  mode: ChatMode;
  learning: LearningSummary | null;
  citations: Citation[];
}

interface BusyPending {
  id: string;
  action: "approve" | "reject";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function toText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function toOptionalText(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value : undefined;
}

function toStringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

function toNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function toKBEntries(data: unknown): KBEntry[] {
  if (!Array.isArray(data)) {
    throw new ApiError(
      "The backend returned an unexpected knowledge base response. Please check the server log.",
    );
  }
  return data.filter(isRecord).map((record) => ({
    id: toText(record.id),
    topic: toText(record.topic),
    content: toText(record.content),
    sources: toStringArray(record.sources),
    added_at: toText(record.added_at),
    added_by: toText(record.added_by),
    score: toNumber(record.score),
    applies_to: toOptionalText(record.applies_to),
  }));
}

function toPendingEntries(data: unknown): PendingEntry[] {
  if (!Array.isArray(data)) {
    throw new ApiError(
      "The backend returned an unexpected review queue response. Please check the server log.",
    );
  }
  return data.filter(isRecord).map((record) => ({
    id: toText(record.id),
    question: toText(record.question),
    topic: toText(record.topic),
    content: toText(record.content),
    applies_to: toOptionalText(record.applies_to),
    sources: toStringArray(record.sources),
    score: toNumber(record.score),
    validator_notes: toOptionalText(record.validator_notes),
    status: toText(record.status) || "pending",
    created_at: toOptionalText(record.created_at),
  }));
}

function toRuns(data: unknown): PipelineRun[] {
  if (!Array.isArray(data)) {
    throw new ApiError(
      "The backend returned an unexpected pipeline trace response. Please check the server log.",
    );
  }
  return data.filter(isRecord).map((record) => ({
    run_id: toText(record.run_id),
    question: toText(record.question),
    started_at: toOptionalText(record.started_at),
    ended_at: typeof record.ended_at === "string" ? record.ended_at : null,
    steps: Array.isArray(record.steps)
      ? record.steps.filter(isRecord).map((step) => ({
          name: toText(step.name),
          status: toText(step.status),
          detail: toText(step.detail),
          time: toOptionalText(step.time),
        }))
      : [],
    decision: typeof record.decision === "string" ? record.decision : null,
    reason: typeof record.reason === "string" ? record.reason : null,
  }));
}

function toLearningSummary(record: Record<string, unknown>): LearningSummary {
  return {
    triggered: record.triggered === true,
    decision: typeof record.decision === "string" ? record.decision : null,
    reason: typeof record.reason === "string" ? record.reason : null,
    new_answer: typeof record.new_answer === "string" ? record.new_answer : null,
  };
}

function ensureRecord(value: unknown, label: string): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new ApiError(
      `The backend returned an unexpected ${label} response. Please check the server log.`,
    );
  }
  return value;
}

function formatClock(iso?: string | null): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatDay(iso?: string | null): string {
  if (!iso) {
    return "";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleDateString([], { day: "numeric", month: "short" });
}

function decisionTone(decision?: string | null): Tone {
  if (!decision) {
    return "neutral";
  }
  if (decision === "added") {
    return "good";
  }
  if (decision === "queued") {
    return "warm";
  }
  if (decision === "failed" || decision === "rejected") {
    return "danger";
  }
  return "neutral";
}

function stepTone(status: string): Tone {
  const normalized = status.toLowerCase();
  if (normalized === "ok" || normalized === "success" || normalized === "passed") {
    return "good";
  }
  if (normalized === "failed" || normalized === "error") {
    return "danger";
  }
  if (normalized === "ignored" || normalized === "skipped") {
    return "warm";
  }
  return "neutral";
}

function stepGlyph(status: string): string {
  const tone = stepTone(status);
  if (tone === "good") {
    return "✓";
  }
  if (tone === "danger") {
    return "✕";
  }
  if (tone === "warm") {
    return "–";
  }
  return "•";
}

function stepLabel(name: string): string {
  if (STEP_LABELS[name]) {
    return STEP_LABELS[name];
  }
  return name
    .replace(/_/g, " ")
    .replace(/\b\w/g, (character) => character.toUpperCase());
}

function BrandMark() {
  return (
    <span className="brand-mark" aria-hidden="true">
      <svg viewBox="0 0 48 48" width="40" height="40" focusable="false">
        <rect x="1" y="1" width="46" height="46" rx="14" fill="#10261b" />
        <path
          d="M24 10c8.2 4.8 11.4 11.6 8.6 20.4-8.4.2-13.3-4.9-13.3-13.2 0-2.9 1.4-5.4 4.7-7.2Z"
          fill="#9ed3b3"
        />
        <path
          d="M13 36.5h22M15.5 40h17"
          stroke="#e6f2ea"
          strokeWidth="1.6"
          strokeLinecap="round"
          opacity="0.8"
        />
        <path
          d="M24 30c.4-5.2 2.8-9.4 7-12.5"
          stroke="#10261b"
          strokeWidth="1.2"
          strokeLinecap="round"
          fill="none"
          opacity="0.55"
        />
      </svg>
    </span>
  );
}

function RefreshIcon() {
  return (
    <svg
      className="icon"
      viewBox="0 0 16 16"
      width="13"
      height="13"
      aria-hidden="true"
      focusable="false"
    >
      <path
        d="M13.2 6.4A5.4 5.4 0 1 0 13.5 9"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      <path
        d="M13.2 2.8v3.7H9.6"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function SendIcon() {
  return (
    <svg
      className="icon"
      viewBox="0 0 16 16"
      width="14"
      height="14"
      aria-hidden="true"
      focusable="false"
    >
      <path
        d="M3 8h9.5M9 4.2 12.8 8 9 11.8"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function ExternalIcon() {
  return (
    <svg
      className="icon icon-external"
      viewBox="0 0 16 16"
      width="11"
      height="11"
      aria-hidden="true"
      focusable="false"
    >
      <path
        d="M6.2 3.5h6.3v6.3M12.5 3.5 4 12"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function ErrorBanner({
  message,
  onDismiss,
}: {
  message: string;
  onDismiss?: () => void;
}) {
  if (!message) {
    return null;
  }
  return (
    <div className="error-banner" role="alert">
      <span className="error-badge" aria-hidden="true">
        !
      </span>
      <p className="error-text">{message}</p>
      {onDismiss && (
        <button
          type="button"
          className="error-dismiss"
          onClick={onDismiss}
          aria-label="Dismiss error"
        >
          ×
        </button>
      )}
    </div>
  );
}

function AddedByBadge({ addedBy }: { addedBy: string }) {
  if (addedBy === "auto") {
    return <span className="badge badge-auto">Auto-learned</span>;
  }
  if (addedBy === "human") {
    return <span className="badge badge-verified">Verified</span>;
  }
  if (addedBy === "seed") {
    return <span className="badge badge-seed">Seed</span>;
  }
  return <span className="badge badge-neutral">{addedBy || "unknown"}</span>;
}

function OutcomeCard({ learning }: { learning: LearningSummary | null }) {
  if (!learning) {
    return (
      <div className="outcome-card outcome-neutral">
        <div className="outcome-head">
          <span className="eyebrow">Learning outcome</span>
          <span className="badge badge-neutral">awaiting prompt</span>
        </div>
        <p className="outcome-reason">
          In Chat-Auto, this stamps triggered, decision, and reason whenever the
          bot falls back.
        </p>
      </div>
    );
  }

  const triggered = Boolean(learning.triggered);
  const tone = decisionTone(learning.decision);

  return (
    <div className={`outcome-card outcome-${tone}`}>
      <div className="outcome-head">
        <span className="eyebrow">Learning outcome</span>
        <span className={`badge ${triggered ? "badge-accent" : "badge-neutral"}`}>
          {triggered ? "triggered" : "not triggered"}
        </span>
        <span className={`badge badge-${tone}`}>
          {learning.decision ? `decision: ${learning.decision}` : "decision: none"}
        </span>
      </div>
      {learning.reason && <p className="outcome-reason">{learning.reason}</p>}
      {learning.new_answer && (
        <div className="reask-note">
          <span className="eyebrow">Bot after learning</span>
          <p>{learning.new_answer}</p>
        </div>
      )}
    </div>
  );
}

function CitationLinks({
  citations,
  emptyText,
}: {
  citations: Citation[];
  emptyText: string;
}) {
  if (citations.length === 0) {
    return <p className="citations-empty">{emptyText}</p>;
  }
  return (
    <ul className="citation-list">
      {citations.map((citation) => (
        <li key={citation.url}>
          <a
            className="citation-link"
            href={citation.url}
            target="_blank"
            rel="noopener noreferrer"
            title={citation.url}
          >
            <span className="citation-host">{citation.host || "source"}</span>
            <span className="citation-note">{citation.note}</span>
            <ExternalIcon />
          </a>
        </li>
      ))}
    </ul>
  );
}

function EntrySources({ urls }: { urls: string[] }) {
  const links = safeSourceLinks(urls);
  if (links.length === 0) {
    return null;
  }
  return (
    <div className="source-row">
      {links.map((link) => (
        <a
          key={link.url}
          className="source-link"
          href={link.url}
          target="_blank"
          rel="noopener noreferrer"
          title={link.url}
        >
          <span>{link.host || "source"}</span>
          <ExternalIcon />
        </a>
      ))}
    </div>
  );
}

export default function App() {
  const [kb, setKb] = useState<KBEntry[]>([]);
  const [pending, setPending] = useState<PendingEntry[]>([]);
  const [runs, setRuns] = useState<PipelineRun[]>([]);

  const [kbLoading, setKbLoading] = useState(true);
  const [pendingLoading, setPendingLoading] = useState(true);
  const [logLoading, setLogLoading] = useState(true);

  const [kbError, setKbError] = useState<string | null>(null);
  const [pendingError, setPendingError] = useState<string | null>(null);
  const [pipelineError, setPipelineError] = useState<string | null>(null);
  const [chatError, setChatError] = useState<string | null>(null);

  const [queueNotice, setQueueNotice] = useState<string | null>(null);
  const [busyPending, setBusyPending] = useState<BusyPending | null>(null);

  const [mode, setMode] = useState<ChatMode>("auto");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [isSending, setIsSending] = useState(false);

  const messageIdRef = useRef(0);
  const threadEndRef = useRef<HTMLDivElement | null>(null);

  const nextMessageId = () => {
    messageIdRef.current += 1;
    return `msg_${messageIdRef.current}`;
  };

  const refreshKb = useCallback(async (): Promise<KBEntry[] | null> => {
    try {
      const data = await apiGet<unknown>("/kb");
      const entries = toKBEntries(data);
      setKb(entries);
      setKbError(null);
      return entries;
    } catch (err) {
      setKbError(errorMessage(err));
      return null;
    } finally {
      setKbLoading(false);
    }
  }, []);

  const refreshPending = useCallback(async (): Promise<PendingEntry[] | null> => {
    try {
      const data = await apiGet<unknown>("/pending");
      const entries = toPendingEntries(data);
      setPending(entries);
      setPendingError(null);
      return entries;
    } catch (err) {
      setPendingError(errorMessage(err));
      return null;
    } finally {
      setPendingLoading(false);
    }
  }, []);

  const refreshLog = useCallback(async (quiet = false): Promise<PipelineRun[] | null> => {
    if (!quiet) {
      setLogLoading(true);
    }
    try {
      const data = await apiGet<unknown>("/log");
      const nextRuns = toRuns(data);
      setRuns(nextRuns);
      setPipelineError(null);
      return nextRuns;
    } catch (err) {
      setPipelineError(errorMessage(err));
      return null;
    } finally {
      if (!quiet) {
        setLogLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void refreshKb();
    void refreshPending();
    void refreshLog(false);
  }, [refreshKb, refreshPending, refreshLog]);

  useEffect(() => {
    if (!isSending || mode !== "auto") {
      return;
    }
    const kickoff = window.setTimeout(() => {
      void refreshLog(true);
    }, 180);
    const timer = window.setInterval(() => {
      void refreshLog(true);
    }, POLL_INTERVAL_MS);
    return () => {
      window.clearTimeout(kickoff);
      window.clearInterval(timer);
    };
  }, [isSending, mode, refreshLog]);

  useEffect(() => {
    if (messages.length > 0 || isSending) {
      threadEndRef.current?.scrollIntoView({ block: "nearest" });
    }
  }, [messages, isSending]);

  const seedCount = useMemo(
    () => kb.filter((entry) => entry.added_by === "seed").length,
    [kb],
  );
  const autoCount = useMemo(
    () => kb.filter((entry) => entry.added_by === "auto").length,
    [kb],
  );
  const verifiedCount = useMemo(
    () => kb.filter((entry) => entry.added_by === "human").length,
    [kb],
  );
  const pendingOnly = useMemo(
    () => pending.filter((item) => item.status === "pending"),
    [pending],
  );
  const reviewedCount = pending.length - pendingOnly.length;

  const ringCounts: RingCounts = {
    seed: seedCount,
    auto: autoCount,
    pending: pendingOnly.length,
    verified: verifiedCount,
  };

  const latestAssistant = useMemo(() => {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      if (messages[index].role === "assistant") {
        return messages[index];
      }
    }
    return null;
  }, [messages]);

  const chatCitations = latestAssistant
    ? latestAssistant.citations
    : sourceShelf(kb, 3);

  const selectedRun = useMemo(() => {
    if (runs.length === 0) {
      return null;
    }
    for (let index = runs.length - 1; index >= 0; index -= 1) {
      if (!runs[index].ended_at) {
        return runs[index];
      }
    }
    return runs[runs.length - 1];
  }, [runs]);

  const isWatchingLive = isSending && mode === "auto";
  const runActive = Boolean(selectedRun && !selectedRun.ended_at);

  const ask = async (overrideQuestion?: string) => {
    const question = (overrideQuestion ?? draft).trim();
    if (!question || isSending) {
      return;
    }

    const history = messages.slice(-6).map((message) => ({
      role: message.role,
      content: message.text,
    }));

    setMessages((current) => [
      ...current,
      {
        id: nextMessageId(),
        role: "user",
        text: question,
        mode,
        learning: null,
        citations: [],
      },
    ]);
    if (overrideQuestion === undefined) {
      setDraft("");
    }
    setChatError(null);
    setIsSending(true);

    try {
      if (mode === "auto") {
        const response = await apiPost<unknown>("/chat-auto", {
          question,
          history,
        });
        const payload = ensureRecord(response, "learning");
        if (typeof payload.answer !== "string" || !isRecord(payload.learning)) {
          throw new ApiError(
            "The backend returned an unexpected learning response. Please check the server log.",
          );
        }
        const learning = toLearningSummary(payload.learning);
        const answer = payload.answer;
        const refreshedKb = await refreshKb();
        const citations = findCitations(
          question,
          answer,
          refreshedKb ?? kb,
        );
        await Promise.allSettled([refreshPending(), refreshLog(false)]);
        setMessages((current) => [
          ...current,
          {
            id: nextMessageId(),
            role: "assistant",
            text: answer,
            mode: "auto",
            learning,
            citations,
          },
        ]);
      } else {
        const response = await apiPost<unknown>("/chat", { question });
        const payload = ensureRecord(response, "chat");
        if (typeof payload.answer !== "string") {
          throw new ApiError(
            "The backend returned an unexpected chat response. Please check the server log.",
          );
        }
        const answer = payload.answer;
        const citations = findCitations(question, answer, kb);
        setMessages((current) => [
          ...current,
          {
            id: nextMessageId(),
            role: "assistant",
            text: answer,
            mode: "raw",
            learning: null,
            citations,
          },
        ]);
      }
    } catch (err) {
      setChatError(errorMessage(err));
      if (mode === "auto") {
        void refreshLog(true);
      }
    } finally {
      setIsSending(false);
    }
  };

  const handleReview = async (id: string, action: "approve" | "reject") => {
    if (busyPending) {
      return;
    }
    setBusyPending({ id, action });
    setPendingError(null);
    setQueueNotice(null);
    try {
      const safeId = encodeURIComponent(id);
      if (action === "approve") {
        await apiPost<unknown>(`/pending/${safeId}/approve`);
      } else {
        await apiPost<unknown>(`/pending/${safeId}/reject`, {});
      }
      await Promise.all([refreshKb(), refreshPending()]);
      setQueueNotice(
        action === "approve"
          ? `${id} approved and moved into the knowledge base.`
          : `${id} rejected and kept on file for audit.`,
      );
    } catch (err) {
      setPendingError(errorMessage(err));
    } finally {
      setBusyPending(null);
    }
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void ask();
  };

  const handleComposerKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      void ask();
    }
  };

  const modeSubcopy =
    mode === "auto"
      ? "The strict bot answers from the ledger; a fallback wakes the self-learning loop."
      : "Raw chat only: answers come straight from the ledger and no learning runs.";

  const runTone = decisionTone(selectedRun?.decision);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <BrandMark />
          <div className="brand-copy">
            <span className="eyebrow">Self-learning tax desk</span>
            <span className="brand-name">Tax Ledger</span>
          </div>
        </div>

        <div className="topbar-controls">
          <span
            className="pill pill-seed tabular"
            title="Seed entries restored from data/kb.seed.json"
          >
            <span className="pill-dot" aria-hidden="true" />
            Seed <strong>{seedCount}/{EXPECTED_SEED_COUNT}</strong>
          </span>
          <span
            className="pill pill-reminder"
            title="Before a demo, run: venv/bin/python scripts/reset_demo_state.py"
          >
            <RefreshIcon />
            Reset reminder
          </span>
          <div className="mode-toggle" role="group" aria-label="Chat mode">
            <button
              type="button"
              className={`mode-option ${mode === "auto" ? "mode-option-active" : ""}`}
              aria-pressed={mode === "auto"}
              onClick={() => setMode("auto")}
            >
              Chat-Auto
            </button>
            <button
              type="button"
              className={`mode-option ${mode === "raw" ? "mode-option-active" : ""}`}
              aria-pressed={mode === "raw"}
              onClick={() => setMode("raw")}
            >
              Raw-Chat
            </button>
          </div>
        </div>
      </header>

      <section className="ledger-stage" aria-labelledby="ring-heading">
        <div className="ring-pad">
          <KnowledgeRing counts={ringCounts} />
        </div>
        <div className="stage-copy">
          <span className="eyebrow">The knowledge ring</span>
          <h1 id="ring-heading">
            A small ledger that knows when it doesn&apos;t know.
          </h1>
          <p className="lede">
            Every fact on the ring is either seed knowledge, auto-learned from
            trusted sources, waiting for a human signature, or signed off. Move
            your pointer across the ring to tilt it; hover a seal to inspect its
            tally.
          </p>
          <div className="ring-legend" aria-label="Knowledge ring legend">
            {RING_LEGEND.map((item) => (
              <div className="legend-item" key={item.key}>
                <span className={`dot dot-${item.key}`} aria-hidden="true" />
                <div className="legend-copy">
                  <span className="legend-name">{item.label}</span>
                  <span className="legend-note">{item.note}</span>
                </div>
                <span className="legend-count tabular">
                  {ringCounts[item.key]}
                </span>
              </div>
            ))}
          </div>
        </div>
      </section>

      <main className="panels">
        <section className="panel" aria-labelledby="chat-heading">
          <header className="panel-head">
            <div>
              <span className="folio">01 / Chat &amp; citations</span>
              <h2 id="chat-heading">Ask the strict bot</h2>
              <p className="panel-sub">{modeSubcopy}</p>
            </div>
            <span className="panel-stamp">{mode === "auto" ? "Chat-Auto" : "Raw-Chat"}</span>
          </header>

          <div className="chip-row" aria-label="Starter tax gap questions">
            <span className="chip-kicker">Try a gap</span>
            <div className="chip-list">
              {STARTER_QUESTIONS.map((question) => (
                <button
                  key={question}
                  type="button"
                  className="chip"
                  disabled={isSending}
                  onClick={() => void ask(question)}
                >
                  {question}
                </button>
              ))}
            </div>
          </div>

          <div className="chat-thread" aria-live="polite">
            {messages.length === 0 && !isSending && (
              <div className="thread-intro">
                <div className="welcome-note">
                  <p className="welcome-title">
                    A quiet ledger for a careful tax bot.
                  </p>
                  <p>
                    Ask a question above, or pick a gap chip. When the bot says
                    it doesn&apos;t have enough information, Chat-Auto sends the
                    question through the learning pipeline.
                  </p>
                </div>
                <OutcomeCard learning={null} />
              </div>
            )}

            {messages.map((message) => (
              <div
                key={message.id}
                className={`msg msg-${message.role}`}
              >
                <div className="msg-meta">
                  <span>{message.role === "user" ? "You" : "Tax bot"}</span>
                  {message.role === "assistant" && (
                    <span className={`mode-stamp mode-${message.mode}`}>
                      {message.mode === "auto" ? "Chat-Auto" : "Raw-Chat"}
                    </span>
                  )}
                </div>
                <div className="bubble">{message.text}</div>
                {message.role === "assistant" &&
                  message.mode === "auto" &&
                  message.learning && (
                    <OutcomeCard learning={message.learning} />
                  )}
                {message.role === "assistant" && message.mode === "raw" && (
                  <div className="raw-note">
                    Raw chat · learning skipped for this reply.
                  </div>
                )}
              </div>
            ))}

            {isSending && (
              <div className="msg msg-assistant">
                <div className="msg-meta">
                  <span>Tax bot</span>
                </div>
                <div className="bubble bubble-typing">
                  <span className="typing-dots" aria-hidden="true">
                    <i />
                    <i />
                    <i />
                  </span>
                  <span>
                    {mode === "auto"
                      ? "Reading the shelves; the learning loop may wake if the answer is missing."
                      : "Checking the knowledge base…"}
                  </span>
                </div>
              </div>
            )}
            <div ref={threadEndRef} />
          </div>

          <div className="citations">
            <div className="citations-head">
              <span className="eyebrow">
                {latestAssistant ? "Citations" : "Source shelf"}
              </span>
              <span className="citations-note">validated http(s) links only</span>
            </div>
            <CitationLinks
              citations={chatCitations}
              emptyText={
                latestAssistant
                  ? "No matching source on file for that reply yet."
                  : "No source links on the shelf yet."
              }
            />
          </div>

          {chatError && (
            <div className="error-slot">
              <ErrorBanner
                message={chatError}
                onDismiss={() => setChatError(null)}
              />
            </div>
          )}

          <form className="composer" onSubmit={handleSubmit}>
            <label className="sr-only" htmlFor="question-input">
              Tax question
            </label>
            <div className="composer-box">
              <textarea
                id="question-input"
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={handleComposerKeyDown}
                placeholder={
                  mode === "auto"
                    ? "Ask a tax question; if the bot falls back, the ledger tries to learn…"
                    : "Ask the strict tax bot…"
                }
                rows={2}
                aria-describedby="composer-hint"
              />
              <button
                type="submit"
                className="btn btn-primary send-btn"
                disabled={isSending || !draft.trim()}
              >
                <SendIcon />
                <span>
                  {isSending
                    ? "Working…"
                    : mode === "auto"
                      ? "Ask & learn"
                      : "Ask bot"}
                </span>
              </button>
            </div>
            <p id="composer-hint" className="composer-hint">
              {mode === "auto"
                ? "Auto mode remembers the last 6 messages and runs the learning loop on a fallback."
                : "Raw mode skips learning and only returns the strict KB answer."}
            </p>
          </form>
        </section>

        <section className="panel" aria-labelledby="pipeline-heading">
          <header className="panel-head">
            <div>
              <span className="folio">02 / Pipeline trace</span>
              <h2 id="pipeline-heading">Watch it learn</h2>
              <p className="panel-sub">
                Polling GET /log while a run is in flight; final verdict settles when
                the run ends.
              </p>
            </div>
            <div className="panel-tools">
              <span
                className={`status-pill ${isWatchingLive || runActive ? "status-live" : "status-idle"}`}
              >
                <span className="status-dot" aria-hidden="true" />
                {isWatchingLive ? "Polling /log…" : runActive ? "Run in progress" : "Latest run"}
              </span>
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => void refreshLog(false)}
                disabled={logLoading}
              >
                <RefreshIcon />
                {logLoading ? "Refreshing…" : "Refresh"}
              </button>
            </div>
          </header>

          <div className="pipeline-body">
            {pipelineError && (
              <ErrorBanner
                message={pipelineError}
                onDismiss={() => setPipelineError(null)}
              />
            )}

            {logLoading && !selectedRun && (
              <p className="loading-note">Reading the trace…</p>
            )}

            {!logLoading && !selectedRun && !pipelineError && (
              <div className="empty-state">
                <p className="empty-title">No runs on the record yet.</p>
                <p>
                  Ask a question in Chat-Auto; the trace fills in step by step
                  while the loop works.
                </p>
              </div>
            )}

            {selectedRun && (
              <>
                <div className="run-card">
                  <div className="run-top">
                    <code className="run-id">{selectedRun.run_id || "run"}</code>
                    <span className="run-time tabular">
                      {selectedRun.started_at ? (
                        <time dateTime={selectedRun.started_at}>
                          {formatClock(selectedRun.started_at)}
                        </time>
                      ) : (
                        "time not recorded"
                      )}
                      {selectedRun.ended_at ? (
                        <>
                          {" · ended "}
                          <time dateTime={selectedRun.ended_at}>
                            {formatClock(selectedRun.ended_at)}
                          </time>
                        </>
                      ) : (
                        " · in flight"
                      )}
                    </span>
                  </div>
                  <p className="run-question">
                    {selectedRun.question || "(question not recorded)"}
                  </p>
                </div>

                {!selectedRun.ended_at && (
                  <div className="progress-card">
                    <span className="live-dot" aria-hidden="true" />
                    A run is in progress; polling /log for fresh steps.
                  </div>
                )}

                <div className={`verdict verdict-${runTone}`}>
                  <div className="verdict-head">
                    <span className="eyebrow">Final verdict</span>
                    <span className={`badge badge-${runTone}`}>
                      {selectedRun.decision ??
                        (selectedRun.ended_at ? "no decision" : "in progress")}
                    </span>
                  </div>
                  {selectedRun.reason && (
                    <p className="verdict-reason">{selectedRun.reason}</p>
                  )}
                </div>

                {selectedRun.steps.length > 0 ? (
                  <ol className="step-list">
                    {selectedRun.steps.map((step, index) => {
                      const tone = stepTone(step.status);
                      return (
                        <li
                          className="step"
                          key={`${selectedRun.run_id}-${index}-${step.name}`}
                        >
                          <span
                            className={`step-mark step-mark-${tone}`}
                            aria-hidden="true"
                          >
                            {stepGlyph(step.status)}
                          </span>
                          <div className="step-body">
                            <div className="step-top">
                              <span className="step-name">{stepLabel(step.name)}</span>
                              <code className="step-code">{step.name}</code>
                              <span className={`step-status step-status-${tone}`}>
                                {step.status || "unknown"}
                              </span>
                            </div>
                            {step.detail && (
                              <p className="step-detail">{step.detail}</p>
                            )}
                            {step.time && (
                              <time className="step-time" dateTime={step.time}>
                                {formatClock(step.time)}
                              </time>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ol>
                ) : (
                  <p className="loading-note">
                    The trace has not recorded any steps yet.
                  </p>
                )}
              </>
            )}
          </div>
        </section>

        <section className="panel" aria-labelledby="knowledge-heading">
          <header className="panel-head">
            <div>
              <span className="folio">03 / Knowledge &amp; queue</span>
              <h2 id="knowledge-heading">The ledger &amp; review desk</h2>
              <p className="panel-sub">
                {kb.length} {kb.length === 1 ? "fact" : "facts"} on file ·{" "}
                {pendingOnly.length} waiting for review
              </p>
            </div>
            <span className="panel-stamp">Seed · Auto · Human</span>
          </header>

          <div className="knowledge-body">
            <div className="kb-section">
              <div className="section-bar">
                <span className="section-title">Knowledge base</span>
                <span className="count-chip tabular">{kb.length} facts</span>
              </div>
              <div className="kb-list">
                {kbError && (
                  <ErrorBanner
                    message={kbError}
                    onDismiss={() => setKbError(null)}
                  />
                )}
                {kbLoading && kb.length === 0 && (
                  <p className="loading-note">Reading the ledger…</p>
                )}
                {!kbLoading && kb.length === 0 && !kbError && (
                  <div className="empty-state compact">
                    <p className="empty-title">No facts in the ledger yet.</p>
                    <p>
                      Run <code>venv/bin/python scripts/reset_demo_state.py</code>{" "}
                      to restore the seed entries.
                    </p>
                  </div>
                )}
                {kb.map((entry) => (
                  <article
                    key={entry.id}
                    className={`kb-card ${entry.added_by === "auto" ? "kb-card-auto" : ""}`}
                  >
                    <div className="kb-card-top">
                      <span className="entry-id">{entry.id || "kb"}</span>
                      <AddedByBadge addedBy={entry.added_by} />
                      {typeof entry.score === "number" && (
                        <span className="score-chip tabular">
                          score {entry.score.toFixed(2)}
                        </span>
                      )}
                      {entry.added_at && (
                        <time className="entry-date" dateTime={entry.added_at}>
                          {formatDay(entry.added_at)}
                        </time>
                      )}
                    </div>
                    <h3 className="kb-topic">{entry.topic}</h3>
                    <p className="kb-content">{entry.content}</p>
                    {entry.applies_to && entry.applies_to !== "not stated" && (
                      <p className="kb-applies">Applies to · {entry.applies_to}</p>
                    )}
                    <EntrySources urls={entry.sources} />
                  </article>
                ))}
              </div>
            </div>

            <div className="queue-section">
              <div className="section-bar">
                <span className="section-title">Review queue</span>
                <span className="count-chip tabular">
                  {pendingOnly.length} pending
                </span>
              </div>
              <div className="pending-list">
                {pendingError && (
                  <ErrorBanner
                    message={pendingError}
                    onDismiss={() => setPendingError(null)}
                  />
                )}
                {queueNotice && (
                  <div className="notice-banner" role="status">
                    {queueNotice}
                  </div>
                )}
                {pendingLoading && pending.length === 0 && (
                  <p className="loading-note">Checking the review queue…</p>
                )}
                {!pendingLoading &&
                  pendingOnly.length === 0 &&
                  !pendingError && (
                    <div className="empty-state compact">
                      <p className="empty-title">The review queue is clear.</p>
                      <p>
                        Drafts that score below auto-add wait here for a human
                        signature before joining the ledger.
                      </p>
                    </div>
                  )}
                {pendingOnly.map((item) => {
                  const isBusy = busyPending !== null;
                  const isApproving =
                    busyPending?.id === item.id &&
                    busyPending.action === "approve";
                  const isRejecting =
                    busyPending?.id === item.id &&
                    busyPending.action === "reject";
                  return (
                    <article className="pending-card" key={item.id}>
                      <div className="pending-top">
                        <span className="entry-id">{item.id || "pending"}</span>
                        <span className="badge badge-warm">Pending review</span>
                        {typeof item.score === "number" && (
                          <span className="score-chip tabular">
                            score {item.score.toFixed(2)}
                          </span>
                        )}
                      </div>
                      {item.question && (
                        <p className="pending-question">
                          Asked: <span>“{item.question}”</span>
                        </p>
                      )}
                      <h3 className="pending-topic">{item.topic}</h3>
                      <p className="pending-content">{item.content}</p>
                      {item.applies_to && item.applies_to !== "not stated" && (
                        <p className="kb-applies">
                          Applies to · {item.applies_to}
                        </p>
                      )}
                      {item.validator_notes && (
                        <p className="validator-notes">
                          <span className="eyebrow">Validator notes</span>
                          {item.validator_notes}
                        </p>
                      )}
                      <EntrySources urls={item.sources} />
                      <div className="pending-actions">
                        <button
                          type="button"
                          className="btn btn-primary btn-small"
                          disabled={isBusy}
                          onClick={() => void handleReview(item.id, "approve")}
                        >
                          {isApproving ? "Approving…" : "Approve"}
                        </button>
                        <button
                          type="button"
                          className="btn btn-danger-outline btn-small"
                          disabled={isBusy}
                          onClick={() => void handleReview(item.id, "reject")}
                        >
                          {isRejecting ? "Rejecting…" : "Reject"}
                        </button>
                      </div>
                    </article>
                  );
                })}
                {reviewedCount > 0 && (
                  <p className="queue-footnote">
                    {reviewedCount} reviewed{" "}
                    {reviewedCount === 1 ? "item stays" : "items stay"} on file
                    for audit.
                  </p>
                )}
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="page-foot">
        <span>Self-learning tax demo · local files only</span>
        <span className="foot-cmd">
          Reset before a demo:{" "}
          <code>venv/bin/python scripts/reset_demo_state.py</code>
        </span>
      </footer>
    </div>
  );
}
