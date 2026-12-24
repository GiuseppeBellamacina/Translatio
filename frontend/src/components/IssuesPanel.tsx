import type { Issue } from "../lib/api";
import { Card, Heading } from "./ui";

/** Paragraphs left in the original by the last run, with the reason. */
export function IssuesPanel({ issues, unitName }: { issues: Issue[]; unitName: string }) {
  return (
    <Card aria-labelledby="issues-title" className="flex flex-col gap-3 p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <Heading id="issues-title">Not translated</Heading>
        <span className="text-[13px] text-muted">{issues.length} paragraph(s)</span>
      </div>
      <p className="m-0 text-sm text-muted">
        These stay in the original language in the downloaded file. “Retry missing parts” asks only
        for them.
      </p>
      <ul className="m-0 flex max-h-96 list-none flex-col gap-2 overflow-auto p-0">
        {issues.map((i) => (
          <li key={`${i.unit}-${i.block}`} className="flex flex-col gap-1.5 rounded-md border border-line p-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-faint">
                {unitName} {i.unit + 1}
              </span>
              <span className="text-danger">{i.reason ?? "Reason not recorded (earlier run)"}</span>
            </div>
            <p className="m-0 line-clamp-3 text-[13px] text-muted">{i.source}</p>
          </li>
        ))}
      </ul>
    </Card>
  );
}
