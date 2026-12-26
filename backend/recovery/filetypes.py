"""Identify an uploaded file from its content (never its name) and check that it is intact."""

from io import BytesIO
import csv
import zipfile

from backend.recovery import RecoveryError

OLE = bytes.fromhex("d0cf11e0a1b11ae1")
EXTENSIONS = {
    "pdf": ".pdf",
    "xlsx": ".xlsx",
    "xls": ".xls",
    "zip": ".zip",
    "csv": ".csv",
}


def detect(content):
    """'pdf' | 'xlsx' | 'xls' | 'zip' | 'csv' | 'html' | None, from the bytes."""
    head = content[:2048].lstrip()
    if content.startswith(b"%PDF-"):
        return "pdf"
    if content.startswith(OLE):
        return "xls"
    if content.startswith(b"PK\x03\x04") or content.startswith(b"PK\x05\x06"):
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile:
            return "zip"  # damaged; verify() reports it
        return (
            "xlsx"
            if "[Content_Types].xml" in names
            and any(n.startswith("xl/") for n in names)
            else "zip"
        )
    lowered = head[:512].lower()
    if (
        lowered.startswith((b"<!doctype html", b"<html"))
        or b"<html" in lowered
        or b"<head" in lowered
    ):
        return "html"
    try:
        text = content[:65536].decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if "\x00" not in text and any(
        sep in text.splitlines()[0] if text.splitlines() else ""
        for sep in (",", ";", "\t")
    ):
        return "csv"
    return None


def verify(content, allowed, *, max_zip_members=2000, max_zip_bytes=1 << 30):
    """Return the detected type after checking structure; raise RecoveryError (stage validation)."""
    if not content:
        raise RecoveryError("validation", "invalid_file", "The file is empty.")
    kind = detect(content)
    if kind == "html":
        raise RecoveryError(
            "validation",
            "html_instead_of_file",
            "This is a web page (HTML), not the report. The site probably returned a login, CAPTCHA or error page; "
            "download the report file itself.",
        )
    if kind is None:
        raise RecoveryError(
            "validation",
            "unsupported_type",
            "The file type could not be identified from its content.",
        )
    if kind not in allowed:
        raise RecoveryError(
            "validation",
            "unsupported_type",
            f"The file is {kind.upper()}; this report accepts {', '.join(a.upper() for a in allowed)}.",
        )
    if kind == "pdf":
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        try:
            reader = PdfReader(BytesIO(content))
            if reader.is_encrypted:
                raise RecoveryError(
                    "validation", "invalid_file", "The PDF is encrypted."
                )
            pages = len(reader.pages)
        except RecoveryError:
            raise
        except (PdfReadError, ValueError, KeyError, TypeError, OSError) as error:
            raise RecoveryError(
                "validation",
                "invalid_file",
                f"The PDF is damaged or incomplete: {error}",
            ) from error
        if pages == 0:
            raise RecoveryError("validation", "invalid_file", "The PDF has no pages.")
        if b"%%EOF" not in content[-2048:]:
            raise RecoveryError(
                "validation",
                "invalid_file",
                "The PDF is truncated (no end-of-file marker); download it again.",
            )
    elif kind in ("zip", "xlsx"):
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                members = archive.infolist()
                if len(members) > max_zip_members:
                    raise RecoveryError(
                        "validation",
                        "invalid_file",
                        f"The archive has {len(members)} files (limit {max_zip_members}).",
                    )
                total = sum(m.file_size for m in members)
                if total > max_zip_bytes:
                    raise RecoveryError(
                        "validation",
                        "invalid_file",
                        "The archive expands beyond the configured size limit.",
                    )
                if any(
                    m.filename.startswith("/") or ".." in m.filename.split("/")
                    for m in members
                ):
                    raise RecoveryError(
                        "validation",
                        "invalid_file",
                        "The archive contains unsafe paths.",
                    )
                bad = archive.testzip()
                if bad:
                    raise RecoveryError(
                        "validation",
                        "invalid_file",
                        f"The archive is corrupt ({bad} fails its checksum).",
                    )
        except zipfile.BadZipFile as error:
            raise RecoveryError(
                "validation",
                "invalid_file",
                f"The {kind.upper()} file is damaged: {error}",
            ) from error
        if kind == "xlsx":
            try:
                from openpyxl import load_workbook

                load_workbook(BytesIO(content), read_only=True).close()
            except Exception as error:
                raise RecoveryError(
                    "validation",
                    "invalid_file",
                    f"The workbook cannot be opened: {error}",
                ) from error
    elif kind == "xls":
        try:
            import xlrd

            xlrd.open_workbook(
                file_contents=content, on_demand=True
            ).release_resources()
        except Exception as error:
            raise RecoveryError(
                "validation", "invalid_file", f"The workbook cannot be opened: {error}"
            ) from error
    elif kind == "csv":
        try:
            text = content.decode("utf-8-sig")
            rows = list(csv.reader(text.splitlines()[:50]))
        except (UnicodeDecodeError, csv.Error) as error:
            raise RecoveryError(
                "validation", "invalid_file", f"The CSV cannot be read: {error}"
            ) from error
        if len(rows) < 2:
            raise RecoveryError(
                "validation", "invalid_file", "The CSV has no data rows."
            )
    return kind
