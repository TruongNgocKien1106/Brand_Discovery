"""Bounded, untrusted visual evidence retained only for manual brand review.

The browser never fetches remote image hints. Only inspected/re-encoded local
raster files are exposed by the loopback review UI. No BKB writes occur.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import tempfile
import warnings
from pathlib import Path

from .web import validate_https_url

ASSETS_DIR = Path("output/review_assets")
_ID = re.compile(r"^(?:review|sample|refresh)-[0-9a-f]{20}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_NAMES = {"logo": ("logo.png", "image/png"),
          "screenshot": ("screenshot.jpg", "image/jpeg")}
_MAX_INPUT = 2 * 1024 * 1024
_MAX_SAVED = 2 * 1024 * 1024


class ReviewEvidenceBuffer:
    """Hold already fetched images briefly until NOT_FOUND is known.

    Not serialized to report JSON; image buffers are never interpreted as
    signed or independently verified identity evidence.
    """

    def __init__(self) -> None:
        self._items: dict[str, dict] = {}

    def __call__(self, page_url: str, *, logo_bytes: bytes | None,
                 logo_source_url: str | None,
                 screenshot_bytes: bytes | None) -> None:
        if not isinstance(page_url, str):
            return
        try:
            url = validate_https_url(page_url)
        except ValueError:
            return
        self._items[url] = {
            "logo": logo_bytes if isinstance(logo_bytes, bytes) and 0 < len(logo_bytes) <= _MAX_INPUT else None,
            "logo_source_url": logo_source_url if isinstance(logo_source_url, str) else None,
            "screenshot": (screenshot_bytes if isinstance(screenshot_bytes, bytes)
                           and 0 < len(screenshot_bytes) <= _MAX_INPUT else None),
        }

    def take(self, page_url: str) -> dict:
        return self._items.pop(page_url, {})


class ReviewAssetStore:
    """Store immutable-format review images beneath output/, keyed by review ID."""

    def __init__(self, project_root: Path):
        self.root = project_root.resolve()
        self.output = self.root / "output"
        self.directory = self.root / ASSETS_DIR

    def _path(self, candidate_id: str, kind: str) -> Path:
        if not _ID.fullmatch(candidate_id or "") or kind not in _NAMES:
            raise ValueError("REVIEW_ASSET_IDENTIFIER_INVALID")
        folder = self.directory / candidate_id
        target = folder / _NAMES[kind][0]
        for node in (self.output, self.directory, folder, target):
            if node.is_symlink() or (node.exists() and node.resolve() != node):
                raise ValueError("REVIEW_ASSET_REDIRECT_DENIED")
        if (self.output.exists() and not self.output.is_dir()) or (self.directory.exists() and not self.directory.is_dir()) or (folder.exists() and not folder.is_dir()):
            raise ValueError("REVIEW_ASSET_OUTPUT_NOT_DIRECTORY")
        return target

    @staticmethod
    def _raster(raw: bytes, kind: str) -> bytes | None:
        if not isinstance(raw, bytes) or not (0 < len(raw) <= _MAX_INPUT):
            return None
        try:
            from PIL import Image
        except ImportError:
            return None
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(raw)) as image:
                    if image.format not in {"JPEG", "PNG", "WEBP"} or not (0 < image.width <= 4096 and 0 < image.height <= 4096) or image.width * image.height > 4_000_000:
                        return None
                    image.load()
                    image.thumbnail((1280, 720) if kind == "screenshot" else (512, 512))
                    if kind == "screenshot":
                        converted = image.convert("RGB")
                        output = io.BytesIO()
                        converted.save(output, format="JPEG", quality=76, optimize=True)
                    else:
                        converted = image.convert("RGBA")
                        output = io.BytesIO()
                        converted.save(output, format="PNG", optimize=True)
                    payload = output.getvalue()
                    return payload if len(payload) <= _MAX_SAVED else None
        except (OSError, ValueError,
                Image.DecompressionBombError, Image.DecompressionBombWarning):
            return None

    def store(self, candidate_id: str, evidence: dict) -> dict:
        records: dict[str, dict] = {}
        for kind in ("screenshot", "logo"):
            raw = evidence.get(kind)
            payload = self._raster(raw, kind)
            if not payload:
                continue
            path = self._path(candidate_id, kind)
            path.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(payload).hexdigest()
            if not path.exists() or self.read(candidate_id, kind, digest=None) != payload:
                self._write_atomic(path, payload)
            info = {"media_type": _NAMES[kind][1], "sha256": digest,
                    "path": str(ASSETS_DIR / candidate_id / _NAMES[kind][0]).replace("\\", "/"),
                    "identity_verified": False}
            if kind == "screenshot":
                info["capture_mode"] = "ISOLATED_HTML_NO_EXTERNAL_RESOURCES"
            else:
                source = evidence.get("logo_source_url")
                info["source_url_hint"] = source[:512] if isinstance(source, str) else None
                info["capture_mode"] = "FETCHED_PAGE_IMAGE_UNVERIFIED_LOGO"
            records[kind] = info
        return records

    def _write_atomic(self, path: Path, payload: bytes) -> None:
        name = None
        try:
            fd, name = tempfile.mkstemp(prefix=".review-evidence-", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            self._path(path.parent.name, "screenshot" if path.name == "screenshot.jpg" else "logo")
            os.replace(name, path)
        finally:
            if name and os.path.exists(name):
                os.unlink(name)

    def read(self, candidate_id: str, kind: str, digest: str | None) -> bytes:
        path = self._path(candidate_id, kind)
        if digest is not None and (not isinstance(digest, str) or not _SHA.fullmatch(digest)):
            raise ValueError("REVIEW_ASSET_HASH_INVALID")
        with path.open("rb") as stream:
            payload = stream.read(_MAX_SAVED + 1)
        if not payload or len(payload) > _MAX_SAVED:
            raise ValueError("REVIEW_ASSET_SIZE_INVALID")
        if digest is not None and hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("REVIEW_ASSET_CHECKSUM_MISMATCH")
        return payload
