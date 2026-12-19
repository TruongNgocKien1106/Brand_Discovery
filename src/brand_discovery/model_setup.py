"""Local BIR inference package provisioning and explicit DINOv2 download.

The pinned BIR archive is a local installation source only. DINOv2 downloads
remain explicit and are never performed by normal URL lookup or Required tests.
"""

from __future__ import annotations

import json
import hashlib
import importlib.util
import zipfile
import shutil
import tempfile
from pathlib import Path

from .recognition import ModelError, _sha256

MODEL_ID = "facebook/dinov2-small"
REVISION = "ed25f3a31f01632728cabb09d1542f84ab7b0056"
_REQUIRED_FILES = ("config.json", "preprocessor_config.json", "model.safetensors")
_MAX_WEIGHT_BYTES = 150 * 1024 * 1024
# Verified original local archive, not a new training artifact or model revision.
_BIR_ARCHIVE_NAME = "BIR_Training_Review (3).zip"
_BIR_ARCHIVE_SHA256 = "7cffb60bd2882c06ad235542c509cd8af8c1e401de4290ee146b40ae96c19574"
_MAX_BIR_ARCHIVE_BYTES = 20 * 1024 * 1024


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def prepare_local_bir_package(project_root: Path) -> dict:
    """Install only pinned inference members from the existing local BIR ZIP.

    Preserve the source ZIP and original manifest, never overwrite a deployed
    package, and do not require the ZIP again after a successful installation.
    """
    from .bir_research import _REQUIRED, _verify_package

    root = Path(project_root).resolve()
    models = root / "models"
    target = models / "bir"
    if (_is_link(models) or _is_link(target) or models.resolve() != models or
            target.resolve() != target):
        raise ModelError("BIR_INSTALL_PATH_UNSAFE")
    if target.exists():
        _verify_package(target)
        return {"status": "ALREADY_PREPARED", "directory": str(target)}
    source = root / _BIR_ARCHIVE_NAME
    if _is_link(source) or not source.is_file():
        raise ModelError("BIR_LOCAL_ARCHIVE_MISSING")
    if source.stat().st_size > _MAX_BIR_ARCHIVE_BYTES:
        raise ModelError("BIR_LOCAL_ARCHIVE_TOO_LARGE")

    with source.open("rb") as stream:
        # Verify the actual open stream before consuming any archive member.
        digest = hashlib.sha256()
        remaining = _MAX_BIR_ARCHIVE_BYTES
        while True:
            chunk = stream.read(min(1024 * 1024, remaining + 1))
            if not chunk:
                break
            remaining -= len(chunk)
            if remaining < 0:
                raise ModelError("BIR_LOCAL_ARCHIVE_TOO_LARGE")
            digest.update(chunk)
        if digest.hexdigest() != _BIR_ARCHIVE_SHA256:
            raise ModelError("BIR_LOCAL_ARCHIVE_SHA256_MISMATCH")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            # Select known, fixed member names; never extract arbitrary ZIP paths.
            names = sorted(_REQUIRED | {"MANIFEST.json"})
            models.mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=".bir-stage-", dir=models))
            try:
                for name in names:
                    destination = stage / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(name) as member, destination.open("xb") as output:
                        shutil.copyfileobj(member, output)
                _verify_package(stage)
                if target.exists() or _is_link(target):
                    raise ModelError("BIR_INSTALL_TARGET_CHANGED")
                stage.rename(target)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
    return {"status": "PREPARED", "directory": str(target)}


def _verify_local_files(folder: Path) -> dict:
    if _is_link(folder) or not folder.is_dir():
        raise ModelError("BIR_DINO_DIRECTORY_INVALID")
    manifest_file = folder / "encoder_manifest.json"
    if _is_link(manifest_file) or not manifest_file.is_file():
        raise ModelError("BIR_DINO_FILES_OR_MANIFEST_MISSING")
    try:
        if manifest_file.stat().st_size > 8192:
            raise ModelError("BIR_DINO_HASH_MANIFEST_INVALID")
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ModelError("BIR_DINO_HASH_MANIFEST_INVALID") from exc
    if (not isinstance(manifest, dict) or manifest.get("model_id") != MODEL_ID or
            manifest.get("revision") != REVISION or
            not isinstance(manifest.get("sha256"), dict) or
            set(manifest["sha256"]) != set(_REQUIRED_FILES)):
        raise ModelError("BIR_DINO_HASH_MANIFEST_INVALID")
    for filename in _REQUIRED_FILES:
        path = folder / filename
        digest = manifest["sha256"].get(filename)
        if (_is_link(path) or not path.is_file() or not isinstance(digest, str) or
                len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest) or
                path.stat().st_size <= 0 or path.stat().st_size > _MAX_WEIGHT_BYTES or
                _sha256(path) != digest):
            raise ModelError("BIR_DINO_SHA256_MISMATCH")
    try:
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        processor = json.loads((folder / "preprocessor_config.json").read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ModelError("BIR_DINO_CONFIGURATION_INVALID") from exc
    if (not isinstance(config, dict) or not isinstance(processor, dict) or
            config.get("model_type") != "dinov2" or config.get("hidden_size") != 384 or
            processor.get("do_normalize") is not True or
            processor.get("do_center_crop") is not True):
        raise ModelError("BIR_DINO_CONFIGURATION_INVALID")
    return manifest


def prepare_local_encoder(project_root: Path, *, download=None) -> dict:
    """Fetch exactly three files at the frozen BIR revision; no project data upload."""
    root = Path(project_root).resolve()
    models = root / "models"
    target = models / "dinov2-small"
    if (_is_link(models) or _is_link(target) or models.resolve() != models or
            target.resolve() != target):
        raise ModelError("BIR_DINO_INSTALL_PATH_UNSAFE")
    if target.exists():
        return {"status": "ALREADY_PREPARED", "directory": str(target),
                "manifest": _verify_local_files(target)}
    if download is None:
        missing = [name for name in ("torch", "transformers", "safetensors")
                   if importlib.util.find_spec(name) is None]
        if missing:
            raise ModelError("BIR_DINO_DEPENDENCIES_MISSING: " + ",".join(missing))
        try:
            from huggingface_hub import hf_hub_download
        except ImportError as exc:
            raise ModelError("BIR_DINO_HUB_PACKAGE_UNAVAILABLE") from exc
        download = hf_hub_download
    models.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".dinov2-stage-", dir=models))
    try:
        hashes = {}
        for filename in _REQUIRED_FILES:
            try:
                fetched = Path(download(repo_id=MODEL_ID, filename=filename,
                                        revision=REVISION, local_dir=str(stage)))
            except Exception as exc:
                raise ModelError("BIR_DINO_DOWNLOAD_FAILED") from exc
            expected = stage / filename
            if (fetched.resolve() != expected.resolve() or _is_link(expected) or
                    not expected.is_file() or expected.stat().st_size > _MAX_WEIGHT_BYTES):
                raise ModelError("BIR_DINO_DOWNLOADED_FILE_INVALID")
            hashes[filename] = _sha256(expected)
        manifest = {"model_id": MODEL_ID, "revision": REVISION, "sha256": hashes}
        (stage / "encoder_manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        _verify_local_files(stage)
        if target.exists():
            raise ModelError("BIR_DINO_INSTALL_TARGET_CHANGED")
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {"status": "PREPARED", "directory": str(target), "manifest": manifest}
