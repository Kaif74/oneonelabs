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
  type CampaignCsvMapping,
  type CampaignCsvPreview,
} from "@/lib/campaign-csv-preview";
import {
  ApiError, importMappedCampaignContactsCsv, previewCampaignContactsCsv, type MappedCampaignCsvReceipt,
} from "@/lib/oneone-api";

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

type ReviewedCsv = { file: File; mapping: CampaignCsvMapping; result: CampaignCsvPreview };

function mappedImportError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) return "Sign in as a workspace operator to import contacts.";
    if (error.status === 404) return "This campaign is no longer available in this workspace.";
    if (error.status === 413) return "Choose a smaller CSV, then preview it again before importing.";
    if (error.status === 409) return "The review expired or no longer matches. Run the preview again before importing.";
    if (error.status === 422) return "Check the selected columns and preview the CSV again.";
  }
  return "Could not confirm the import. Refresh the contacts and preview again before retrying.";
}

export function CampaignCsvPreflight({
  campaignId,
  onClose,
  onImported,
  onWritePending,
}: {
  campaignId: string;
  onClose: () => void;
  onImported: () => Promise<void>;
  onWritePending: (pending: boolean) => void;
}) {
  const uid = React.useId();
  const input = React.useRef<HTMLInputElement>(null);
  const resultTitle = React.useRef<HTMLHeadingElement>(null);
  const fileVersion = React.useRef(0);
  const request = React.useRef<AbortController | null>(null);
  const writeInFlight = React.useRef(false);
  const confirmPanel = React.useRef<HTMLDivElement>(null);
  const [file, setFile] = React.useState<File | null>(null);
  const [columns, setColumns] = React.useState<CampaignCsvColumn[]>([]);
  const [phoneId, setPhoneId] = React.useState("");
  const [nameId, setNameId] = React.useState("");
  const [reading, setReading] = React.useState(false);
  const [running, setRunning] = React.useState(false);
  const [error, setError] = React.useState("");
  const [reviewed, setReviewed] = React.useState<ReviewedCsv | null>(null);
  const [confirming, setConfirming] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [receipt, setReceipt] = React.useState<MappedCampaignCsvReceipt | null>(null);
  const [refreshWarning, setRefreshWarning] = React.useState("");
  const result = reviewed?.result ?? null;
  const busy = running || saving;

  function resetReview() {
    setReviewed(null);
    setConfirming(false);
    setReceipt(null);
    setRefreshWarning("");
  }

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

  React.useEffect(() => {
    if (confirming) confirmPanel.current?.focus();
  }, [confirming]);

  async function chooseFile(selection: File | null) {
    const current = ++fileVersion.current;
    setError("");
    resetReview();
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
    if (!file || !phone || phoneId === nameId || request.current || writeInFlight.current) return;
    const controller = new AbortController();
    request.current = controller;
    setRunning(true);
    setError("");
    resetReview();
    const mapping = { phone: phone.name, name: name?.name ?? null };
    try {
      const preview = await previewCampaignContactsCsv(
        campaignId, file, mapping, controller.signal, { requestReceipt: true },
      );
      if (!controller.signal.aborted) setReviewed({ file, mapping, result: preview });
    } catch (cause) {
      if (!controller.signal.aborted) setError(previewError(cause));
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setRunning(false);
    }
  }

  async function confirmMappedImport() {
    const proof = reviewed?.result.review_receipt;
    if (!confirming || !reviewed || !proof || request.current || writeInFlight.current) return;
    writeInFlight.current = true;
    setSaving(true);
    onWritePending(true);
    setError("");
    try {
      setReceipt(await importMappedCampaignContactsCsv(campaignId, reviewed.file, reviewed.mapping, proof));
    } catch (cause) {
      setError(mappedImportError(cause));
      return;
    } finally {
      setReviewed(null);
      setConfirming(false);
      setSaving(false);
      onWritePending(false);
      writeInFlight.current = false;
    }
    try {
      await onImported();
    } catch {
      setRefreshWarning("Contacts were saved. Refresh this campaign to see the updated totals.");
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
        <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={onClose}>Close preview</Button>
      </div>
      <form onSubmit={runPreview} aria-describedby={`${uid}-purpose`} className="space-y-3">
        <div>
          <label htmlFor={`${uid}-file`} className="mb-1 block text-xs font-medium">Contact CSV</label>
          <Input
            id={`${uid}-file`}
            ref={input}
            type="file"
            accept=".csv,text/csv"
            disabled={busy}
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
              <select id={`${uid}-phone`} className={selectClass} value={phoneId} disabled={busy}
                onChange={(event) => {
                  const next = event.target.value;
                  setPhoneId(next);
                  if (nameId === next) setNameId("");
                  resetReview();
                  setError("");
                }}>
                <option value="">Choose a column</option>
                {columns.map((column) => <option key={column.id} value={column.id}>{column.label}</option>)}
              </select>
            </div>
            <div>
              <label htmlFor={`${uid}-name`} className="mb-1 block text-xs font-medium">Name column (optional)</label>
              <select id={`${uid}-name`} className={selectClass} value={nameId} disabled={busy}
                onChange={(event) => {
                  setNameId(event.target.value);
                  resetReview();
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
          <Button type="submit" variant="secondary" size="sm" disabled={!file || !phoneId || reading || busy}>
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
          {!result.legacy_import_matches_mapping && <p className="rounded-md border border-border bg-surface-subtle p-2.5 text-xs leading-relaxed">
            These selections differ from the standard Import CSV button. Use the mapped import below to keep your selected columns.
          </p>}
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
          {confirming ? (
            <div ref={confirmPanel} tabIndex={-1} role="group" aria-label="Confirm mapped CSV import"
              className="space-y-2 rounded-md border border-border p-2.5">
              <p className="text-xs leading-relaxed">
                Save contacts using these columns? The server checks the file, existing contacts, and do-not-call list again.
                Invalid or duplicate rows won’t be added. Do-not-call contacts remain blocked. This won’t grant consent, schedule, or place calls.
              </p>
              <div className="flex flex-wrap gap-2">
                <Button type="button" variant="outline" size="sm" disabled={saving}
                  onClick={() => setConfirming(false)}>Cancel import</Button>
                <Button type="button" size="sm" disabled={saving}
                  onClick={() => void confirmMappedImport()}>{saving ? "Importing…" : "Confirm mapped import"}</Button>
              </div>
            </div>
          ) : result.review_receipt ? <Button
            type="button" variant="outline" size="sm" onClick={() => setConfirming(true)}
          >
            Review mapped import
          </Button> : <p className="text-xs text-muted-foreground">
            This preview is read-only. Mapped import is unavailable right now.
          </p>}
        </div>
      ) : null}
      {receipt && <div role="status" className="space-y-1 rounded-md border border-border bg-surface p-3 text-xs">
        <p className="font-medium">Mapped import finished: {receipt.imported.toLocaleString()} added.</p>
        <p>{receipt.skipped.toLocaleString()} duplicates skipped · {receipt.invalid.toLocaleString()} invalid skipped · {receipt.dnc.toLocaleString()} added as do not call.</p>
        <p>Campaign consent at import: {csvConsentLabels[receipt.campaignConsent] ?? "Unknown"}. No consent was granted and no calls were queued.</p>
      </div>}
      {refreshWarning && <p role="status" className="text-xs text-muted-foreground">{refreshWarning}</p>}
    </section>
  );
}
