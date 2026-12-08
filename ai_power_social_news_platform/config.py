"""Small, explicit configuration boundary; never logs credentials."""

import os
from dataclasses import dataclass, field
from pathlib import Path


# One shared local file may hold keys for several modules; each reads only its own.
ALLOWED_KEYS = frozenset({"OPENAI_API_KEY", "OPENAI_MODEL", "X_BEARER_TOKEN"})


def read_env_file(env_file: str | Path | None) -> dict[str, str]:
    """Deliberately a small KEY=VALUE reader, not a shell or a full dotenv parser."""
    values: dict[str, str] = {}
    if env_file is None:
        return values
    for number, line in enumerate(Path(env_file).read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or key not in ALLOWED_KEYS or key in values:
            raise ValueError(f"Invalid or duplicate configuration key on line {number}.")
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f"Unclosed configuration quote on line {number}.")
            value = value[1:-1]
        values[key] = value
    return values


@dataclass(frozen=True)
class Settings:
    api_key: str = field(repr=False)
    model: str

    def __post_init__(self) -> None:
        if not self.api_key.strip():
            raise ValueError("OPENAI_API_KEY is required. Set it locally; never send it in chat.")
        if not self.model.strip():
            raise ValueError("OPENAI_MODEL is required.")

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> "Settings":
        values = read_env_file(env_file)
        return cls(
            api_key=os.environ.get("OPENAI_API_KEY", values.get("OPENAI_API_KEY", "")),
            model=os.environ.get("OPENAI_MODEL", values.get("OPENAI_MODEL", "")),
        )


@dataclass(frozen=True)
class XSettings:
    """X API app-only bearer token for read endpoints (Trends, recent search)."""

    bearer_token: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.bearer_token.strip():
            raise ValueError("X_BEARER_TOKEN is required. Set it locally; never send it in chat.")

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> "XSettings":
        values = read_env_file(env_file)
        return cls(bearer_token=os.environ.get("X_BEARER_TOKEN", values.get("X_BEARER_TOKEN", "")))
