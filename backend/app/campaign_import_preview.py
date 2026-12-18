"""Read-only preflight and shared mapped-row parsing for campaign contact CSVs."""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session, select

from app.campaign_dispatch import campaign_consent
from app.compliance import normalize_phone
from app.models import CampaignContact, DoNotCallEntry, OutboundCampaign

MAX_CSV_BYTES = 2_000_000
MAX_CSV_ROWS = 5_000
MAX_ROW_ISSUES = 30
MAX_MAPPING_BYTES = 1_024

ConsentStatus = Literal["confirmed", "consent_missing", "consent_unverified", "consent_withdrawn"]
IssueCode = Literal[
    "malformed_row",
    "invalid_phone",
    "duplicate_in_file",
    "duplicate_existing",
    "dnc",
    "consent_blocked",
]


class CsvPreflightError(ValueError):
    """The message is safe to return to clients; never include uploaded text."""

    def __init__(self, detail: str, *, status_code: int = 422) -> None:
        super().__init__(detail)
        self.status_code = status_code


class CsvFieldMapping(BaseModel):
    """Only fields supported by the existing contact model can be mapped."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    phone: str = Field(min_length=1, max_length=120)
    name: str | None = Field(default=None, min_length=1, max_length=120)


class CsvRowIssue(BaseModel):
    # Logical CSV record number, with header as record 1 (not physical lines).
    record: int
    code: IssueCode


class CsvPreflightResult(BaseModel):
    rows: int
    invalid_rows: int
    duplicates_in_file: int
    duplicates_existing: int
    dnc: int
    consent_blocked: int
    passes_contact_checks: int
    campaign_consent: ConsentStatus
    legacy_import_matches_mapping: bool
    sample_issues: list[CsvRowIssue]
    omitted_issues: int
    review_receipt: str | None = Field(default=None, exclude_if=lambda value: value is None)


@dataclass(frozen=True)
class _ParsedRow:
    record: int
    phone: str | None
    invalid: IssueCode | None = None
    name: str = ""


def parse_campaign_csv_mapping(raw: str) -> CsvFieldMapping:
    if len(raw.encode("utf-8")) > MAX_MAPPING_BYTES:
        raise CsvPreflightError("The field mapping is too large")
    try:
        return CsvFieldMapping.model_validate_json(raw)
    except ValidationError as exc:
        raise CsvPreflightError(
            "Mapping must be a JSON object with a phone column and optional name column only"
        ) from exc


def _column_index(headers: list[str], field: str) -> int:
    matches = [index for index, header in enumerate(headers) if header == field.strip().casefold()]
    if len(matches) != 1:
        raise CsvPreflightError("Each mapped field must match exactly one CSV column")
    return matches[0]


def _legacy_import_matches(headers: list[str], *, phone_index: int, name_index: int | None) -> bool:
    # Current import uses fixed alias precedence. This flag does not imply
    # identical validation; the preflight also flags malformed rows.
    legacy = {header: index for index, header in enumerate(headers)}
    legacy_phone = next(
        (legacy[alias] for alias in ("phone", "number", "to_number") if alias in legacy), None
    )
    legacy_name = next((legacy[alias] for alias in ("name", "full_name") if alias in legacy), None)
    return (phone_index, name_index) == (legacy_phone, legacy_name)


def _parse_csv(
    raw: bytes, mapping: CsvFieldMapping, *, keep_names: bool = False
) -> tuple[list[_ParsedRow], bool]:
    if len(raw) > MAX_CSV_BYTES:
        raise CsvPreflightError("The contact file is too large", status_code=413)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvPreflightError("The contact file must be UTF-8 CSV") from exc
    if "\x00" in text:
        raise CsvPreflightError("The contact file is not valid CSV")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        raw_headers = next(reader, [])
        if not raw_headers:
            raise CsvPreflightError("The CSV file needs a header row")
        headers = [value.strip().casefold() for value in raw_headers]
        phone_index = _column_index(headers, mapping.phone)
        name_index = _column_index(headers, mapping.name) if mapping.name is not None else None
        if phone_index == name_index:
            raise CsvPreflightError("Phone and name must map to different columns")

        rows = []
        for record, row in enumerate(reader, start=2):
            if not row:
                continue
            if len(rows) >= MAX_CSV_ROWS:
                action = "Import" if keep_names else "Preview"
                raise CsvPreflightError(f"{action} at most 5000 contacts at a time")
            if len(row) != len(headers):
                rows.append(_ParsedRow(record=record, phone=None, invalid="malformed_row"))
                continue
            value = row[phone_index].strip()
            phone = normalize_phone(value)
            if (
                not re.fullmatch(r"\+?[0-9(). -]+", value)
                or re.fullmatch(r"\+?[0-9]+\.0+", value)
                or not 10 <= len(phone) <= 15
            ):
                rows.append(_ParsedRow(record=record, phone=None, invalid="invalid_phone"))
            else:
                name = row[name_index] if keep_names and name_index is not None else ""
                rows.append(_ParsedRow(record=record, phone=phone, name=name))
    except csv.Error as exc:
        raise CsvPreflightError("The contact file is not valid CSV") from exc

    if not rows:
        raise CsvPreflightError("The CSV file has no contacts")
    return rows, _legacy_import_matches(headers, phone_index=phone_index, name_index=name_index)


def mapped_campaign_csv_rows(
    raw: bytes, mapping: CsvFieldMapping
) -> tuple[list[tuple[str, str]], int]:
    """Recheck the submitted bytes and headers; never trust a prior preview result."""
    rows, _ = _parse_csv(raw, mapping, keep_names=True)
    contacts = [(row.phone, row.name) for row in rows if row.phone is not None]
    return contacts, len(rows) - len(contacts)


def campaign_csv_consent(campaign: OutboundCampaign) -> ConsentStatus:
    allowed, reason = campaign_consent(campaign, None)
    return "confirmed" if allowed else cast(ConsentStatus, reason)


def _matching_phones(session: Session, statement, uploaded: set[str]) -> set[str]:
    matches: set[str] = set()
    if not uploaded:
        return matches
    for raw_phone in session.exec(statement.execution_options(yield_per=500)):
        phone = normalize_phone(raw_phone)
        if phone in uploaded:
            matches.add(phone)
    return matches


def preview_campaign_csv(
    session: Session,
    campaign: OutboundCampaign,
    raw: bytes,
    mapping: CsvFieldMapping,
) -> CsvPreflightResult:
    """Classify distinct new contacts. This is never consent or dispatch authorization."""

    rows, same_mapping = _parse_csv(raw, mapping)
    uploaded = {row.phone for row in rows if row.phone is not None}
    existing = _matching_phones(
        session,
        select(CampaignContact.phone).where(
            CampaignContact.workspace_id == campaign.workspace_id,
            CampaignContact.campaign_id == campaign.id,
        ),
        uploaded,
    )
    dnc = _matching_phones(
        session,
        select(DoNotCallEntry.phone).where(
            DoNotCallEntry.workspace_id == campaign.workspace_id,
        ),
        uploaded,
    )
    consent = campaign_csv_consent(campaign)

    counts: Counter[IssueCode] = Counter()
    seen: set[str] = set()
    sample: list[CsvRowIssue] = []
    for row in rows:
        code = row.invalid
        if row.phone is not None:
            phone = row.phone
            if phone in seen:
                code = "duplicate_in_file"
            elif phone in existing:
                code = "duplicate_existing"
            elif phone in dnc:
                code = "dnc"
            elif consent != "confirmed":
                code = "consent_blocked"
            seen.add(phone)
        if code is not None:
            counts[code] += 1
            if len(sample) < MAX_ROW_ISSUES:
                sample.append(CsvRowIssue(record=row.record, code=code))

    issues = sum(counts.values())
    return CsvPreflightResult(
        rows=len(rows),
        invalid_rows=counts["malformed_row"] + counts["invalid_phone"],
        duplicates_in_file=counts["duplicate_in_file"],
        duplicates_existing=counts["duplicate_existing"],
        dnc=counts["dnc"],
        campaign_consent=consent,
        consent_blocked=counts["consent_blocked"],
        passes_contact_checks=len(rows) - issues,
        legacy_import_matches_mapping=same_mapping,
        sample_issues=sample,
        omitted_issues=issues - len(sample),
    )
