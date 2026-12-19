"""Bounded, optional DINOv2 embedding cache for repeat research observations.

Only derived float32 vectors are persisted. Cache entries are NOT trusted labels,
BKB reference data, ownership evidence, or a substitute for running the encoder
on previously unseen pixels.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from .recognition import ModelError
from .metrics import start_ns, elapsed_ms

_DIMENSION = 384
_MAX_CACHE_ENTRY_BYTES = 4096
_CACHE_VERSION = b"BIR_RESEARCH_DINO_PATCH_CACHE_V1\0"


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


class EmbeddingCache:
    """Content/encoder/preprocessing-addressed vectors, isolated under output/."""

    def __init__(self, project_root: Path, *, encoder_fingerprint: str):
        root = Path(project_root).resolve()
        output = root / "output"
        cache = output / "embedding_cache"
        if (_is_link(output) or _is_link(cache) or output.resolve() != output or
                cache.resolve() != cache):
            raise ModelError("BIR_EMBEDDING_CACHE_PATH_UNSAFE")
        if (not isinstance(encoder_fingerprint, str) or len(encoder_fingerprint) != 64 or
                any(c not in "0123456789abcdef" for c in encoder_fingerprint)):
            raise ModelError("BIR_EMBEDDING_ENCODER_FINGERPRINT_INVALID")
        try:
            cache.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ModelError("BIR_EMBEDDING_CACHE_CREATE_FAILED") from exc
        if _is_link(cache) or not cache.is_dir() or cache.resolve() != cache:
            raise ModelError("BIR_EMBEDDING_CACHE_PATH_UNSAFE")
        self.root = cache
        self.encoder_fingerprint = encoder_fingerprint
        self.hits = 0
        self.misses = 0
        self.writes = 0

    def _filename(self, prepared) -> Path:
        digest = hashlib.sha256()
        digest.update(_CACHE_VERSION)
        digest.update(self.encoder_fingerprint.encode("ascii"))
        digest.update(prepared.mode.encode("ascii"))
        digest.update(str(prepared.size).encode("ascii"))
        digest.update(prepared.tobytes())
        return self.root / (digest.hexdigest() + ".npy")

    def read(self, path: Path):
        import numpy as np
        if _is_link(path):
            raise ModelError("BIR_EMBEDDING_CACHE_LINK_DENIED")
        if not path.exists():
            self.misses += 1
            return None
        try:
            if not path.is_file() or path.stat().st_size > _MAX_CACHE_ENTRY_BYTES:
                raise ModelError("BIR_EMBEDDING_CACHE_INVALID")
            with path.open("rb") as stream:
                # Check shape BEFORE allocation; a small .npy header could
                # otherwise request a multi-gigabyte array from np.load.
                version = np.lib.format.read_magic(stream)
                if version == (1, 0):
                    header = np.lib.format.read_array_header_1_0(stream, max_header_size=1024)
                elif version == (2, 0):
                    header = np.lib.format.read_array_header_2_0(stream, max_header_size=1024)
                else:
                    raise ModelError("BIR_EMBEDDING_CACHE_INVALID")
                shape, fortran, dtype = header
                if shape != (_DIMENSION,) or fortran or dtype != np.dtype("float32"):
                    raise ModelError("BIR_EMBEDDING_CACHE_INVALID")
                payload = stream.read(_DIMENSION * 4 + 1)
                if len(payload) != _DIMENSION * 4:
                    raise ModelError("BIR_EMBEDDING_CACHE_INVALID")
                vector = np.frombuffer(payload, dtype=np.float32).copy()
            if (not np.isfinite(vector).all() or
                    not 0.999 <= float(np.linalg.norm(vector)) <= 1.001):
                raise ModelError("BIR_EMBEDDING_CACHE_INVALID")
        except (OSError, ValueError, EOFError) as exc:
            raise ModelError("BIR_EMBEDDING_CACHE_INVALID") from exc
        self.hits += 1
        return vector

    def write(self, path: Path, vector) -> None:
        import numpy as np
        data = np.asarray(vector, dtype=np.float32)
        if (data.shape != (_DIMENSION,) or not np.isfinite(data).all() or
                not 0.999 <= float(np.linalg.norm(data)) <= 1.001):
            raise ModelError("BIR_EMBEDDING_VECTOR_INVALID")
        if _is_link(path):
            raise ModelError("BIR_EMBEDDING_CACHE_LINK_DENIED")
        fd, staging = tempfile.mkstemp(prefix=".entry-", suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as stream:
                np.save(stream, data, allow_pickle=False)
                stream.flush()
                os.fsync(stream.fileno())
            if _is_link(path):
                raise ModelError("BIR_EMBEDDING_CACHE_LINK_DENIED")
            os.replace(staging, path)
            self.writes += 1
        finally:
            if os.path.exists(staging):
                os.unlink(staging)


class CachedDinoEncoder:
    """Batch-aware cache adapter for the unchanged frozen BIR DINOv2 index."""

    def __init__(self, encoder, cache: EmbeddingCache, reference_module):
        self.encoder = encoder
        self.cache = cache
        self.reference_module = reference_module
        self.model_id = encoder.model_id
        self.revision = encoder.revision
        self.encoder_elapsed_ms = 0.0
        self.cache_io_elapsed_ms = 0.0

    def embed(self, images, batch_size=8):
        import numpy as np
        if not images:
            return np.empty((0, _DIMENSION), dtype=np.float32)
        prepared = [self.reference_module._prepared(image) for image in images]
        paths = [self.cache._filename(image) for image in prepared]
        seen = {}
        ordered = [None] * len(images)
        missing = {}
        for index, path in enumerate(paths):
            if path in seen:
                # Identical image proposals are calculated only once in this batch.
                seen[path].append(index)
                continue
            seen[path] = [index]
            cache_start = start_ns()
            try:
                cached = self.cache.read(path)
            finally:
                self.cache_io_elapsed_ms += elapsed_ms(cache_start)
            if cached is None:
                missing[path] = prepared[index]
            else:
                ordered[index] = cached
        if missing:
            encode_start = start_ns()
            try:
                computed = np.asarray(self.encoder.embed(list(missing.values()), batch_size=batch_size))
            finally:
                self.encoder_elapsed_ms += elapsed_ms(encode_start)
            if (computed.shape != (len(missing), _DIMENSION) or
                    not np.isfinite(computed).all()):
                raise ModelError("BIR_EMBEDDING_VECTOR_INVALID")
            computed = self.reference_module._normalized(computed)
            for (path, _), vector in zip(missing.items(), computed):
                cache_start = start_ns()
                try:
                    self.cache.write(path, vector)
                finally:
                    self.cache_io_elapsed_ms += elapsed_ms(cache_start)
                ordered[seen[path][0]] = vector
        for positions in seen.values():
            for repeated in positions[1:]:
                ordered[repeated] = ordered[positions[0]]
        return np.stack(ordered).astype(np.float32, copy=False)
