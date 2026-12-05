import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Loader2 } from "lucide-react";
import { api } from "../lib/api";
import { bookTitle, cn } from "../lib/utils";
import {
  KIND_LABEL,
  approx,
  formatCost,
  formatDuration,
  formatTokens,
  type RunStats,
  type StatsTotals,
  type UsagePage as Usage,
} from "../lib/usage";
import { HarnessStats } from "../components/RunStatsCard";
import { ProviderLogo } from "../components/ProviderLogo";
import { Card, Heading, Page, StatusPill } from "../components/ui";

const PERIODS = [
  { days: 7, label: "7 days" },
  { days: 30, label: "30 days" },
  { days: 90, label: "90 days" },
  { days: 0, label: "All" },
];

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-faint">{label}</div>
      <div className="font-serif text-[28px] leading-tight tabular-nums text-ink">{value}</div>
      {note && <div className="text-xs text-muted">{note}</div>}
    </div>
  );
}

function costNote(t: StatsTotals, harness: boolean) {
  if (harness && t.cost === null) return "billed by your harness";
  if (t.cost === null) return "prices unknown";
  return t.cost_complete ? "at the prices of each run" : "some prices unknown";
}

function Totals({ stats, harness = false }: { stats: RunStats; harness?: boolean }) {
  const t = stats.totals;
  return (
    <div className="grid grid-cols-2 gap-5 sm:grid-cols-4">
      <Stat label="Model calls" value={String(t.calls)} note={t.failed ? `${t.failed} failed` : "none failed"} />
      <Stat
        label="Tokens in"
        value={approx(t) + formatTokens(t.input_tokens)}
        note={t.cached_tokens ? `${formatTokens(t.cached_tokens)} from cache` : undefined}
      />
      <Stat
        label="Tokens out"
        value={approx(t) + formatTokens(t.output_tokens)}
        note={t.reasoning_tokens ? `${formatTokens(t.reasoning_tokens)} thinking` : undefined}
      />
      <Stat label="Cost" value={formatCost(t.cost, t.cost_complete)} note={costNote(t, harness)} />
    </div>
  );
}

/** Consecutive days from the first to the last (or the period's start), missing ones at zero. */
function fillDays(daily: Usage["daily"], days: number) {
  if (!daily.length && !days) return [];
  const byDate = new Map(daily.map((d) => [d.date, d]));
  const end = new Date();
  const start = days ? new Date(end.getTime() - (days - 1) * 86_400_000) : new Date(`${daily[0].date}T00:00:00Z`);
  const out: { date: string; day: Usage["daily"][number] | null }[] = [];
  for (let t = Date.UTC(start.getUTCFullYear(), start.getUTCMonth(), start.getUTCDate()); t <= end.getTime(); t += 86_400_000) {
    const date = new Date(t).toISOString().slice(0, 10);
    out.push({ date, day: byDate.get(date) ?? null });
  }
  return out;
}

const shortDate = (date: string) =>
  new Date(`${date}T00:00:00Z`).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

/** Tokens per day: one bar per day, hover for the day's numbers. */
function DailyChart({ daily, days }: { daily: Usage["daily"]; days: number }) {
  const series = useMemo(() => fillDays(daily, days), [daily, days]);
  const [hover, setHover] = useState<number | null>(null);
  const max = Math.max(1, ...series.map((s) => (s.day ? s.day.input_tokens + s.day.output_tokens : 0)));
  if (!series.length) return null;
  const active = hover !== null ? series[hover] : null;
  const labelEvery = Math.ceil(series.length / 8);

  return (
    <Card aria-labelledby="daily-title" className="flex flex-col gap-3 p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <Heading id="daily-title" className="text-xl">
          Tokens per day
        </Heading>
        <span className="text-xs text-faint">input and output tokens of the runs started that day</span>
      </div>
      <div className="relative">
        <div className="pointer-events-none absolute inset-x-0 top-0 flex items-center gap-2 text-[11px] text-faint">
          <span className="tabular-nums">{formatTokens(max)}</span>
          <span className="h-px flex-1 bg-line" />
        </div>
        <div
          className="flex h-44 items-end gap-0.5 border-b border-line-strong pt-4"
          onMouseLeave={() => setHover(null)}
          role="list"
          aria-label="Tokens per day"
        >
          {series.map((s, i) => {
            const total = s.day ? s.day.input_tokens + s.day.output_tokens : 0;
            return (
              <div
                key={s.date}
                role="listitem"
                tabIndex={0}
                aria-label={`${shortDate(s.date)}: ${formatTokens(total)} tokens, ${s.day?.calls ?? 0} calls`}
                onMouseEnter={() => setHover(i)}
                onFocus={() => setHover(i)}
                onBlur={() => setHover(null)}
                className="flex h-full min-w-0 flex-1 cursor-default items-end outline-none"
              >
                <div
                  className={cn(
                    "w-full rounded-t-[4px] transition-opacity",
                    total ? "bg-accent" : "",
                    hover !== null && hover !== i && "opacity-45",
                  )}
                  style={{ height: total ? `${Math.max(2, (total / max) * 100)}%` : 0 }}
                />
              </div>
            );
          })}
        </div>
        {active && hover !== null && (
          <div
            className="pointer-events-none absolute top-6 z-10 w-48 rounded-md border border-line bg-surface p-3 text-xs shadow-[0_8px_24px_rgba(27,36,51,0.12)]"
            style={{
              left: `clamp(0px, calc(${((hover + 0.5) / series.length) * 100}% - 96px), calc(100% - 192px))`,
            }}
          >
            <div className="mb-1.5 font-semibold text-ink">{shortDate(active.date)}</div>
            {active.day ? (
              <dl className="m-0 grid grid-cols-2 gap-x-3 gap-y-1 text-muted">
                <dt>Tokens in</dt>
                <dd className="m-0 text-right tabular-nums text-ink">
                  {approx(active.day)}
                  {formatTokens(active.day.input_tokens)}
                </dd>
                <dt>Tokens out</dt>
                <dd className="m-0 text-right tabular-nums text-ink">
                  {approx(active.day)}
                  {formatTokens(active.day.output_tokens)}
                </dd>
                <dt>Calls</dt>
                <dd className="m-0 text-right tabular-nums text-ink">{active.day.calls}</dd>
                <dt>Cost</dt>
                <dd className="m-0 text-right tabular-nums text-ink">
                  {formatCost(active.day.cost, active.day.cost_complete)}
                </dd>
              </dl>
            ) : (
              <span className="text-muted">No runs</span>
            )}
          </div>
        )}
        <div className="mt-1.5 flex gap-0.5 text-[11px] text-faint">
          {series.map((s, i) => (
            <span key={s.date} className="min-w-0 flex-1 overflow-visible whitespace-nowrap">
              {i % labelEvery === 0 ? shortDate(s.date) : ""}
            </span>
          ))}
        </div>
      </div>
    </Card>
  );
}

/** The rows of every run, one per model (steps added up). */
function byModel(stats: RunStats) {
  const models = new Map<string, RunStats["rows"][number] & { kinds: string[] }>();
  for (const r of stats.rows) {
    const key = `${r.provider}/${r.model}`;
    const m = models.get(key);
    if (!m) {
      models.set(key, { ...r, kinds: [r.kind] });
      continue;
    }
    for (const f of ["calls", "failed", "input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens", "seconds", "estimated"] as const) {
      m[f] += r[f];
    }
    m.cost = m.cost === null || r.cost === null ? null : m.cost + r.cost;
    m.kinds.push(r.kind);
  }
  return [...models.values()].sort((a, b) => b.input_tokens + b.output_tokens - (a.input_tokens + a.output_tokens));
}

export function UsagePage() {
  const [days, setDays] = useState(30);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    const load = () =>
      api
        .getUsage(days)
        .then((u) => current && (setUsage(u), setError(null)))
        .catch((e) => current && setError(e instanceof Error ? e.message : "Could not load the statistics"));
    load();
    const timer = setInterval(load, 10_000); // runs in progress count live
    return () => {
      current = false;
      clearInterval(timer);
    };
  }, [days]);

  const periods = (
    <div role="radiogroup" aria-label="Period" className="flex gap-1.5">
      {PERIODS.map((p) => (
        <button
          key={p.days}
          type="button"
          role="radio"
          aria-checked={days === p.days}
          onClick={() => setDays(p.days)}
          className={cn(
            "h-8 rounded-full border px-3.5 text-[13px] transition-colors",
            days === p.days ? "border-ink bg-ink text-on-ink" : "border-line-strong bg-surface text-ink hover:bg-tint",
          )}
        >
          {p.label}
        </button>
      ))}
    </div>
  );

  return (
    <Page
      title="Usage"
      description="Model calls, tokens, time and cost of every run, through API providers or the MCP harness."
      actions={periods}
      wide
    >
      {error && <p className="m-0 text-sm text-danger">{error}</p>}
      {!usage && !error && (
        <div className="flex items-center gap-2 text-sm text-muted">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> Loading…
        </div>
      )}
      {usage && usage.runs === 0 && (
        <Card className="p-6 text-sm text-muted">No runs in this period. Statistics appear here once a book is translated.</Card>
      )}
      {usage && usage.runs > 0 && (
        <>
          <Card aria-labelledby="all-title" className="flex flex-col gap-4 p-5">
            <div className="flex items-baseline justify-between gap-3">
              <Heading id="all-title" className="text-xl">
                In all
              </Heading>
              <span className="text-sm text-muted">
                {usage.runs} {usage.runs === 1 ? "run" : "runs"} · {formatDuration(usage.all.totals.seconds)} in model calls
              </span>
            </div>
            <Totals stats={usage.all} />
          </Card>

          <div className="grid gap-5 lg:grid-cols-2">
            {(
              [
                ["api", "API providers", "Calls made by Translatio with your keys: tokens as the providers report them."],
                ["harness", "MCP harness", "Requests answered by your harness: tokens estimated from the text exchanged."],
              ] as const
            ).map(([key, title, note]) => {
              const stats = usage[key];
              return (
                <Card key={key} aria-labelledby={`${key}-title`} className="flex flex-col gap-4 p-5">
                  <div>
                    <Heading id={`${key}-title`} className="text-xl">
                      {title}
                    </Heading>
                    <p className="m-0 mt-1 text-xs text-faint">{note}</p>
                  </div>
                  {stats ? (
                    <>
                      <Totals stats={stats} harness={key === "harness"} />
                      {stats.harness && <HarnessStats harness={stats.harness} />}
                    </>
                  ) : (
                    <p className="m-0 text-sm text-muted">No runs in this period.</p>
                  )}
                </Card>
              );
            })}
          </div>

          <DailyChart daily={usage.daily} days={usage.days} />

          <div className="grid gap-5 lg:grid-cols-2">
            <Card aria-labelledby="models-title" className="overflow-hidden">
              <Heading id="models-title" className="border-b border-line px-5 py-3.5 text-xl">
                Models
              </Heading>
              <div className="overflow-x-auto">
                <table className="w-full min-w-120 text-sm">
                  <thead>
                    <tr className="border-b border-line text-left text-xs text-faint">
                      <th className="px-5 py-2 font-medium">Model</th>
                      <th className="px-3 py-2 text-right font-medium">Calls</th>
                      <th className="px-3 py-2 text-right font-medium">In · out</th>
                      <th className="px-5 py-2 text-right font-medium">Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {byModel(usage.all).map((m) => (
                      <tr key={`${m.provider}/${m.model}`} className="border-b border-line last:border-0">
                        <td className="px-5 py-2.5">
                          <span className="flex items-center gap-2">
                            <ProviderLogo providerType={m.provider} modelId={m.model} className="h-4 w-4 shrink-0" />
                            <span className="min-w-0">
                              <span className="block truncate font-mono text-[13px] text-ink">{m.model}</span>
                              <span className="block text-xs text-faint">
                                {[...new Set(m.kinds)].map((k) => KIND_LABEL[k] ?? k).join(" · ")}
                              </span>
                            </span>
                          </span>
                        </td>
                        <td className="px-3 py-2.5 text-right tabular-nums">{m.calls}</td>
                        <td className="px-3 py-2.5 text-right tabular-nums text-muted">
                          {approx(m)}
                          {formatTokens(m.input_tokens)} · {formatTokens(m.output_tokens)}
                        </td>
                        <td className="px-5 py-2.5 text-right tabular-nums">
                          {m.provider === "harness" && m.cost === null ? "harness" : formatCost(m.cost)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>

            <Card aria-labelledby="books-title" className="overflow-hidden">
              <Heading id="books-title" className="border-b border-line px-5 py-3.5 text-xl">
                Books
              </Heading>
              <div className="overflow-x-auto">
                <table className="w-full min-w-120 text-sm">
                  <thead>
                    <tr className="border-b border-line text-left text-xs text-faint">
                      <th className="px-5 py-2 font-medium">Book</th>
                      <th className="px-3 py-2 text-right font-medium">Runs</th>
                      <th className="px-3 py-2 text-right font-medium">Tokens</th>
                      <th className="px-5 py-2 text-right font-medium">Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {usage.books.map((b) => (
                      <tr key={b.book_id} className="border-b border-line last:border-0">
                        <td className="max-w-60 truncate px-5 py-2.5">
                          <Link to={`/translate/${b.book_id}`} className="text-ink hover:underline">
                            {bookTitle(b.filename)}
                          </Link>
                        </td>
                        <td className="px-3 py-2.5 text-right tabular-nums">{b.runs}</td>
                        <td className="px-3 py-2.5 text-right tabular-nums text-muted">
                          {approx(b)}
                          {formatTokens(b.input_tokens + b.output_tokens)}
                        </td>
                        <td className="px-5 py-2.5 text-right tabular-nums">{formatCost(b.cost, b.cost_complete)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          </div>

          <Card aria-labelledby="recent-title" className="overflow-hidden">
            <Heading id="recent-title" className="border-b border-line px-5 py-3.5 text-xl">
              Latest runs
            </Heading>
            <div className="overflow-x-auto">
              <table className="w-full min-w-180 text-sm">
                <thead>
                  <tr className="border-b border-line text-left text-xs text-faint">
                    <th className="px-5 py-2 font-medium">Started</th>
                    <th className="px-3 py-2 font-medium">Book</th>
                    <th className="px-3 py-2 font-medium">Model</th>
                    <th className="px-3 py-2 font-medium">Status</th>
                    <th className="px-3 py-2 text-right font-medium">Calls</th>
                    <th className="px-3 py-2 text-right font-medium">In · out</th>
                    <th className="px-3 py-2 text-right font-medium">Duration</th>
                    <th className="px-5 py-2 text-right font-medium">Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {usage.recent.map((r) => (
                    <tr key={r.job_id} className="border-b border-line last:border-0">
                      <td className="whitespace-nowrap px-5 py-2.5 text-muted">
                        {r.started_at ? new Date(`${r.started_at}Z`).toLocaleString() : "—"}
                      </td>
                      <td className="max-w-48 truncate px-3 py-2.5">
                        <Link to={`/translate/${r.book_id}`} className="text-ink hover:underline">
                          {bookTitle(r.filename)}
                        </Link>
                      </td>
                      <td className="px-3 py-2.5">
                        <span className="flex items-center gap-2">
                          <ProviderLogo providerType={r.provider} modelId={r.model} className="h-4 w-4 shrink-0" />
                          <span className="max-w-40 truncate font-mono text-[13px]">{r.model}</span>
                        </span>
                      </td>
                      <td className="px-3 py-2.5">
                        <StatusPill status={r.status === "running" ? "translating" : r.status} />
                      </td>
                      <td className="px-3 py-2.5 text-right tabular-nums">{r.totals.calls}</td>
                      <td className="px-3 py-2.5 text-right tabular-nums text-muted">
                        {approx(r.totals)}
                        {formatTokens(r.totals.input_tokens)} · {formatTokens(r.totals.output_tokens)}
                      </td>
                      <td className="px-3 py-2.5 text-right tabular-nums text-muted">{formatDuration(r.elapsed)}</td>
                      <td className="px-5 py-2.5 text-right tabular-nums">
                        {r.provider === "harness" && r.totals.cost === null
                          ? "harness"
                          : formatCost(r.totals.cost, r.totals.cost_complete)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
          <p className="m-0 text-xs text-faint">
            ~ marks token counts estimated from the text exchanged: a harness, and providers that report no usage.
            Costs use the price list at the time of each run.
          </p>
        </>
      )}
    </Page>
  );
}
