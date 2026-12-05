import { useState } from "react";
import { cn } from "../lib/utils";
import {
  KIND_LABEL,
  approx,
  formatCost,
  formatDuration,
  formatTokens,
  type HarnessTally,
  type RunStats,
} from "../lib/usage";
import { Card, Heading } from "./ui";

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-faint">{label}</div>
      <div className="font-serif text-xl tabular-nums text-ink">{value}</div>
      {note && <div className="text-xs text-muted">{note}</div>}
    </div>
  );
}

/** How the harness served its requests: answered, waits, corrections. */
export function HarnessStats({ harness }: { harness: HarnessTally }) {
  const served = Math.max(harness.requests, 1);
  return (
    <div className="@container rounded-md bg-tint p-3.5">
    <div className="grid grid-cols-2 gap-4 @xl:grid-cols-4">
      <Tile label="Answered by the harness" value={String(harness.requests)} note={harness.declined ? `${harness.declined} declined` : undefined} />
      <Tile label="Wait per request" value={formatDuration(harness.wait_seconds / served)} note="until the harness took it" />
      <Tile label="Work per request" value={formatDuration(harness.work_seconds / served)} note="until its answer was accepted" />
      <Tile
        label="Answers refused"
        value={String(harness.refused)}
        note={harness.retaken ? `${harness.retaken} offered again` : "wrong schema, then corrected"}
      />
    </div>
    </div>
  );
}

/** Execution statistics of a book: the run in progress or last, or all its runs. */
export function RunStatsCard({
  stats,
  bookStats,
  running,
}: {
  stats: RunStats | null;
  bookStats: RunStats | null;
  running: boolean;
}) {
  const [all, setAll] = useState(false);
  const runs = bookStats?.runs ?? 0;
  const shown = all && bookStats ? bookStats : stats;
  if (!shown || !shown.totals.calls) return null;
  const t = shown.totals;
  const harnessRun = shown.rows.some((r) => r.provider === "harness");
  const estimated = approx(t);

  return (
    <Card aria-labelledby="usage-title" className="flex flex-col gap-4 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Heading id="usage-title" className="text-xl">
          Usage
        </Heading>
        {runs > 1 && (
          <div role="radiogroup" aria-label="Runs" className="flex gap-1.5">
            {[false, true].map((value) => (
              <button
                key={String(value)}
                type="button"
                role="radio"
                aria-checked={all === value}
                onClick={() => setAll(value)}
                className={cn(
                  "h-8 rounded-full border px-3.5 text-[13px] transition-colors",
                  all === value ? "border-ink bg-ink text-on-ink" : "border-line-strong bg-surface text-ink hover:bg-tint",
                )}
              >
                {value ? `All ${runs} runs` : running ? "This run" : "Last run"}
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="grid grid-cols-2 gap-4 sm:grid-cols-5">
        <Tile label="Model calls" value={String(t.calls)} note={t.failed ? `${t.failed} failed, retried` : "none failed"} />
        <Tile
          label="Tokens in"
          value={estimated + formatTokens(t.input_tokens)}
          note={t.cached_tokens ? `${formatTokens(t.cached_tokens)} from cache` : undefined}
        />
        <Tile
          label="Tokens out"
          value={estimated + formatTokens(t.output_tokens)}
          note={t.reasoning_tokens ? `${formatTokens(t.reasoning_tokens)} thinking` : undefined}
        />
        <Tile
          label="Cost"
          value={harnessRun && t.cost === null ? "—" : formatCost(t.cost, t.cost_complete)}
          note={
            harnessRun && t.cost === null
              ? "billed by your harness"
              : t.cost === null
                ? "price unknown"
                : t.cost_complete
                  ? "at current prices"
                  : "some prices unknown"
          }
        />
        <Tile label="Time in model calls" value={formatDuration(t.seconds)} note={`run time ${formatDuration(shown.elapsed)}`} />
      </div>

      {shown.harness && <HarnessStats harness={shown.harness} />}

      <div className="overflow-x-auto rounded-md border border-line">
        <table className="w-full min-w-120 text-sm">
          <thead>
            <tr className="border-b border-line text-left text-xs text-faint">
              <th className="px-3 py-2 font-medium">Model</th>
              <th className="px-3 py-2 font-medium">Step</th>
              <th className="px-3 py-2 text-right font-medium">Calls</th>
              <th className="px-3 py-2 text-right font-medium">In · out</th>
              <th className="px-3 py-2 text-right font-medium">Avg time</th>
              <th className="px-3 py-2 text-right font-medium">Cost</th>
            </tr>
          </thead>
          <tbody>
            {shown.rows
              .filter((r) => r.calls)
              .map((r) => (
                <tr key={`${r.provider}/${r.model}/${r.kind}`} className="border-b border-line last:border-0">
                  <td className="max-w-48 truncate px-3 py-2 font-mono text-[13px]" title={`${r.provider} · ${r.model}`}>
                    {r.model}
                  </td>
                  <td className="px-3 py-2 text-muted">{KIND_LABEL[r.kind] ?? r.kind}</td>
                  <td className="px-3 py-2 text-right tabular-nums">
                    {r.calls}
                    {r.failed > 0 && <span className="text-xs text-warn"> ({r.failed} failed)</span>}
                  </td>
                  <td className="px-3 py-2 text-right tabular-nums text-muted">
                    {approx(r)}
                    {formatTokens(r.input_tokens)} · {formatTokens(r.output_tokens)}
                  </td>
                  <td className="px-3 py-2 text-right tabular-nums text-muted">{formatDuration(r.seconds / r.calls)}</td>
                  <td className="px-3 py-2 text-right tabular-nums">{formatCost(r.cost)}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      {t.estimated > 0 && (
        <p className="m-0 text-xs text-faint">
          ~ estimated from the text sent and received:{" "}
          {harnessRun ? "a harness reports no token counts" : "this provider reported no token counts"}
          {t.estimated < t.calls ? ` (${t.estimated} of ${t.calls} calls)` : ""}.
        </p>
      )}
    </Card>
  );
}
