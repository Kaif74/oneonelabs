from app.core.config import Settings
from app.diagnostics.redaction import SecretRedactor

TOKEN = "sentinel-otel-token-9f3a2b7c"


def test_otel_auth_token_is_redacted_by_field_identity():
    settings = Settings(_env_file=None, otel_auth_token=TOKEN)
    redactor = SecretRedactor.from_settings(settings)
    output = redactor.redact(f"provider handshake failed using {TOKEN} at collector")
    assert TOKEN not in output
    assert "[REDACTED]" in output
