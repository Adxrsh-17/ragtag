"""Upload validation. Raises ApiError (4xx) so bad input never becomes a 500."""
from dataclasses import dataclass

from fastapi import UploadFile

from backend.api.config import max_bill_bytes

BILL_EXTENSIONS = {".pdf", ".txt", ".png", ".jpg", ".jpeg"}
POLICY_EXTENSIONS = {".md", ".txt", ".pdf"}
_MAGIC = {
    ".pdf": (b"%PDF-",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
}


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class UploadedFile:
    filename: str
    content: bytes


def _extension(filename: str) -> str:
    dot = filename.rfind(".")
    return filename[dot:].lower() if dot != -1 else ""


async def read_upload(
    upload: UploadFile | None, allowed: set[str], limit: int | None = None
) -> UploadedFile:
    """Read an upload fully, enforcing presence, type, size, non-emptiness and magic bytes."""
    if upload is None or not upload.filename:
        raise ApiError(422, "file_missing", "A file upload is required.")
    limit = limit if limit is not None else max_bill_bytes()
    ext = _extension(upload.filename)
    if ext not in allowed:
        raise ApiError(
            415, "unsupported_file_type",
            f"Unsupported file type '{ext or 'none'}'. Allowed: {', '.join(sorted(allowed))}.",
        )
    content = await upload.read(limit + 1)
    if len(content) > limit:
        raise ApiError(413, "file_too_large", f"File exceeds the {limit}-byte limit.")
    if not content.strip():
        raise ApiError(422, "file_empty", "Uploaded file is empty.")
    magic = _MAGIC.get(ext)
    if magic and not content.startswith(magic):
        raise ApiError(422, "file_corrupt", f"File content does not look like a valid {ext} file.")
    if ext in {".txt", ".md"}:
        try:
            content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError(422, "file_corrupt", "Text file is not valid UTF-8.") from exc
    return UploadedFile(filename=upload.filename, content=content)
