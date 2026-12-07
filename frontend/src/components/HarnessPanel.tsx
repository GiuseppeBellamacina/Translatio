import { useEffect, useState } from "react";
import { Check, Copy, Plug } from "lucide-react";
import { api } from "../lib/api";
import { inputClass } from "../lib/styles";
import type { HarnessRequest, HarnessStatus } from "../lib/api";
import { cn } from "../lib/utils";
import { useHarness } from "../hooks/useHarness";
import { Button, Card, Heading } from "./ui";

const KIND_LABELS: Record<string, string> = {
  analysis: "Book analysis",
  translate: "Translation",
  review: "Review",
  doubt: "Doubt review",
  ocr: "Page reading (OCR)",
  text: "Text",
};

/** What to type in the MCP client once the run is configured and started on the site. */
export const HARNESS_COMMAND = "/mcp__translatio__work";

function seconds(s: number) {
  if (s < 60) return `${Math.round(s)} s`;
  return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

/** "Connected" / "Not connected" with the time the harness was last seen. */
export function HarnessConnection({ status, short = false }: { status: HarnessStatus | null; short?: boolean }) {
  const connected = !!status?.connected;
  const seen = status?.last_seen_seconds;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 text-xs font-medium",
        connected ? "text-accent" : "text-warn",
      )}
      title={seen != null ? `Last seen ${seconds(seen)} ago` : "Never seen since the server started"}
    >
      <span
        className={cn("h-1.5 w-1.5 rounded-full bg-current", status?.listening && "animate-pulse")}
        aria-hidden="true"
      />
      {short
        ? connected
          ? "Connected"
          : "Not connected"
        : connected
          ? status?.listening
            ? "Harness listening"
            : "Harness connected"
          : "No harness connected"}
    </span>
  );
}

function RequestRow({ request }: { request: HarnessRequest }) {
  const working = request.status === "working";
  return (
    <li className="flex items-center justify-between gap-3 py-2 text-[13px]">
      <span className="flex min-w-0 items-center gap-2">
        <span
          className={cn(
            "inline-flex shrink-0 rounded-full px-2 py-0.5 text-xs font-semibold",
            working ? "bg-accent-soft text-accent" : "bg-tint text-muted",
          )}
        >
          {working ? "With the harness" : "Waiting"}
        </span>
        <span className="truncate">{KIND_LABELS[request.kind] ?? request.kind}</span>
        <span className="font-mono text-xs text-faint">{request.id}</span>
      </span>
      <span className="shrink-0 text-xs text-muted">
        {seconds(request.age_seconds)}
        {request.taken > 1 && ` · offered ${request.taken}×`}
        {request.last_error && <span className="text-danger"> · answer refused</span>}
      </span>
    </li>
  );
}

/** Live state of the MCP harness for one book: what it is answering, what waits for it. */
export function HarnessPanel({ bookId, running }: { bookId: number; running: boolean }) {
  const status = useHarness(true, bookId, running ? 2000 : 6000);
  const requests = status?.requests ?? [];

  return (
    <Card aria-labelledby="harness-title" className="flex flex-col gap-3 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Heading id="harness-title" className="flex items-center gap-2">
          <Plug className="h-5 w-5 text-muted" strokeWidth={1.8} aria-hidden="true" /> MCP harness
        </Heading>
        <HarnessConnection status={status} />
      </div>
      <dl className="m-0 grid grid-cols-3 gap-3">
        {(
          [
            ["Waiting", status?.waiting ?? 0],
            ["With the harness", status?.working ?? 0],
            ["Answered", status?.answered ?? 0],
          ] as const
        ).map(([label, value]) => (
          <div key={label}>
            <dt className="text-xs text-faint">{label}</dt>
            <dd className="m-0 font-serif text-2xl">{value}</dd>
          </div>
        ))}
      </dl>
      {requests.length > 0 ? (
        <ul className="m-0 list-none divide-y divide-line border-t border-line p-0">
          {requests.map((r) => (
            <RequestRow key={r.id} request={r} />
          ))}
        </ul>
      ) : (
        <p className="m-0 text-[13px] text-muted">
          {running
            ? "Nothing waits for the harness right now: Translatio is working on its side."
            : "Every model call of this book goes to the MCP client connected to Translatio (e.g. Claude Code). Start the translation here or from the harness."}
        </p>
      )}
      {status?.stalled && (
        <div className="flex flex-col gap-2 rounded-md bg-warn-soft p-3 text-[13px] text-warn">
          <p className="m-0">
            Stalled: requests are waiting and no client is answering. Nothing is lost. In your
            Claude Code session ask:
          </p>
          <CopyLine text={`${HARNESS_COMMAND} continue the stalled book`} />
        </div>
      )}
      {!status?.connected && (status?.waiting ?? 0) > 0 && (
        <p className="m-0 rounded-md bg-warn-soft p-3 text-[13px] text-warn">
          The translation is waiting for a harness. In your MCP client (e.g. Claude Code) type:
        </p>
      )}
      {!status?.connected && (status?.waiting ?? 0) > 0 && (
        <CopyLine text={`${HARNESS_COMMAND} the queue`} />
      )}
    </Card>
  );
}

/** How many subagents the harness launches at once (read by its translatio_status). */
function Workers() {
  const [value, setValue] = useState<number | null>(null);
  useEffect(() => {
    api.getSettings().then((s) => setValue(s.harness_workers)).catch(() => {});
  }, []);
  if (value === null) return null;
  return (
    <label className="flex items-center gap-3 text-[13px] font-medium">
      Subagents answering requests at once
      <input
        type="number"
        min={1}
        max={8}
        defaultValue={value}
        onBlur={(e) => {
          const n = Number(e.target.value);
          if (n >= 1 && n <= 8 && n !== value) {
            api.updateSettings({ harness_workers: n }).then((s) => setValue(s.harness_workers));
          }
        }}
        className={`${inputClass} h-9 w-20 font-normal`}
      />
      <span className="font-normal text-faint">more than the provider's Concurrency only waits</span>
    </label>
  );
}

function CopyLine({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex items-center gap-2 rounded-md bg-tint px-3 py-2">
      <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap font-mono text-[12.5px]">{text}</code>
      <Button
        size="sm"
        variant="ghost"
        aria-label="Copy"
        onClick={() =>
          navigator.clipboard?.writeText(text).then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          })
        }
      >
        {copied ? <Check className="h-4 w-4" aria-hidden="true" /> : <Copy className="h-4 w-4" aria-hidden="true" />}
      </Button>
    </div>
  );
}

/** Providers page: how to connect a harness, and whether one is connected. */
export function HarnessSetup() {
  const status = useHarness(true, undefined, 4000);
  return (
    <Card aria-labelledby="harness-setup-title" className="flex flex-col gap-4 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Heading id="harness-setup-title" className="flex items-center gap-2">
          <Plug className="h-5 w-5 text-muted" strokeWidth={1.8} aria-hidden="true" /> MCP harness
        </Heading>
        <HarnessConnection status={status} />
      </div>
      <p className="m-0 text-sm text-muted">
        With the <span className="font-semibold text-ink">Harness (MCP)</span> provider Translatio
        calls no API: an agent connected through MCP (Claude Code, or any MCP client) is the model.
        It takes each request, answers it, and can upload books, start them and download the
        result; you follow everything here as usual.
        {status && (status.waiting > 0 || status.working > 0) && (
          <>
            {" "}
            Now: {status.waiting} waiting, {status.working} with the harness, {status.answered} answered.
          </>
        )}
      </p>
      <div className="flex flex-col gap-2 text-[13px]">
        <span className="font-medium">Claude Code, in this repository (.mcp.json is already there):</span>
        <CopyLine text="claude" />
        <span className="font-medium">Claude Code, anywhere else:</span>
        <CopyLine text="claude mcp add translatio -- uv run --project /path/to/Translatio/mcp-server translatio-mcp" />
        <span className="font-medium">
          Configure and start the book or the queue here (provider Harness (MCP)), then tell it in
          your own words what to do:
        </span>
        <CopyLine text={`${HARNESS_COMMAND} the queue`} />
        <CopyLine text={`${HARNESS_COMMAND} only the book "novel.epub"`} />
        <CopyLine text={`${HARNESS_COMMAND} continue the stalled book`} />
        <Workers />
        <span className="text-faint">
          Other harnesses: run <code className="font-mono">translatio-mcp</code> as a stdio server
          (or in Docker: docker-compose.mcp.yml). Details in mcp-server/README.md.
        </span>
      </div>
    </Card>
  );
}
