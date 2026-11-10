"""Versioned tool-secret envelope and idempotent pre-start plaintext migration."""

from sqlalchemy import MetaData, Table, select, update

from app.security import decrypt_secret, encrypt_secret

PREFIX = "enc:v1:"


def seal(value: str) -> str:
    if not value or value.startswith(PREFIX):
        return value
    return PREFIX + encrypt_secret(value)


def unseal(value: str) -> str:
    if not value:
        return ""
    if not value.startswith(PREFIX):
        raise RuntimeError("Tool credentials require the controlled secret migration")
    return decrypt_secret(value[len(PREFIX) :])


def sensitive_header(name: str) -> bool:
    return any(
        marker in name.lower()
        for marker in (
            "authorization",
            "cookie",
            "key",
            "token",
            "secret",
            "password",
        )
    )


def protect_tool(tool) -> None:
    tool.auth_secret = seal(tool.auth_secret)
    tool.headers = {
        name: seal(value) if sensitive_header(name) else value
        for name, value in tool.headers.items()
    }


def migrate_tool_secrets(engine) -> int:
    """Run after schema migrations, with writes stopped and the encryption key backed up."""
    table = Table("tools", MetaData(), autoload_with=engine)
    changed = 0
    with engine.begin() as connection:
        for row in connection.execute(select(table)).mappings():
            secret = seal(row["auth_secret"])
            headers = {
                name: seal(value) if sensitive_header(name) else value
                for name, value in row["headers"].items()
            }
            if secret != row["auth_secret"] or headers != row["headers"]:
                connection.execute(
                    update(table)
                    .where(table.c.id == row["id"])
                    .values(
                        auth_secret=secret,
                        headers=headers,
                    )
                )
                changed += 1
    return changed


if __name__ == "__main__":
    from app.core.db import get_engine

    print(f"Encrypted {migrate_tool_secrets(get_engine())} legacy tool records")
