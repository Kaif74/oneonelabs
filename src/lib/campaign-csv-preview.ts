export const CSV_PREVIEW_REQUEST_BYTES = 2_000_000;
export const CSV_PREVIEW_HEADER_BYTES = 65_536;
const MAX_COLUMNS = 256;
const MAX_COLUMN_NAME = 120;

export type CampaignCsvIssue =
  | "malformed_row"
  | "invalid_phone"
  | "duplicate_in_file"
  | "duplicate_existing"
  | "dnc"
  | "consent_blocked";

export type CampaignCsvConsent =
  | "confirmed"
  | "consent_missing"
  | "consent_unverified"
  | "consent_withdrawn";

export interface CampaignCsvPreview {
  rows: number;
  invalid_rows: number;
  duplicates_in_file: number;
  duplicates_existing: number;
  dnc: number;
  consent_blocked: number;
  passes_contact_checks: number;
  campaign_consent: CampaignCsvConsent;
  legacy_import_matches_mapping: boolean;
  sample_issues: { record: number; code: CampaignCsvIssue }[];
  omitted_issues: number;
  review_receipt?: string;
}

export interface CampaignCsvMapping {
  phone: string;
  name: string | null;
}

export interface CampaignCsvColumn {
  id: string;
  name: string;
  label: string;
}

export const csvIssueLabels: Record<CampaignCsvIssue, string> = {
  malformed_row: "Wrong number of columns",
  invalid_phone: "Invalid phone number",
  duplicate_in_file: "Duplicate in this CSV",
  duplicate_existing: "Already in this campaign",
  dnc: "On the workspace do-not-call list",
  consent_blocked: "Campaign consent does not pass",
};

export const csvConsentLabels: Record<CampaignCsvConsent, string> = {
  confirmed: "Confirmed",
  consent_missing: "Missing",
  consent_unverified: "Not verified",
  consent_withdrawn: "Withdrawn",
};

const key = (name: string) => name.trim().toLowerCase();

export function parseCampaignCsvColumns(source: string, truncated: boolean): CampaignCsvColumn[] {
  const fields: string[] = [];
  const text = source.replace(/^\uFEFF/, "");
  let state: "start" | "unquoted" | "quoted" | "closed" = "start";
  let value = "";
  let complete = false;
  const push = () => {
    if (fields.length >= MAX_COLUMNS) throw new Error("Use a CSV with at most 256 columns.");
    fields.push(value.trim());
    value = "";
    state = "start";
  };
  for (let i = 0; i < text.length; i++) {
    const character = text[i];
    if (state === "quoted") {
      if (character !== '"') value += character;
      else if (text[i + 1] === '"') {
        value += '"';
        i += 1;
      } else state = "closed";
      continue;
    }
    if (character === "\r" || character === "\n") {
      push();
      complete = true;
      break;
    }
    if (character === ",") {
      push();
    } else if (state === "closed") {
      throw new Error("Check the quotes and commas in the CSV header.");
    } else if (state === "start" && character === '"') {
      state = "quoted";
    } else {
      value += character;
      state = "unquoted";
    }
  }
  if (!complete) {
    if (truncated) throw new Error("Shorten the CSV header, then choose the file again.");
    if (state === "quoted") throw new Error("Check the quotes in the CSV header.");
    push();
  }
  const counts = new Map<string, number>();
  for (const field of fields) counts.set(key(field), (counts.get(key(field)) ?? 0) + 1);
  const columns = fields.flatMap((name, index) => {
    if (!name || [...name].length > MAX_COLUMN_NAME || counts.get(key(name)) !== 1) return [];
    const label = name.replace(/[\u0000-\u001F\u007F]/g, " ").trim();
    return label ? [{ id: String(index), name, label }] : [];
  });
  if (!columns.length) throw new Error("Use a header row with at least one unique column name.");
  return columns;
}

/** Parse only a bounded prefix and keep only headers for the current selection. */
export async function readCampaignCsvColumns(file: File): Promise<CampaignCsvColumn[]> {
  const truncated = file.size > CSV_PREVIEW_HEADER_BYTES;
  const bytes = await file.slice(0, CSV_PREVIEW_HEADER_BYTES).arrayBuffer();
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(bytes, { stream: truncated });
  } catch {
    throw new Error("Save the contact file as UTF-8 CSV, then choose it again.");
  }
  return parseCampaignCsvColumns(text, truncated);
}

export function suggestedCampaignCsvMapping(columns: CampaignCsvColumn[]) {
  const idFor = (names: string[]) =>
    names.map((name) => columns.find((column) => key(column.name) === name)?.id).find(
      (id) => id !== undefined
    ) ?? "";
  return { phone: idFor(["phone", "number", "to_number"]), name: idFor(["name", "full_name"]) };
}
