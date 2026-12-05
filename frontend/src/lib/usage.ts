/** Execution statistics of runs (backend services/usage): types and formatting. */

export interface UsageTally {
  calls: number;
  failed: number;
  input_tokens: number;
  output_tokens: number;
  /** part of output_tokens: the model's thinking */
  reasoning_tokens: number;
  /** part of input_tokens: read from the provider's prompt cache */
  cached_tokens: number;
  /** wall time of the calls, rate-limit waits included */
  seconds: number;
  /** calls whose tokens were estimated (the model reported none: harness, fake) */
  estimated: number;
}

export interface UsageRow extends UsageTally {
  provider: string;
  model: string;
  kind: string;
  /** null: price unknown */
  cost: number | null;
}

export interface HarnessTally {
  requests: number;
  wait_seconds: number;
  work_seconds: number;
  refused: number;
  retaken: number;
  declined: number;
}

export interface RunStats {
  rows: UsageRow[];
  totals: UsageTally & { cost: number | null; cost_complete: boolean };
  harness: HarnessTally | null;
  /** seconds from the start of the run(s) */
  elapsed: number | null;
  /** book_stats only: how many runs */
  runs?: number;
}

export type StatsTotals = RunStats["totals"];

export interface UsagePage {
  days: number;
  runs: number;
  all: RunStats;
  api: RunStats | null;
  harness: RunStats | null;
  daily: (StatsTotals & { date: string })[];
  books: (StatsTotals & { book_id: number; filename: string; runs: number })[];
  recent: {
    job_id: number;
    book_id: number;
    filename: string;
    provider: string;
    model: string;
    status: string;
    started_at: string | null;
    completed_at: string | null;
    totals: StatsTotals;
    harness: HarnessTally | null;
    elapsed: number | null;
  }[];
}

export const KIND_LABEL: Record<string, string> = {
  analysis: "Analysis",
  translate: "Translation",
  review: "Review",
  doubt: "Doubt review",
  ocr: "OCR",
};

export function formatTokens(n: number) {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 10_000) return `${Math.round(n / 1000)}k`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

export function formatCost(cost: number | null | undefined, complete = true) {
  if (cost === null || cost === undefined) return "—";
  const value = cost === 0 ? "$0" : cost < 0.01 ? "< $0.01" : `$${cost < 10 ? cost.toFixed(2) : cost.toFixed(0)}`;
  return complete ? value : `${value}+`;
}

export function formatDuration(seconds: number | null | undefined) {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/** "~" in front of token counts that are (all or partly) estimates. */
export function approx(t: UsageTally) {
  return t.estimated > 0 ? "~" : "";
}
