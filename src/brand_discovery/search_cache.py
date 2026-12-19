"""Short-lived P856 evidence cache; never an ownership or BKB authority.

Only confirmed response contents from the fixed Wikidata API are cached.
All files are derived output under the active project's output directory.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

from .web import WebSafetyError

_QID = re.compile(r"Q[1-9][0-9]{0,11}\Z")
_TTL_SECONDS = 24 * 60 * 60
_MAX_ENTRY_BYTES = 4096


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


class WikidataP856Cache:
    """Cache only short-lived URL claims keyed by verified Wikidata QIDs."""

    def __init__(self, project_root: Path):
        root = Path(project_root).resolve()
        output = root / "output"
        cache = output / "wikidata_p856_cache"
        if (_is_link(output) or _is_link(cache) or
                output.resolve() != output or cache.resolve() != cache):
            raise WebSafetyError("SEARCH_P856_CACHE_PATH_UNSAFE")
        try:
            cache.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WebSafetyError("SEARCH_P856_CACHE_CREATE_FAILED") from exc
        if _is_link(cache) or not cache.is_dir() or cache.resolve() != cache:
            raise WebSafetyError("SEARCH_P856_CACHE_PATH_UNSAFE")
        self.root = cache

    def _path(self, qid: str) -> Path:
        if not isinstance(qid, str) or not _QID.fullmatch(qid):
            raise WebSafetyError("SEARCH_P856_CACHE_QID_INVALID")
        return self.root / (qid + ".json")

    def read(self, qid: str) -> list[str] | None:
        path = self._path(qid)
        if _is_link(path):
            raise WebSafetyError("SEARCH_P856_CACHE_LINK_DENIED")
        if not path.exists():
            return None
        try:
            if not path.is_file() or path.stat().st_size > _MAX_ENTRY_BYTES:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict) or data.get("version") != 1 or
                    data.get("qid") != qid or type(data.get("stored_at")) is not int):
                return None
            age = time.time() - data["stored_at"]
            if not 0 <= age <= _TTL_SECONDS:
                return None
            urls = data.get("official_urls")
            if (not isinstance(urls, list) or len(urls) > 3 or
                    any(not isinstance(url, str) or len(url) > 512 or
                        not url.startswith(("https://", "http://")) for url in urls)):
                return None
            return urls
        except (OSError, ValueError, UnicodeError, TypeError):
            return None  # Cache contents are not authoritative; re-fetch.

    def write(self, qid: str, official_urls: list[str]) -> None:
        path = self._path(qid)
        if _is_link(path):
            raise WebSafetyError("SEARCH_P856_CACHE_LINK_DENIED")
        if (len(official_urls) > 3 or any(not isinstance(url, str) or len(url) > 512
                                          for url in official_urls)):
            raise WebSafetyError("SEARCH_P856_CACHE_VALUE_INVALID")
        encoded = json.dumps({"version": 1, "qid": qid, "stored_at": int(time.time()),
                              "official_urls": official_urls},
                             ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        if len(encoded) > _MAX_ENTRY_BYTES:
            raise WebSafetyError("SEARCH_P856_CACHE_VALUE_INVALID")
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".p856-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            if _is_link(path):
                raise WebSafetyError("SEARCH_P856_CACHE_LINK_DENIED")
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
