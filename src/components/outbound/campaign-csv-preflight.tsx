"use client";

import * as React from "react";
import { FileCheck2, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  CSV_PREVIEW_REQUEST_BYTES,
  csvConsentLabels,
  csvIssueLabels,
  readCampaignCsvColumns,
  suggestedCampaignCsvMapping,
  type CampaignCsvColumn,
  type CampaignCsvPreview,
} from "@/lib/campaign-csv-preview";
import { ApiError, previewCampaignContactsCsv } from "@/lib/oneone-api";

const uploadLimit =
  "The preview request must stay under 2 MB, including upload overhead. Choose a smaller file.";
const safeCsvErrors = new Set([
  "The contact file must be UTF-8 CSV",
  "The contact file is not valid CSV",
  "The CSV file needs a header row",
  "Each mapped field must match exactly one CSV column",
  "Phone and name must map to different columns",
  "The CSV file has no contacts",
  "Preview at most 5000 contacts at a time",
]);

function previewError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "Sign in again, then retry the preview.";
    if (error.status === 403) return "An interactive workspace operator can preview this CSV.";
    if (error.status === 404) return "This campaign is no longer available in this workspace.";
    if (error.status === 413) return uploadLimit;
    if (error.status === 422 && safeCsvErrors.has(error.message)) return error.message;
    if (error.status === 422) return "Check the CSV headers and the selected columns, then retry.";
  }
  return "Could not finish the preview. Check the connection and try again.";
}

export function CampaignCsvPreflight({
  campaignId,
  onClose,
}: {
  campaignId: string;
  onClose: () => void;
}) {
  const uid = React.useId();
  const input = React.useRef<HTMLInputElement>(null);
  const resultTitle = React.useRef<HTMLHeadingElement>(null);
  const fileVersion = React.useRef(0);
  const request = React.useRef<AbortController | null>(null);
  const [file, setFile] = React.useState<File | null>(null);
  const [columns, setColumns] = React.useState<CampaignCsvColumn[]>([]);
  const [phoneId, setPhoneId] = React.useState("");
  const [nameId, setNameId] = React.useState("");
  const [reading, setReading] = React.useState(false);
  const [running, setRunning] = React.useState(false);
  const [error, setError] = React.useState("");
  const [result, setResult] = React.useState<CampaignCsvPreview | null>(null);

  React.useEffect(() => {
    input.current?.focus();
    return () => {
      fileVersion.current++;
      request.current?.abort();
    };
  }, []);

  React.useEffect(() => {
    if (result) resultTitle.current?.focus();
  }, [result]);

  async function chooseFile(selection: File | null) {
    const current = ++fileVersion.current;
    setError("");
    setResult(null);
    setFile(null);
    setColumns([]);
    setPhoneId("");
    setNameId("");
    setReading(false);
    if (!selection) return;
    if (selection.size >= CSV_PREVIEW_REQUEST_BYTES) {
      setError(uploadLimit);
      if (input.current) input.current.value = "";
      return;
    }
    setReading(true);
    try {
      const values = await readCampaignCsvColumns(selection);
      if (current !== fileVersion.current) return;
      const suggested = suggestedCampaignCsvMapping(values);
      setFile(selection);
      setColumns(values);
      setPhoneId(suggested.phone);
      setNameId(suggested.name);
    } catch (cause) {
      if (current !== fileVersion.current) return;
      const message = cause instanceof Error ? cause.message : "";
      setError(message.startsWith("Use a ") || message.startsWith("Check the ") ||
        message.startsWith("Shorten the ") || message.startsWith("Save the ")
        ? message
        : "Could not read the file header. Choose a UTF-8 CSV and try again.");
      if (input.current) input.current.value = "";
    } finally {
      if (current === fileVersion.current) setReading(false);
    }
  }

  async function runPreview(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const phone = columns.find((column) => column.id === phoneId);
    const name = columns.find((column) => column.id === nameId);
    if (!file || !phone || phoneId === nameId || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setRunning(true);
    setError("");
    setResult(null);
    try {
      const preview = await previewCampaignContactsCsv(
        campaignId,
        file,
        { phone: phone.name, name: name?.name ?? null },
        controller.signal
      );
      if (!controller.signal.aborted) setResult(preview);
    } catch (cause) {
      if (!controller.signal.aborted) setError(previewError(cause));
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setRunning(false);
    }
  }

  const selectClass =
    "h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50";

  const rows = result ? [
    ["Pass these contact checks", result.passes_contact_checks],
    ["Invalid rows", result.invalid_rows],
    ["Duplicates in this CSV", result.duplicates_in_file],
    ["Already in this campaign", result.duplicates_existing],
    ["On the do-not-call list", result.dnc],
    ["Blocked by campaign consent", result.consent_blocked],
  ] as const : [];

  return (
    <section aria-labelledby={`${uid}-title`} className="space-y-4 rounded-lg border border-border bg-surface-subtle p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 id={`${uid}-title`} className="text-sm font-semibold">CSV preflight</h3>
          <p id={`${uid}-purpose`} className="mt-1 text-xs leading-relaxed text-muted-foreground">
            Check contacts without importing, changing consent, queuing or placing calls.
            Passing is not permission to dial.
          </p>
        </div>
        <Button type="button" size="sm" variant="ghost" onClick={onClose}>Close preview</Button>
      </div>
      <form onSubmit={runPreview} aria-describedby={`${uid}-purpose`} className="space-y-3">
        <div>
          <label htmlFor={`${uid}-file`} className="mb-1 block text-xs font-medium">Contact CSV</label>
          <Input
            id={`${uid}-file`}
            ref={input}
            type="file"
            accept=".csv,text/csv"
            disabled={running}
            aria-describedby={`${uid}-limits`}
            className="h-auto min-h-9 py-1.5 text-xs file:mr-2 file:rounded file:border-0 file:bg-surface-strong file:px-2 file:py-0.5"
            onChange={(event) => void chooseFile(event.target.files?.[0] ?? null)}
          />
          <p id={`${uid}-limits`} className="mt-1 text-xs text-muted-foreground">
            UTF-8 with a header row. Up to 5,000 contacts and 2 MB including upload overhead.
          </p>
        </div>
        {columns.length > 0 ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor={`${uid}-phone`} className="mb-1 block text-xs font-medium">Phone column</label>
              <select id={`${uid}-phone`} className={selectClass} value={phoneId} disabled={running}
                onChange={(event) => {
                  const next = event.target.value;
                  setPhoneId(next);
                  if (nameId === next) setNameId("");
                  setResult(null);
                  setError("");
                }}>
                <option value="">Choose a column</option>
                {columns.map((column) => <option key={column.id} value={column.id}>{column.label}</option>)}
              </select>
            </div>
            <div>
              <label htmlFor={`${uid}-name`} className="mb-1 block text-xs font-medium">Name column (optional)</label>
              <select id={`${uid}-name`} className={selectClass} value={nameId} disabled={running}
                onChange={(event) => {
                  setNameId(event.target.value);
                  setResult(null);
                  setError("");
                }}>
                <option value="">Do not map a name</option>
                {columns.filter((column) => column.id !== phoneId).map((column) =>
                  <option key={column.id} value={column.id}>{column.label}</option>
                )}
              </select>
            </div>
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-2">
          <Button type="submit" variant="secondary" size="sm" disabled={!file || !phoneId || reading || running}>
            {running ? <Loader2 aria-hidden="true" className="size-3.5 animate-spin" /> : <FileCheck2 aria-hidden="true" className="size-3.5" />}
            Run preview
          </Button>
          <p role="status" className="text-xs text-muted-foreground">
            {reading ? "Reading column names…" : running ? "Checking the CSV…" : ""}
          </p>
        </div>
        {error ? <p role="alert" className="rounded-md border border-danger/30 bg-surface p-2.5 text-xs text-danger">{error}</p> : null}
      </form>

      {result ? (
        <div className="space-y-3 rounded-lg border border-border bg-surface p-3">
          <h4 ref={resultTitle} tabIndex={-1} className="text-sm font-medium outline-none">
            Preview results · {result.rows.toLocaleString()} {result.rows === 1 ? "record" : "records"}
          </h4>
          <dl className="grid gap-2 sm:grid-cols-2">
            {rows.map(([label, count]) => (
              <div key={label} className="flex items-start justify-between gap-2 rounded-md bg-surface-subtle px-2 py-1.5">
                <dt className="text-xs text-muted-foreground">{label}</dt>
                <dd className="text-xs font-medium tabular-nums">{count.toLocaleString()}</dd>
              </div>
            ))}
          </dl>
          <p className="text-xs leading-relaxed text-muted-foreground">
            Current campaign consent: <strong className="text-foreground">{csvConsentLabels[result.campaign_consent] ?? "Unknown"}</strong>.
            Each record appears in at most one issue category.
          </p>
          <p className="rounded-md border border-border bg-surface-subtle p-2.5 text-xs leading-relaxed">
            {result.legacy_import_matches_mapping
              ? "Your selections match the legacy importer’s header rules. The preview still checks rows differently; import is a separate action."
              : "Your selections do not match the legacy importer. It ignores this mapping and uses phone, number, or to_number, plus name or full_name. Rename the headers before importing if you want it to select the same columns."}
          </p>
          {result.sample_issues.length ? (
            <div>
              <h5 className="text-xs font-medium">Issue examples</h5>
              <p className="my-1 text-xs text-muted-foreground">
                Record 1 is the header. A quoted multiline record still counts as one.
              </p>
              <ul className="max-h-36 space-y-1 overflow-y-auto text-xs">
                {result.sample_issues.map(({ record, code }) => (
                  <li key={record}>Record {record}: {csvIssueLabels[code] ?? "CSV issue"}</li>
                ))}
              </ul>
              {result.omitted_issues > 0 ? (
                <p className="mt-1 text-xs text-muted-foreground">
                  {result.omitted_issues.toLocaleString()} additional {result.omitted_issues === 1 ? "issue" : "issues"} not shown.
                </p>
              ) : null}
            </div>
          ) : null}
          <p className="text-xs text-muted-foreground">This check did not import contacts or queue calls.</p>
        </div>
      ) : null}
    </section>
  );
}
