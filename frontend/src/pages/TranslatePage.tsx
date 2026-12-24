import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Dialog, DialogPanel, DialogTitle } from "@headlessui/react";
import { Download, Eye, Loader2, Pause, Play, RotateCcw } from "lucide-react";
import {
  api,
  type Issue,
  type BookDetail,
  type BookProgress,
  type Bookmark,
  type CompendiumItem,
  type GlossaryEntry,
  type Provider,
} from "../lib/api";
import { liveChunks } from "../lib/jobEvents";
import { settingsFrom, type RunSettings } from "../lib/runSettings";
import { buttonClass } from "../lib/styles";
import { useRunCost } from "../hooks/useRunCost";
import { RunStatsCard } from "../components/RunStatsCard";
import { formatCost } from "../lib/usage";
import { useTranslationWs } from "../hooks/useTranslationWs";
import { ActivityLog } from "../components/ActivityLog";
import { CostValue } from "../components/CostEstimate";
import { CompendiumEditor } from "../components/CompendiumEditor";
import { DoubtsPanel } from "../components/DoubtsPanel";
import { GlossaryEditor } from "../components/GlossaryEditor";
import { HarnessPanel } from "../components/HarnessPanel";
import { IssuesPanel } from "../components/IssuesPanel";
import { LiveView } from "../components/LiveView";
import { ProgressPanel } from "../components/ProgressPanel";
import { QueueProgress } from "../components/QueueProgress";
import { RunSettingsFields } from "../components/RunSettingsFields";
import { Button, Card, Heading, Page, StatusPill } from "../components/ui";

export function TranslatePage() {
  const { bookId } = useParams<{ bookId: string }>();
  const id = Number(bookId);
  const [book, setBook] = useState<BookDetail | null>(null);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [glossary, setGlossary] = useState<GlossaryEntry[]>([]);
  const [progress, setProgress] = useState<BookProgress | null>(null);
  const [settings, setSettings] = useState<RunSettings>(() => settingsFrom(null, []));
  const [compendium, setCompendium] = useState<CompendiumItem[]>([]);
  const [bookmarks, setBookmarks] = useState<Bookmark[]>([]);
  const [panel, setPanel] = useState<"glossary" | "compendium" | null>(null);
  const { providerId, model, enableReview, reviewModel, sourceLang, targetLang, style } = settings;

  const refresh = useCallback(() => {
    api.getBook(id).then(setBook);
    api.getProgress(id).then(setProgress);
    api.getGlossary(id).then(setGlossary);
    api.getCompendium(id).then(setCompendium);
    api.getBookmarks(id).then(setBookmarks);
  }, [id]);

  const {
    startTranslation,
    watchTranslation,
    stopTranslation,
    disconnect,
    isConnected,
    events,
    setEvents,
    lastMessage,
  } = useTranslationWs(refresh);

  useEffect(() => {
    let active = true;
    Promise.all([
      api.getBook(id),
      api.getProviders(),
      api.getGlossary(id),
      api.getProgress(id),
      api.getCompendium(id),
      api.getBookmarks(id),
    ]).then(
      ([b, p, g, prog, c, d]) => {
        if (!active) return;
        setBookmarks(d);
        setBook(b);
        setProviders(p);
        setGlossary(g);
        setCompendium(c);
        setProgress(prog);
        setEvents(prog.recent_events); // the recent log survives a page reload
        // The last run's settings, so a running or paused job shows (and resumes with) its own
        setSettings(settingsFrom(prog.config, p, { source: b.source_language, target: b.target_language }));
        if (prog.running || prog.queue_status === "pending") watchTranslation(id);
      },
    );
    return () => {
      active = false;
      disconnect(); // leaving the page stops following, the job goes on
    };
  }, [id, setEvents, watchTranslation, disconnect]);

  // Poll the run state while a job is running (counts, in flight, ETA)
  const running = isConnected || !!progress?.running;
  // what the last run left untranslated, read again when a run ends
  const [issues, setIssues] = useState<{ downloadable: boolean; issues: Issue[] } | null>(null);
  useEffect(() => {
    if (running) return;
    let current = true;
    api.getIssues(id).then((found) => current && setIssues(found));
    return () => {
      current = false;
    };
  }, [running, id]);
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => api.getProgress(id).then(setProgress), 4000);
    return () => clearInterval(timer);
  }, [running, id]);

  // New glossary terms and compendium entries appear in the side panel as they are found
  const latest = events[0];
  useEffect(() => {
    if (latest?.event === "glossary_update" || latest?.event === "analysis_complete") {
      api.getGlossary(id).then(setGlossary);
    }
    if (latest?.event === "compendium_update" || latest?.event === "analysis_complete") {
      api.getCompendium(id).then(setCompendium);
    }
    if (latest?.event === "doubt_flagged" || latest?.event === "doubt_resolved") {
      api.getBookmarks(id).then(setBookmarks);
    }
  }, [latest, id]);

  // When this book of a queue finishes, follow the queue to its next book
  const navigate = useNavigate();
  useEffect(() => {
    if (lastMessage?.bookId !== id || lastMessage.event.event !== "job_complete") return;
    let current = true;
    api.getProgress(id).then((prog) => {
      const items = prog.queue?.items ?? [];
      const next = items
        .slice(items.findIndex((i) => i.book_id === id) + 1)
        .find((i) => i.status === "pending" || i.status === "running");
      if (current && next) navigate(`/translate/${next.book_id}`);
    });
    return () => {
      current = false;
    };
  }, [lastMessage, id, navigate]);

  const totalCost = useRunCost(
    id,
    providerId,
    model,
    enableReview,
    reviewModel,
    book?.manga ? settings.ocrModel : "",
  );
  const chunks = useMemo(() => liveChunks(events), [events]);

  if (!book) {
    return (
      <div className="flex h-full items-center justify-center">
        <Loader2 className="h-6 w-6 animate-spin text-faint" aria-label="Loading" />
      </div>
    );
  }

  // the run's model calls are answered by the MCP harness, not an API
  const harnessRun = providers.find((p) => p.id === providerId)?.provider_type === "harness";
  const isPdf = book.filename.toLowerCase().endsWith(".pdf");
  const isManga = !!book.manga;
  const unitName = isPdf || isManga ? "pages" : "chapters";
  const unitAbbr = isPdf || isManga ? "p." : "ch.";
  const done = progress?.completed_units ?? book.translated_chapters;
  const isCompleted = book.status === "completed";
  const openDoubts = bookmarks.filter((b) => b.status === "open").length;
  const canResume = !isCompleted && done > 0;
  const missing = running ? [] : (issues?.issues ?? []);
  // spent: what the runs cost as counted (the provider's tokens), else the estimate's share
  const counted = progress?.book_stats?.totals;
  const spent =
    counted && counted.calls && counted.cost !== null && !counted.estimated
      ? { value: formatCost(counted.cost, counted.cost_complete), estimated: false }
      : typeof totalCost === "number" && book.total_chapters
        ? { value: `$${((totalCost * done) / book.total_chapters).toFixed(2)}`, estimated: true }
        : null;

  const start = (restart = false) => {
    if (providerId === null) return;
    if (restart && !window.confirm("Discard all saved progress and translate the book from scratch?")) return;
    startTranslation({
      bookId: id,
      providerId,
      model: model || undefined,
      sourceLanguage: sourceLang,
      targetLanguage: targetLang,
      styleInstructions: style || undefined,
      enableReview,
      reviewModel: enableReview ? reviewModel : undefined,
      restart,
      features: settings.features,
      ocrModel: isManga ? settings.ocrModel : "",
      readingOrder: settings.readingOrder,
    });
  };

  return (
    <Page
      wide
      eyebrow={`${isManga ? "Manga" : isPdf ? "PDF" : "EPUB"} · ${book.total_chapters} ${unitName} · ${sourceLang} to ${targetLang}`}
      title={book.filename.replace(/\.(epub|pdf|cbz|zip)$/i, "")}
      actions={
        <>
          <StatusPill status={running ? "translating" : book.status} />
          {done > 0 && (
            <Link to={`/preview/${id}?page=${done}`} className={buttonClass()}>
              <Eye className="h-4 w-4" aria-hidden="true" /> Preview
            </Link>
          )}
          {(isCompleted || (missing.length > 0 && issues?.downloadable)) && !running && (
            <a href={api.downloadBook(id)} className={buttonClass()}>
              <Download className="h-4 w-4" aria-hidden="true" />{" "}
              {isCompleted ? "Download" : "Download (incomplete)"}
            </a>
          )}
          {running ? (
            <Button
              variant="primary"
              onClick={() => (isConnected ? stopTranslation() : api.stopTranslation(id))}
            >
              <Pause className="h-4 w-4" aria-hidden="true" /> Pause
            </Button>
          ) : (
            <>
              {(canResume || isCompleted) && (
                <Button onClick={() => start(true)} disabled={providerId === null}>
                  <RotateCcw className="h-4 w-4" aria-hidden="true" /> Start over
                </Button>
              )}
              {isCompleted && openDoubts > 0 && (
                // a completed book only runs its doubt review again, then is saved
                <Button variant="primary" onClick={() => start(false)} disabled={providerId === null}>
                  <Play className="h-4 w-4" aria-hidden="true" /> Review {openDoubts}{" "}
                  {openDoubts === 1 ? "doubt" : "doubts"}
                </Button>
              )}
              {!isCompleted && (
                <Button variant="primary" onClick={() => start(false)} disabled={providerId === null}>
                  <Play className="h-4 w-4" aria-hidden="true" />
                  {missing.length > 0
                    ? "Retry missing parts"
                    : canResume
                      ? `Resume (${done}/${book.total_chapters})`
                      : "Start translation"}
                </Button>
              )}
            </>
          )}
        </>
      }
    >
      <div className="flex flex-wrap items-start gap-5">
        <Card aria-labelledby="config-title" className="flex w-full flex-col gap-5 p-5 lg:max-w-sm">
          <Heading id="config-title">Configuration</Heading>

          <RunSettingsFields
            providers={providers}
            value={settings}
            onChange={(patch) => setSettings((s) => ({ ...s, ...patch }))}
            disabled={running}
            manga={isManga}
          />

          <div className="grid grid-cols-2 gap-3">
            {(
              [
                ["glossary", "Glossary", `${glossary.length} ${glossary.length === 1 ? "term" : "terms"}`],
                ["compendium", "Compendium", `${compendium.length} ${compendium.length === 1 ? "entry" : "entries"}`],
              ] as const
            ).map(([key, title, count]) => (
              <div key={key} className="flex flex-col gap-2 rounded-md bg-tint p-3.5">
                <div>
                  <div className="font-semibold">{title}</div>
                  <div className="text-[13px] text-muted">{count}</div>
                </div>
                <Button size="sm" onClick={() => setPanel(key)} className="self-start">
                  Edit
                </Button>
              </div>
            ))}
          </div>

          {harnessRun ? (
            <div className="flex items-center justify-between gap-3 border-t border-line pt-3.5">
              <span className="text-muted">Cost</span>
              <span className="text-right text-[13px] text-muted">billed by your harness, not here</span>
            </div>
          ) : providerId !== null && model && (
            <div className="flex items-center justify-between border-t border-line pt-3.5">
              <span className="text-muted">Estimated total</span>
              <span className="font-serif text-xl">
                <CostValue cost={totalCost} />
              </span>
            </div>
          )}
        </Card>

        <div className="flex min-w-0 flex-[999_1_560px] flex-col gap-5">
          <ProgressPanel progress={progress} unitName={unitName} unitAbbr={unitAbbr} spent={spent} />
          {harnessRun && <HarnessPanel bookId={id} running={running} />}
          {progress?.queue && <QueueProgress items={progress.queue.items} bookId={id} />}
          <LiveView chunks={chunks} unitName={isPdf || isManga ? "Page" : "Chapter"} targetLanguage={targetLang} />
          {missing.length > 0 && (
            <IssuesPanel issues={missing} unitName={isPdf || isManga ? "Page" : "Chapter"} />
          )}
          {bookmarks.length > 0 && (
            <DoubtsPanel bookmarks={bookmarks} unitName={isPdf || isManga ? "Page" : "Chapter"} />
          )}
          <ActivityLog events={events} unitAbbr={unitAbbr} />
          <RunStatsCard stats={progress?.stats ?? null} bookStats={progress?.book_stats ?? null} running={running} />
        </div>
      </div>

      <Dialog open={panel !== null} onClose={() => setPanel(null)} className="relative z-50">
        <div className="fixed inset-0 bg-ink/35" aria-hidden="true" />
        <div className="fixed inset-0 flex items-start justify-center overflow-auto p-4 pt-16">
          <DialogPanel className="w-full max-w-3xl rounded-lg bg-surface p-6 shadow-[0_24px_60px_rgba(27,36,51,0.18)]">
            <div className="mb-4 flex items-baseline justify-between gap-3">
              <DialogTitle className="m-0 font-serif text-[26px] font-medium capitalize">{panel}</DialogTitle>
              <Button size="sm" variant="ghost" onClick={() => setPanel(null)}>
                Close
              </Button>
            </div>
            {panel === "glossary" ? (
              <>
                <p className="mb-4 mt-0 text-sm text-muted">
                  Terms the translation must follow. New recurring names are added automatically
                  while translating; your edits are never overwritten.
                </p>
                <GlossaryEditor
                  bookId={id}
                  initial={glossary}
                  running={running}
                  onSaved={() => api.getGlossary(id).then(setGlossary)}
                />
              </>
            ) : (
              <>
                <p className="mb-4 mt-0 text-sm text-muted">
                  Who and what the book talks about: the gender of each character drives the
                  agreements in the translation, notes keep names and voices consistent. Filled in
                  while translating; entries you edit are never changed.
                </p>
                <CompendiumEditor
                  bookId={id}
                  initial={compendium}
                  running={running}
                  onSaved={() => api.getCompendium(id).then(setCompendium)}
                />
              </>
            )}
          </DialogPanel>
        </div>
      </Dialog>
    </Page>
  );
}
