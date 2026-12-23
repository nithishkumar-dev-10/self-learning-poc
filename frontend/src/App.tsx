import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";

import { ApiError, apiGet, apiPost, errorMessage } from "./api";
import { findCitations, sourceShelf, uniqueSourceDomains } from "./citations";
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

type Page = "chat" | "pipeline" | "knowledge";

const EXPECTED_SEED_COUNT = 12;
const FALLBACK_MESSAGE =
  "Sorry, I don't have enough information to answer that. I can only answer tax-related questions covered in my knowledge base.";

const PAGE_TABS: Array<{ id: Page; label: string }> = [
  { id: "chat", label: "Chat" },
  { id: "pipeline", label: "Pipeline Trace" },
  { id: "knowledge", label: "Knowledge & Queue" },
];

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
  { key: "seed", label: "Seed", note: "Seeded" },
  { key: "auto", label: "Auto", note: "Auto-added" },
  { key: "pending", label: "Pending", note: "In review" },
  { key: "verified", label: "Verified", note: "Human-signed" },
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
  learnedSources?: Array<{ url: string; host: string }>;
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
      <svg viewBox="0 0 48 48" width="42" height="42" focusable="false">
        <rect
          x="1"
          y="1"
          width="46"
          height="46"
          rx="12"
          fill="var(--text)"
          stroke="var(--primary)"
          strokeWidth="1.5"
        />
        <path
          d="M24 10c8.2 4.8 11.4 11.6 8.6 20.4-8.4.2-13.3-4.9-13.3-13.2 0-2.9 1.4-5.4 4.7-7.2Z"
          fill="var(--accent)"
        />
        <path
          d="M13 36.5h22M15.5 40h17"
          stroke="var(--surface)"
          strokeWidth="1.6"
          strokeLinecap="round"
          opacity="0.85"
        />
        <path
          d="M24 30c.4-5.2 2.8-9.4 7-12.5"
          stroke="var(--surface)"
          strokeWidth="1.2"
          strokeLinecap="round"
          fill="none"
          opacity="0.75"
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

function LearningNote({ message }: { message: ChatMessage }) {
  const learning = message.learning;
  if (!learning?.triggered) {
    return null;
  }

  const decision = learning.decision;
  if (decision === "added") {
    const links = message.learnedSources ?? [];
    return (
      <p className="learning-note learning-note-added">
        <span className="learning-check" aria-hidden="true">
          ✓
        </span>
        <span>
          Learned from{" "}
          {links.length > 0
            ? links.map((link, index) => (
                <span key={link.url}>
                  {index > 0 ? ", " : ""}
                  <a
                    className="learning-source"
                    href={link.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={link.url}
                  >
                    {link.host}
                  </a>
                </span>
              ))
            : "a trusted source"}
          . Ask again to get the answer.
        </span>
      </p>
    );
  }
  if (decision === "queued") {
    return (
      <p className="learning-note">
        Sent for review. I can answer once it’s approved.
      </p>
    );
  }
  if (
    decision === "rejected" ||
    decision === "failed" ||
    decision === "no_sources"
  ) {
    return <p className="learning-note">I couldn’t learn this one.</p>;
  }
  if (
    !decision ||
    decision === "not_gap" ||
    decision.startsWith("ignored")
  ) {
    return null;
  }
  return <p className="learning-note">I couldn’t learn this one.</p>;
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

function MessageSources({ citations }: { citations: Citation[] }) {
  const visible: Citation[] = [];
  const seenHosts = new Set<string>();
  for (const citation of citations) {
    const key = (citation.host || citation.url).toLowerCase();
    if (seenHosts.has(key)) {
      continue;
    }
    seenHosts.add(key);
    visible.push(citation);
  }
  if (visible.length === 0) {
    return null;
  }
  return (
    <div className="message-sources" aria-label="Answer sources">
      {visible.map((citation) => (
        <a
          key={citation.url}
          className="message-source"
          href={citation.url}
          target="_blank"
          rel="noopener noreferrer"
          title={`${citation.note} · ${citation.url}`}
        >
          <span>{citation.host || "source"}</span>
          <ExternalIcon />
        </a>
      ))}
    </div>
  );
}

function EntrySources({ urls }: { urls: string[] }) {
  const links = uniqueSourceDomains(urls);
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
  const [page, setPage] = useState<Page>("chat");

  const [kb, setKb] = useState<KBEntry[]>([]);
  const [pending, setPending] = useState<PendingEntry[]>([]);
  const [runs, setRuns] = useState<PipelineRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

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
  const kbIdsRef = useRef<Set<string>>(new Set());

  const nextMessageId = () => {
    messageIdRef.current += 1;
    return `msg_${messageIdRef.current}`;
  };

  const refreshKb = useCallback(async (): Promise<KBEntry[] | null> => {
    try {
      const data = await apiGet<unknown>("/kb");
      const entries = toKBEntries(data);
      setKb(entries);
      kbIdsRef.current = new Set(entries.map((entry) => entry.id));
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
    if (page === "pipeline") {
      void refreshLog(false);
    } else if (page === "knowledge") {
      void refreshKb();
      void refreshPending();
    }
  }, [page, refreshKb, refreshPending, refreshLog]);

  useEffect(() => {
    if (page === "chat" && (messages.length > 0 || isSending)) {
      threadEndRef.current?.scrollIntoView({ block: "nearest" });
    }
  }, [messages, isSending, page]);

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

  const vaultCitations = useMemo(() => sourceShelf(kb, 3), [kb]);

  const activeRun = useMemo(() => {
    for (let index = runs.length - 1; index >= 0; index -= 1) {
      if (!runs[index].ended_at) {
        return runs[index];
      }
    }
    return null;
  }, [runs]);

  const fallbackRun = activeRun ?? (runs.length > 0 ? runs[runs.length - 1] : null);

  const selectedRun = useMemo(() => {
    if (selectedRunId) {
      const match = runs.find((run) => run.run_id === selectedRunId);
      if (match) {
        return match;
      }
    }
    return fallbackRun;
  }, [runs, selectedRunId, fallbackRun]);

  const runsNewestFirst = useMemo(() => [...runs].reverse(), [runs]);

  const runActive = Boolean(activeRun);

  const ask = async (overrideQuestion?: string) => {
    const question = (overrideQuestion ?? draft).trim();
    if (!question || isSending) {
      return;
    }

    const beforeKbIds = new Set(kbIdsRef.current);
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
        setSelectedRunId(null);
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
        const isFallback = learning.triggered || answer === FALLBACK_MESSAGE;
        const displayText = isFallback ? FALLBACK_MESSAGE : answer;
        const refreshedKb = await refreshKb();
        const currentKb = refreshedKb ?? kb;
        const citations = isFallback
          ? []
          : findCitations(question, displayText, currentKb);

        let learnedSources: Array<{ url: string; host: string }> = [];
        if (learning.triggered && learning.decision === "added") {
          const newAutoEntries = currentKb.filter(
            (entry) =>
              entry.added_by === "auto" &&
              (!beforeKbIds.has(entry.id) || beforeKbIds.size === 0),
          );
          const latestEntry = [...newAutoEntries].sort((a, b) => {
            const aTime = a.added_at ? Date.parse(a.added_at) : 0;
            const bTime = b.added_at ? Date.parse(b.added_at) : 0;
            return bTime - aTime;
          })[0];
          if (latestEntry) {
            learnedSources = uniqueSourceDomains(latestEntry.sources);
          }
        }

        await Promise.allSettled([refreshPending(), refreshLog(false)]);
        setMessages((current) => [
          ...current,
          {
            id: nextMessageId(),
            role: "assistant",
            text: displayText,
            mode: "auto",
            learning,
            citations,
            learnedSources,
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
        const isFallback = answer === FALLBACK_MESSAGE;
        const citations = isFallback ? [] : findCitations(question, answer, kb);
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
      const message = errorMessage(err);
      setChatError(message);
      if (mode === "auto") {
        setMessages((current) => [
          ...current,
          {
            id: nextMessageId(),
            role: "assistant",
            text: FALLBACK_MESSAGE,
            mode: "auto",
            learning: {
              triggered: true,
              decision: "failed",
              reason: message,
              new_answer: null,
            },
            citations: [],
            learnedSources: [],
          },
        ]);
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

  const runTone = decisionTone(selectedRun?.decision);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="header-inner">
          <button
            type="button"
            className="brand"
            onClick={() => setPage("chat")}
            aria-label="Tax Ledger — open Chat page"
          >
            <BrandMark />
            <span className="brand-name">Tax Ledger</span>
          </button>

          <nav className="page-tabs" aria-label="Main pages">
            {PAGE_TABS.map((tab) => (
              <button
                key={tab.id}
                type="button"
                className={`page-tab ${page === tab.id ? "page-tab-active" : ""}`}
                aria-current={page === tab.id ? "page" : undefined}
                onClick={() => setPage(tab.id)}
              >
                {tab.label}
              </button>
            ))}
          </nav>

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

      {page === "chat" && (
        <main className="page-content chat-page">
          <section className="chat-column" aria-label="Tax chat">
            <div className="chat-vault">
              <div className="chat-vault-head">
                <div className="chat-vault-title-wrap">
                  <span className="folio">Ledger vault</span>
                  <h2 className="chat-vault-title">
                    Tax Filing &amp; Ledger Vault
                  </h2>
                </div>
                <span className="ring-badge">
                  <span className="ring-badge-dot" aria-hidden="true" />
                  Click a plate
                </span>
              </div>

              <div className="ring-stage chat-vault-stage">
                <KnowledgeRing counts={ringCounts} />
              </div>
            </div>

            <div className="chat-thread" aria-live="polite">
              <div className="chat-thread-inner">
                {messages.length === 0 && !isSending && (
                  <div
                    className="starter-questions"
                    aria-label="Starter tax questions"
                  >
                    {STARTER_QUESTIONS.map((question) => (
                      <button
                        key={question}
                        type="button"
                        className="starter-question"
                        onClick={() => void ask(question)}
                      >
                        {question}
                      </button>
                    ))}
                  </div>
                )}

                {messages.map((message) => (
                  <div key={message.id} className={`msg msg-${message.role}`}>
                    <div className="bubble">{message.text}</div>
                    {message.role === "assistant" &&
                      message.citations.length > 0 && (
                        <MessageSources citations={message.citations} />
                      )}
                    {message.role === "assistant" && message.mode === "auto" && (
                      <LearningNote message={message} />
                    )}
                  </div>
                ))}

                {isSending && (
                  <div className="chat-status" role="status" aria-live="polite">
                    <span className="typing-dots" aria-hidden="true">
                      <i />
                      <i />
                      <i />
                    </span>
                    <span>
                      {mode === "auto" ? "Learning…" : "Thinking…"}
                    </span>
                  </div>
                )}
                <div ref={threadEndRef} />
              </div>
            </div>

            <div className="chat-controls">
              <div className="chat-controls-inner">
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
                          ? "Ask a tax question…"
                          : "Ask the strict tax bot…"
                      }
                      rows={2}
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
                </form>
              </div>
            </div>
          </section>
        </main>
      )}

      {page === "pipeline" && (
        <main className="page-content pipeline-page">
          <section className="page-heading">
            <div>
              <span className="folio">Pipeline trace</span>
              <h1>Run trace.</h1>
              <p className="page-lede">
                Inspect every learning run, step by step.
              </p>
            </div>
            <div className="page-tools">
              <span
                className={`status-pill ${runActive ? "status-live" : "status-idle"}`}
              >
                <span className="status-dot" aria-hidden="true" />
                {runActive ? "Run in progress" : "Latest run"}
              </span>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => void refreshLog(false)}
                disabled={logLoading}
              >
                <RefreshIcon />
                {logLoading ? "Refreshing…" : "Refresh"}
              </button>
            </div>
          </section>

          <div className="pipeline-layout">
            <section className="run-history" aria-label="Run history">
              <div className="sheet-section-head">
                <div>
                  <span className="folio">Runs</span>
                  <h2>Run history</h2>
                </div>
                <span className="count-chip tabular">
                  {runs.length} {runs.length === 1 ? "run" : "runs"}
                </span>
              </div>

              {pipelineError && (
                <ErrorBanner
                  message={pipelineError}
                  onDismiss={() => setPipelineError(null)}
                />
              )}

              {logLoading && runs.length === 0 && (
                <p className="loading-note">Reading the trace…</p>
              )}

              {!logLoading && runs.length === 0 && !pipelineError && (
                <div className="empty-state compact">
                  <p className="empty-title">No runs on record yet.</p>
                  <p>
                    Ask a gap question in Chat with Chat-Auto selected; runs will
                    appear here as the loop works.
                  </p>
                </div>
              )}

              {runsNewestFirst.length > 0 && (
                <div className="run-table-wrap">
                  <table className="run-table">
                    <caption className="sr-only">
                      Pipeline runs, newest first
                    </caption>
                    <thead>
                      <tr>
                        <th scope="col">Run ID</th>
                        <th scope="col">Question</th>
                        <th scope="col">Verdict</th>
                        <th scope="col">Started</th>
                        <th scope="col">Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {runsNewestFirst.map((run, index) => {
                        const isSelected = selectedRun?.run_id === run.run_id;
                        const tone = decisionTone(run.decision);
                        const selectRun = () => setSelectedRunId(run.run_id);
                        return (
                          <tr
                            key={`${run.run_id}-${index}`}
                            className={`run-row ${isSelected ? "run-row-active" : ""}`}
                            tabIndex={0}
                            onClick={selectRun}
                            onKeyDown={(event) => {
                              if (event.key === "Enter" || event.key === " ") {
                                event.preventDefault();
                                selectRun();
                              }
                            }}
                          >
                            <td className="run-cell-id">
                              <code className="run-id">{run.run_id || "run"}</code>
                            </td>
                            <td className="run-cell-question">
                              {run.question || "(question not recorded)"}
                            </td>
                            <td>
                              <span className={`badge badge-${tone}`}>
                                {run.decision ??
                                  (run.ended_at ? "no decision" : "in progress")}
                              </span>
                            </td>
                            <td className="run-cell-time tabular">
                              {run.started_at ? (
                                <time dateTime={run.started_at}>
                                  {formatClock(run.started_at)}
                                </time>
                              ) : (
                                "—"
                              )}
                            </td>
                            <td className="run-cell-status tabular">
                              {run.ended_at ? (
                                <span>
                                  ended{" "}
                                  <time dateTime={run.ended_at}>
                                    {formatClock(run.ended_at)}
                                  </time>
                                </span>
                              ) : (
                                <span className="run-live">
                                  <span className="live-dot" aria-hidden="true" />
                                  live
                                </span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section className="run-detail" aria-label="Selected run detail">
              {logLoading && !selectedRun && (
                <p className="loading-note">Reading the trace…</p>
              )}

              {!logLoading && !selectedRun && !pipelineError && (
                <div className="empty-state">
                  <p className="empty-title">Nothing to inspect yet.</p>
                  <p>
                    Once a Chat-Auto question triggers learning, its steps and
                    final verdict appear here live.
                  </p>
                </div>
              )}

              {selectedRun && (
                <>
                  <div className="run-detail-head">
                    <div>
                      <code className="run-id">{selectedRun.run_id || "run"}</code>
                      <h2 className="run-question">
                        {selectedRun.question || "(question not recorded)"}
                      </h2>
                    </div>
                    <div className="run-times tabular">
                      <span>
                        Started{" "}
                        <time dateTime={selectedRun.started_at}>
                          {formatClock(selectedRun.started_at)}
                        </time>
                      </span>
                      <span>
                        {selectedRun.ended_at ? (
                          <>
                            Ended{" "}
                            <time dateTime={selectedRun.ended_at}>
                              {formatClock(selectedRun.ended_at)}
                            </time>
                          </>
                        ) : (
                          "In flight"
                        )}
                      </span>
                    </div>
                  </div>

                  {!selectedRun.ended_at && (
                    <div className="progress-card">
                      <span className="live-dot" aria-hidden="true" />
                      A run is in progress. Refresh to check for fresh steps.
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

                  <div className="steps-head">
                    <h3 className="steps-title">Step-by-step timeline</h3>
                    <span className="count-chip tabular">
                      {selectedRun.steps.length}{" "}
                      {selectedRun.steps.length === 1 ? "step" : "steps"}
                    </span>
                  </div>

                  {selectedRun.steps.length > 0 ? (
                    <ol className="step-timeline">
                      {selectedRun.steps.map((step, index) => {
                        const tone = stepTone(step.status);
                        return (
                          <li
                            className={`step-item step-item-${tone}`}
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
                                <span className="step-name">
                                  {stepLabel(step.name)}
                                </span>
                                <span className="step-code">{step.name}</span>
                                <span className={`step-status step-status-${tone}`}>
                                  {step.status || "unknown"}
                                </span>
                                {step.time && (
                                  <time className="step-time tabular" dateTime={step.time}>
                                    {formatClock(step.time)}
                                  </time>
                                )}
                              </div>
                              {step.detail && (
                                <p className="step-detail">{step.detail}</p>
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
            </section>
          </div>
        </main>
      )}

      {page === "knowledge" && (
        <main className="page-content knowledge-page">
          <section className="page-heading">
            <div>
              <span className="folio">Knowledge &amp; queue</span>
              <h1>Ledger &amp; review.</h1>
              <p className="page-lede">
                {kb.length} {kb.length === 1 ? "fact" : "facts"} ·{" "}
                {pendingOnly.length} awaiting review · {autoCount} auto-learned
              </p>
            </div>
            <div className="page-tools knowledge-tools">
              <div className="knowledge-pills">
                <span
                  className="pill pill-seed tabular"
                  title="Seed entries restored from data/kb.seed.json"
                >
                  <span className="pill-dot" aria-hidden="true" />
                  Seed{" "}
                  <strong>
                    {seedCount}/{EXPECTED_SEED_COUNT}
                  </strong>
                </span>
                <span
                  className="pill pill-reminder"
                  title="Before a demo, run: venv/bin/python scripts/reset_demo_state.py"
                >
                  <RefreshIcon />
                  Reset reminder
                </span>
              </div>
              <p className="reset-hint">
                Before a demo:{" "}
                <code>venv/bin/python scripts/reset_demo_state.py</code>
              </p>
            </div>
          </section>

          <section className="vault-panel" aria-labelledby="ring-heading">
            <div className="vault-panel-head">
              <div>
                <span className="folio">Ledger vault</span>
                <h2 id="ring-heading" className="vault-title">
                  Tax Filing &amp; Ledger Vault
                </h2>
                <p className="vault-caption">
                  Four record states in one source-checked ledger. The live
                  sculpture sits on the Chat page.
                </p>
              </div>
              <span className="ring-badge">
                <span className="ring-badge-dot" aria-hidden="true" />
                Ledger summary
              </span>
            </div>

            <div className="vault-layout vault-layout-info">
              <div className="ring-legend" aria-label="Knowledge vault tallies">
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

              <details className="source-shelf">
                <summary>
                  <span>Source shelf</span>
                  <span className="source-shelf-count tabular">
                    {vaultCitations.length} validated
                  </span>
                </summary>
                <div className="source-shelf-body">
                  <CitationLinks
                    citations={vaultCitations}
                    emptyText="No validated sources yet."
                  />
                </div>
              </details>
            </div>
          </section>

          <div className="knowledge-grid">
            <section className="knowledge-sheet" aria-labelledby="kb-heading">
              <div className="sheet-section-head">
                <div>
                  <span className="folio">Ledger</span>
                  <h2 id="kb-heading">Knowledge base</h2>
                  <p className="section-sub">Auto-learned entries marked.</p>
                </div>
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
                    <p className="empty-title">No facts yet.</p>
                    <p>
                      Run <code>venv/bin/python scripts/reset_demo_state.py</code>{" "}
                      to restore the seeds.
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
                        <time className="entry-date tabular" dateTime={entry.added_at}>
                          {formatDay(entry.added_at)}
                        </time>
                      )}
                    </div>
                    <h3 className="kb-topic">{entry.topic}</h3>
                    <p className="kb-content">{entry.content}</p>
                    {entry.applies_to && entry.applies_to !== "not stated" && (
                      <p className="kb-applies">
                        Applies to · {entry.applies_to}
                      </p>
                    )}
                    <EntrySources urls={entry.sources} />
                  </article>
                ))}
              </div>
            </section>

            <section className="queue-sheet" aria-labelledby="queue-heading">
              <div className="sheet-section-head">
                <div>
                  <span className="folio">Review</span>
                  <h2 id="queue-heading">Review queue</h2>
                  <p className="section-sub">Pending drafts only.</p>
                </div>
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
                      <p className="empty-title">Queue clear.</p>
                      <p>Drafts awaiting a human signature land here.</p>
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
            </section>
          </div>
        </main>
      )}

      {page !== "chat" && (
        <footer className="page-foot">
          <span>Tax Ledger · local JSON files only</span>
          <span>Validated http(s) sources only.</span>
        </footer>
      )}
    </div>
  );
}
