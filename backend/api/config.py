"""Environment-driven settings (read at call time so tests can override)."""
import os
import subprocess

DEFAULT_MAX_BILL_BYTES = 5 * 1024 * 1024
DEFAULT_MODEL_NAME = "gemini-3.5-flash-lite"


def max_bill_bytes() -> int:
    raw = os.getenv("MAX_BILL_BYTES")
    try:
        value = int(raw) if raw else DEFAULT_MAX_BILL_BYTES
    except ValueError:
        return DEFAULT_MAX_BILL_BYTES
    return value if value > 0 else DEFAULT_MAX_BILL_BYTES


def model_name() -> str:
    return (
        os.getenv("MODEL_NAME")
        or os.getenv("GEMINI_MODEL")
        or os.getenv("GROQ_MODEL")
        or DEFAULT_MODEL_NAME
    )


def admin_api_key() -> str:
    return os.getenv("ADMIN_API_KEY", "")


def database_url() -> str | None:
    return os.getenv("DATABASE_URL") or None


def git_sha() -> str:
    env_sha = os.getenv("GIT_SHA")
    if env_sha and env_sha != "unknown":
        return env_sha
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=3, check=True
        )
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"
