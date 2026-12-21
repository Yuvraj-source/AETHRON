"""Safe filesystem search, document reading, and preview-first organization."""

from __future__ import annotations

import importlib.util
import re
import shutil
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_TEXT_EXTENSIONS = {
    ".txt", ".md", ".csv", ".json", ".log", ".py", ".yaml", ".yml",
    ".ini", ".cfg", ".xml", ".html", ".htm", ".rst",
}


def search_files(
    root_dir: str | Path,
    pattern: str = "*",
    extension: Optional[str] = None,
    max_results: int = 100,
    include_dirs: bool = False,
) -> Dict[str, Any]:
    """Search files (and optionally directories) safely within ``root_dir``."""
    root = Path(root_dir)
    if not root.exists() or not root.is_dir():
        return {
            "status": "failed",
            "verified": False,
            "root": str(root),
            "matches": [],
            "error": f"Directory not found: {root}",
        }

    norm_ext = None
    if extension:
        norm_ext = extension.strip().lower()
        if not norm_ext.startswith("."):
            norm_ext = "." + norm_ext

    cap = max(1, min(int(max_results), 500))
    matches: List[Dict[str, Any]] = []
    truncated = False

    try:
        for entry in sorted(root.rglob(pattern or "*")):
            if entry.is_dir() and not include_dirs:
                continue
            if norm_ext and entry.is_file() and entry.suffix.lower() != norm_ext:
                continue
            if len(matches) >= cap:
                truncated = True
                break
            matches.append({
                "name": entry.name,
                "path": str(entry),
                "is_dir": entry.is_dir(),
                "size_bytes": entry.stat().st_size if entry.is_file() else 0,
            })
        return {
            "status": "ok",
            "verified": True,
            "root": str(root),
            "count": len(matches),
            "truncated": truncated,
            "matches": matches,
        }
    except Exception as exc:
        return {
            "status": "failed",
            "verified": False,
            "root": str(root),
            "matches": matches,
            "error": str(exc),
        }


def _extract_pdf_text_stdlib(data: bytes) -> str:
    """Lightweight pure-Python PDF text extractor for simple text-based PDFs.

    Handles both uncompressed and ``/FlateDecode`` content streams containing
    ``Tj`` / ``TJ`` literal string operators. Does NOT perform OCR on scanned
    image-only PDFs.
    """
    chunks: List[str] = []

    def _collect_strings(buf: bytes) -> None:
        for m in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", buf):
            raw = m.group(1)
            text = raw.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
            decoded = text.decode("latin-1", errors="ignore").strip()
            if decoded:
                chunks.append(decoded)
        for arr in re.finditer(rb"\[(.*?)\]\s*TJ", buf, re.DOTALL):
            parts = []
            for sm in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr.group(1)):
                raw = sm.group(1)
                text = raw.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
                parts.append(text.decode("latin-1", errors="ignore"))
            joined = "".join(parts).strip()
            if joined:
                chunks.append(joined)

    # First check decompressed FlateDecode streams.
    for sm in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.DOTALL):
        stream_bytes = sm.group(1)
        try:
            decompressed = zlib.decompress(stream_bytes)
            _collect_strings(decompressed)
        except Exception:
            _collect_strings(stream_bytes)

    return "\n".join(chunks).strip()


def read_document(file_path: str | Path, max_chars: int = 20000) -> Dict[str, Any]:
    """Read supported text or PDF documents honestly with method metadata."""
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        return {
            "status": "failed",
            "verified": False,
            "path": str(path),
            "content": "",
            "error": f"File not found: {path}",
        }

    ext = path.suffix.lower()
    cap = max(100, min(int(max_chars), 100000))

    try:
        if ext in _TEXT_EXTENSIONS:
            text = path.read_text(encoding="utf-8", errors="replace")
            truncated = len(text) > cap
            return {
                "status": "ok",
                "verified": True,
                "path": str(path),
                "method": "utf8_text",
                "truncated": truncated,
                "char_count": len(text),
                "content": text[:cap],
            }

        if ext == ".pdf":
            if importlib.util.find_spec("pypdf") is not None:
                import pypdf  # type: ignore

                reader = pypdf.PdfReader(str(path))
                text = "\n".join((p.extract_text() or "") for p in reader.pages).strip()
                method = "pypdf"
            elif importlib.util.find_spec("PyPDF2") is not None:
                import PyPDF2  # type: ignore

                reader = PyPDF2.PdfReader(str(path))
                text = "\n".join((p.extract_text() or "") for p in reader.pages).strip()
                method = "PyPDF2"
            else:
                text = _extract_pdf_text_stdlib(path.read_bytes())
                method = "stdlib_pdf_stream"

            if not text:
                return {
                    "status": "failed",
                    "verified": False,
                    "path": str(path),
                    "method": method,
                    "content": "",
                    "error": (
                        "No extractable text found in PDF "
                        "(it may be scanned/image-only or use unsupported encoding)."
                    ),
                }
            truncated = len(text) > cap
            return {
                "status": "ok",
                "verified": True,
                "path": str(path),
                "method": method,
                "truncated": truncated,
                "char_count": len(text),
                "content": text[:cap],
            }

        return {
            "status": "unsupported",
            "verified": False,
            "path": str(path),
            "content": "",
            "error": f"Unsupported document extension: {ext or '(none)'}",
        }
    except Exception as exc:
        return {
            "status": "failed",
            "verified": False,
            "path": str(path),
            "content": "",
            "error": str(exc),
        }


def _is_within_root(root: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def preview_organize_files(
    root_dir: str | Path,
    moves: Sequence[Dict[str, str]],
) -> Dict[str, Any]:
    """Validate and preview file move operations strictly inside ``root_dir``."""
    root = Path(root_dir).resolve()
    if not root.is_dir():
        return {
            "status": "failed",
            "verified": False,
            "planned": [],
            "rejected": [],
            "error": f"Directory not found: {root}",
        }

    planned: List[Dict[str, str]] = []
    rejected: List[Dict[str, str]] = []

    for item in moves:
        src_raw = str(item.get("src") or "").strip()
        dst_raw = str(item.get("dst") or "").strip()
        if not src_raw or not dst_raw:
            rejected.append({"src": src_raw, "dst": dst_raw, "reason": "Missing src or dst."})
            continue
        src = (root / src_raw).resolve()
        dst = (root / dst_raw).resolve()
        if not _is_within_root(root, src) or not _is_within_root(root, dst):
            rejected.append({"src": src_raw, "dst": dst_raw, "reason": "Path escapes root_dir."})
            continue
        if not src.is_file():
            rejected.append({"src": src_raw, "dst": dst_raw, "reason": "Source file not found."})
            continue
        if dst.exists():
            rejected.append({"src": src_raw, "dst": dst_raw, "reason": "Destination already exists."})
            continue
        planned.append({"src": str(src), "dst": str(dst)})

    return {
        "status": "preview",
        "verified": False,
        "root": str(root),
        "planned": planned,
        "rejected": rejected,
    }


def execute_organize_files(
    root_dir: str | Path,
    moves: Sequence[Dict[str, str]],
    approved: bool = False,
) -> Dict[str, Any]:
    """Execute validated file moves inside ``root_dir`` ONLY when ``approved=True``."""
    preview = preview_organize_files(root_dir, moves)
    if preview["status"] == "failed":
        return preview
    if not approved:
        return {
            **preview,
            "status": "approval_required",
            "message": "Preview generated. Explicit approval is required before moving files.",
        }

    moved: List[Dict[str, str]] = []
    errors: List[Dict[str, str]] = []
    for item in preview["planned"]:
        src = Path(item["src"])
        dst = Path(item["dst"])
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            if not dst.is_file():
                errors.append({"src": str(src), "dst": str(dst), "error": "Move could not be verified."})
            else:
                moved.append({"src": str(src), "dst": str(dst)})
        except Exception as exc:
            errors.append({"src": str(src), "dst": str(dst), "error": str(exc)})

    return {
        "status": "ok" if (moved and not errors and not preview["rejected"]) else ("partial" if moved else "failed"),
        "verified": bool(moved and not errors),
        "moved": moved,
        "rejected": preview["rejected"],
        "errors": errors,
    }
