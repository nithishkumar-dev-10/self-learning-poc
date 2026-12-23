export type ChatMode = "auto" | "raw";

export interface KBEntry {
  id: string;
  topic: string;
  content: string;
  sources: string[];
  added_at: string;
  added_by: string;
  score?: number;
  applies_to?: string;
}

export interface PendingEntry {
  id: string;
  question: string;
  topic: string;
  content: string;
  applies_to?: string;
  sources: string[];
  score?: number;
  validator_notes?: string;
  status: string;
  created_at?: string;
}

export interface PipelineStep {
  name: string;
  status: string;
  detail: string;
  time?: string;
}

export interface PipelineRun {
  run_id: string;
  question: string;
  started_at?: string;
  ended_at?: string | null;
  steps: PipelineStep[];
  decision?: string | null;
  reason?: string | null;
}

export interface LearningSummary {
  triggered: boolean;
  decision?: string | null;
  reason?: string | null;
  new_answer?: string | null;
}

export interface ChatAutoResponse {
  answer: string;
  learning: LearningSummary;
}

export interface Citation {
  url: string;
  host: string;
  note: string;
}

export interface RingCounts {
  seed: number;
  auto: number;
  pending: number;
  verified: number;
}
