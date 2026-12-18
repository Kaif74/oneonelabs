"""Short-lived proof that this interactive session reviewed these CSV bytes."""

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from time import time

from app.campaign_import_preview import CsvFieldMapping, CsvPreflightError
from app.core.config import get_settings

CSV_REVIEW_TTL_SECONDS = 5 * 60
_PURPOSE = b"oneone:campaign-csv-review:v2\x00"
_RECEIPT = re.compile(r"csv2\.([0-9]{1,12})\.([a-f0-9]{64})")
_REVIEW_AGAIN = "Run the preview again for this exact CSV and mapping before importing"


@dataclass(frozen=True)
class CsvReviewScope:
    workspace_id: str
    campaign_id: str
    campaign_created_at: str
    operator_id: str
    session_id: str


def _tag(
    key: bytes, expires: int, scope: CsvReviewScope, raw: bytes, mapping: CsvFieldMapping
) -> str:
    # Same header equivalence as the parser. Do not put the digest, mapping,
    # campaign generation, workspace, operator, or session identifiers in the receipt.
    context = json.dumps(
        [
            expires, scope.workspace_id, scope.campaign_id, scope.campaign_created_at,
            scope.operator_id, scope.session_id,
            hashlib.sha256(raw).hexdigest(),
            mapping.phone.strip().casefold(),
            mapping.name.strip().casefold() if mapping.name is not None else None,
        ],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("ascii")
    return hmac.digest(key, _PURPOSE + context, "sha256").hex()


def issue_csv_review_receipt(
    scope: CsvReviewScope, raw: bytes, mapping: CsvFieldMapping
) -> str | None:
    secret = get_settings().secret_key
    if not secret.strip():
        # Keep read-only preview available without allowing unsigned imports.
        return None
    expires = int(time()) + CSV_REVIEW_TTL_SECONDS
    return f"csv2.{expires}.{_tag(secret.encode('utf-8'), expires, scope, raw, mapping)}"


def verify_csv_review_receipt(
    receipt: str | None, scope: CsvReviewScope, raw: bytes, mapping: CsvFieldMapping
) -> None:
    match = _RECEIPT.fullmatch(receipt or "")
    secret = get_settings().secret_key
    if match and secret.strip():
        expires = int(match[1])
        if expires > int(time()) and hmac.compare_digest(
            match[2], _tag(secret.encode("utf-8"), expires, scope, raw, mapping)
        ):
            return
    # Keep rejection messages identical regardless of which field failed.
    raise CsvPreflightError(_REVIEW_AGAIN, status_code=409)
