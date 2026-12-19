"""Opt-in thousand-site BIR recognition; no automatic review or BKB write."""

from __future__ import annotations

import hashlib
import ssl
from collections import Counter
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .live_review import BIR_BKB_CONTRACT, BirWebsiteRecognizer, bir_verdict, observed_bkb_status
from .review_assets import ReviewAssetStore
from .web import WebFetchError, WebSafetyError, validate_https_url

_CURATED_SITES = (
    ('Python', 'https://www.python.org/'),
    ('GitHub', 'https://github.com/'),
    ('Mozilla', 'https://www.mozilla.org/'),
    ('Wikipedia', 'https://www.wikipedia.org/'),
    ('GitLab', 'https://gitlab.com/'),
    ('Bitbucket', 'https://bitbucket.org/'),
    ('Stack Overflow', 'https://stackoverflow.com/'),
    ('Reddit', 'https://www.reddit.com/'),
    ('Hacker News', 'https://news.ycombinator.com/'),
    ('Medium', 'https://medium.com/'),
    ('DEV Community', 'https://dev.to/'),
    ('Hashnode', 'https://hashnode.com/'),
    ('Docker', 'https://www.docker.com/'),
    ('Kubernetes', 'https://kubernetes.io/'),
    ('Node.js', 'https://nodejs.org/'),
    ('Rust', 'https://www.rust-lang.org/'),
    ('Go', 'https://go.dev/'),
    ('Ruby', 'https://www.ruby-lang.org/'),
    ('PHP', 'https://www.php.net/'),
    ('Django', 'https://www.djangoproject.com/'),
    ('Flask', 'https://palletsprojects.com/'),
    ('FastAPI', 'https://fastapi.tiangolo.com/'),
    ('React', 'https://react.dev/'),
    ('Vue', 'https://vuejs.org/'),
    ('Angular', 'https://angular.dev/'),
    ('Svelte', 'https://svelte.dev/'),
    ('Next.js', 'https://nextjs.org/'),
    ('Vercel', 'https://vercel.com/'),
    ('Netlify', 'https://www.netlify.com/'),
    ('Cloudflare', 'https://www.cloudflare.com/'),
    ('Amazon Web Services', 'https://aws.amazon.com/'),
    ('Microsoft Azure', 'https://azure.microsoft.com/'),
    ('Google Cloud', 'https://cloud.google.com/'),
    ('DigitalOcean', 'https://www.digitalocean.com/'),
    ('Akamai', 'https://www.akamai.com/'),
    ('Heroku', 'https://www.heroku.com/'),
    ('Render', 'https://render.com/'),
    ('Fly.io', 'https://fly.io/'),
    ('Railway', 'https://railway.app/'),
    ('Supabase', 'https://supabase.com/'),
    ('Firebase', 'https://firebase.google.com/'),
    ('Appwrite', 'https://appwrite.io/'),
    ('MongoDB', 'https://www.mongodb.com/'),
    ('Redis', 'https://redis.io/'),
    ('PostgreSQL', 'https://www.postgresql.org/'),
    ('MySQL', 'https://www.mysql.com/'),
    ('SQLite', 'https://www.sqlite.org/'),
    ('Elastic', 'https://www.elastic.co/'),
    ('Grafana', 'https://grafana.com/'),
    ('Prometheus', 'https://prometheus.io/'),
    ('Datadog', 'https://www.datadoghq.com/'),
    ('New Relic', 'https://newrelic.com/'),
    ('Sentry', 'https://sentry.io/'),
    ('Postman', 'https://www.postman.com/'),
    ('Insomnia', 'https://insomnia.rest/'),
    ('Swagger', 'https://swagger.io/'),
    ('OpenAPI Initiative', 'https://www.openapis.org/'),
    ('Figma', 'https://www.figma.com/'),
    ('Canva', 'https://www.canva.com/'),
    ('Miro', 'https://miro.com/'),
    ('Notion', 'https://www.notion.so/'),
    ('Obsidian', 'https://obsidian.md/'),
    ('Evernote', 'https://evernote.com/'),
    ('Trello', 'https://trello.com/'),
    ('Asana', 'https://asana.com/'),
    ('Linear', 'https://linear.app/'),
    ('Jira', 'https://www.atlassian.com/software/jira'),
    ('ClickUp', 'https://clickup.com/'),
    ('Airtable', 'https://www.airtable.com/'),
    ('Slack', 'https://slack.com/'),
    ('Discord', 'https://discord.com/'),
    ('Zoom', 'https://zoom.us/'),
    ('Microsoft Teams', 'https://www.microsoft.com/microsoft-teams/'),
    ('Telegram', 'https://telegram.org/'),
    ('Signal', 'https://signal.org/'),
    ('WhatsApp', 'https://www.whatsapp.com/'),
    ('Dropbox', 'https://www.dropbox.com/'),
    ('Box', 'https://www.box.com/'),
    ('OneDrive', 'https://onedrive.live.com/'),
    ('Proton', 'https://proton.me/'),
    ('DuckDuckGo', 'https://duckduckgo.com/'),
    ('Brave', 'https://brave.com/'),
    ('Firefox', 'https://www.firefox.com/'),
    ('Opera', 'https://www.opera.com/'),
    ('Vivaldi', 'https://vivaldi.com/'),
    ('Spotify', 'https://www.spotify.com/'),
    ('SoundCloud', 'https://soundcloud.com/'),
    ('Vimeo', 'https://vimeo.com/'),
    ('YouTube', 'https://www.youtube.com/'),
    ('Twitch', 'https://www.twitch.tv/'),
    ('Pinterest', 'https://www.pinterest.com/'),
    ('Behance', 'https://www.behance.net/'),
    ('Dribbble', 'https://dribbble.com/'),
    ('Unsplash', 'https://unsplash.com/'),
    ('Pexels', 'https://www.pexels.com/'),
    ('Pixabay', 'https://pixabay.com/'),
    ('OpenStreetMap', 'https://www.openstreetmap.org/'),
    ('Wikimedia', 'https://www.wikimedia.org/'),
    ('Khan Academy', 'https://www.khanacademy.org/'),
    ('Coursera', 'https://www.coursera.org/'),
)

SAMPLE_LIMIT = 1000


def _sample_host_key(url: str) -> str:
    host = urlsplit(validate_https_url(url)).hostname or ""
    return host.removeprefix("www.")


def _load_sample_sites() -> tuple[tuple[str, str], ...]:
    # Keep the original curated websites and a pinned, attributed domain subset.
    # The seed data is only a list of unverified targets, never a BKB mapping.
    path = Path(__file__).with_name("review_sample_domains.txt")
    with path.open("rb") as stream:
        payload = stream.read(64 * 1024 + 1)
    if len(payload) > 64 * 1024:
        raise ValueError("REVIEW_SEED_TOO_LARGE")
    domains = [line.strip() for line in payload.decode("utf-8").splitlines()
               if line.strip() and not line.lstrip().startswith("#")]
    sites = _CURATED_SITES + tuple((domain, "https://" + domain + "/") for domain in domains)
    if (len(sites) != SAMPLE_LIMIT or
            len({_sample_host_key(url) for _, url in sites}) != SAMPLE_LIMIT):
        raise ValueError("REVIEW_SEED_COUNT_OR_HOST_INVALID")
    return sites


SAMPLE_SITES = _load_sample_sites()
SAMPLE_PATH = Path("output/review_samples.json")
_SCHEMA = "1.0"
_MAX_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"^sample-[0-9a-f]{20}$")
_STATUSES = {"NOT_RUN", "FETCHED", "NOT_VERIFIED"}


def _sample_id(url: str) -> str:
    host = urlsplit(validate_https_url(url)).hostname or ""
    return "sample-" + hashlib.sha256(host.lower().encode("utf-8")).hexdigest()[:20]


class ReviewSampleStore:
    """Separate bounded trial results under output/; no approval/export API."""

    report_path = SAMPLE_PATH
    id_pattern = _ID

    def __init__(self, project_root: Path):
        self.root = project_root.resolve()
        self.output = self.root / "output"
        self.path = self.root / self.report_path

    def _guard(self) -> None:
        for path in (self.output, self.path):
            if path.is_symlink() or (path.exists() and path.resolve() != path):
                raise ValueError("REVIEW_SAMPLE_OUTPUT_REDIRECT_DENIED")
        if self.output.exists() and not self.output.is_dir():
            raise ValueError("REVIEW_SAMPLE_OUTPUT_NOT_DIRECTORY")
        if self.path.exists() and not self.path.is_file():
            raise ValueError("REVIEW_SAMPLE_OUTPUT_NOT_FILE")

    def load(self) -> dict:
        self._guard()
        if not self.path.exists():
            return {"schema_version": _SCHEMA, "samples": []}
        with self.path.open("rb") as stream:
            payload = stream.read(_MAX_BYTES + 1)
        if len(payload) > _MAX_BYTES:
            raise ValueError("REVIEW_SAMPLE_TOO_LARGE")
        try:
            document = json.loads(payload)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("REVIEW_SAMPLE_CORRUPT") from exc
        if (not isinstance(document, dict) or document.get("schema_version") != _SCHEMA
                or not isinstance(document.get("samples"), list)
                or len(document["samples"]) > SAMPLE_LIMIT):
            raise ValueError("REVIEW_SAMPLE_SCHEMA_INVALID")
        identifiers: set[str] = set()
        for item in document["samples"]:
            if (not isinstance(item, dict) or not isinstance(item.get("candidate_id"), str)
                    or not self.id_pattern.fullmatch(item["candidate_id"])
                    or item["candidate_id"] in identifiers
                    or item.get("sample_status") not in _STATUSES):
                raise ValueError("REVIEW_SAMPLE_ENTRY_INVALID")
            identifiers.add(item["candidate_id"])
        return document

    def save(self, document: dict) -> None:
        self._guard()
        payload = (json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
        if len(payload) > _MAX_BYTES:
            raise ValueError("REVIEW_SAMPLE_TOO_LARGE")
        self.output.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(prefix=".review-samples-", suffix=".tmp", dir=self.output)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            self._guard()
            os.replace(temporary, self.path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)


class RefreshedSampleStore(ReviewSampleStore):
    """New per-URL observations, not a rewrite of the historical batch.

    Reuse the guarded atomic report store. One distinct observation per source
    sample; a changed source record invalidates its display cache. The cached
    report is evidence for display, not authority to propose or approve.
    """

    report_path = Path("output/review_sample_refreshes.json")
    id_pattern = re.compile(r"^refresh-[0-9a-f]{20}$")

    @staticmethod
    def source_digest(sample: dict) -> str:
        data = json.dumps(sample, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    def load(self) -> dict:
        document = super().load()
        source_ids = set()
        for row in document["samples"]:
            source_id = row.get("source_sample_id")
            digest = row.get("source_sample_sha256")
            if (not isinstance(source_id, str) or not _ID.fullmatch(source_id)
                    or source_id in source_ids or not isinstance(digest, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or row.get("sample_status") != "FETCHED"):
                raise ValueError("REVIEW_REFRESH_ENTRY_INVALID")
            source_ids.add(source_id)
        return document

    def matching(self, trial: dict) -> dict[str, dict]:
        sources = {row["candidate_id"]: row for row in trial["samples"]}
        return {row["source_sample_id"]: row for row in self.load()["samples"]
                if row["source_sample_id"] in sources and row["source_sample_sha256"] ==
                self.source_digest(sources[row["source_sample_id"]])}

    def retain(self, sample: dict, observation) -> None:
        # A distinct ID prevents new rasters from replacing original evidence.
        ident = "refresh-" + observation.row["candidate_id"].removeprefix("live-")
        if not self.id_pattern.fullmatch(ident):
            raise ValueError("REVIEW_REFRESH_ID_INVALID")
        # Keep a bounded report; drop stale references to samples no longer in
        # the current batch without deleting their original image evidence.
        trial = ReviewSampleStore(self.root).load()
        if not any(row == sample for row in trial["samples"]):
            raise ValueError("REVIEW_REFRESH_SOURCE_CHANGED")
        current = self.matching(trial)
        document = {"schema_version": _SCHEMA}
        row = {key: value for key, value in observation.row.items()
               if not key.startswith("_") and key not in {"candidate_id", "visual_assets"}}
        row.update(candidate_id=ident, source_sample_id=sample["candidate_id"],
                   source_sample_sha256=self.source_digest(sample),
                   visual_assets=ReviewAssetStore(self.root).store(ident, observation.evidence))
        current[sample["candidate_id"]] = row
        document["samples"] = list(current.values())
        self.save(document)


_FAILURE_LABELS = {
    "ROBOTS_DISALLOW": "robots.txt không cho phép truy cập",
    "ROBOTS_UNAVAILABLE": "Không đọc được robots.txt",
    "ROBOTS_CRAWL_DELAY_EXCEEDS_BUDGET": "Giãn cách robots vượt giới hạn an toàn",
    "ROBOTS_REDIRECT_LOOP_DENIED": "robots.txt chuyển hướng lặp",
    "ROBOTS_TOO_MANY_REDIRECTS": "robots.txt chuyển hướng quá giới hạn",
    "ROBOTS_REDIRECT_LOCATION_MISSING": "robots.txt thiếu đích chuyển hướng",
    "ROBOTS_CROSS_HOST_REDIRECT_DENIED": "robots.txt chuyển sang hostname khác bị chặn",
    "WEB_REQUEST_FAILED": "Lỗi mạng hoặc TLS (chưa rõ loại)",
    "WEB_REQUEST_TIMEOUT": "Máy chủ không phản hồi đúng hạn",
    "WEB_TLS_ERROR": "Lỗi xác thực/kết nối TLS",
    "WEB_CONNECTION_REFUSED": "Máy chủ từ chối kết nối",
    "WEB_CONNECTION_RESET": "Kết nối bị ngắt giữa chừng",
    "DNS_LOOKUP_FAILED": "Không phân giải được địa chỉ DNS",
    "NON_PUBLIC_DESTINATION_DENIED": "Địa chỉ đích không công khai",
    "WEB_RESPONSE_TOO_LARGE": "Dữ liệu vượt giới hạn tải an toàn",
    "CROSS_HOST_REDIRECT_DENIED": "Chuyển sang hostname khác bị chặn",
    "TOO_MANY_REDIRECTS": "Quá nhiều lần chuyển hướng",
    "REDIRECT_LOOP_DENIED": "Chuyển hướng lặp vô hạn",
    "NON_HTML_RESPONSE": "Máy chủ không trả về HTML",
    "UNKNOWN_ERROR": "Không có mã lỗi chi tiết",
}


def failure_label(code: str) -> str:
    """Explain known failure codes without claiming a site's actual cause."""
    if code in _FAILURE_LABELS:
        return _FAILURE_LABELS[code]
    if code.startswith("ROBOTS_HTTP_STATUS_") and code.removeprefix("ROBOTS_HTTP_STATUS_").isdigit():
        return "robots.txt trả HTTP " + code.rsplit("_", 1)[-1]
    if code.startswith("WEB_HTTP_STATUS_") and code.removeprefix("WEB_HTTP_STATUS_").isdigit():
        status = code.rsplit("_", 1)[-1]
        return {"403": "Máy chủ từ chối truy cập (HTTP 403)",
                "429": "Máy chủ giới hạn tần suất (HTTP 429)",
                "401": "Cần xác thực (HTTP 401)",
                "404": "Không tìm thấy trang (HTTP 404)"}.get(status, "Trang trả HTTP " + status)
    return "Lỗi chưa phân loại"


def sample_failure_counts(items: list[dict]) -> dict[str, int]:
    """Group observed site errors; never infer causes from domain names."""
    counts = Counter(str(item.get("fetch_error") or "UNKNOWN_ERROR")
                     for item in items if item.get("sample_status") == "NOT_VERIFIED")
    return dict(sorted(counts.items(), key=lambda entry: (-entry[1], entry[0])))


def _safe_fetch_error(exc: Exception) -> str:
    """Avoid leaking OS/network error text while retaining useful diagnostics."""
    code = str(exc).splitlines()[0][:100]
    if code != "WEB_REQUEST_FAILED":
        return code or "UNKNOWN_ERROR"
    cause = exc.__cause__
    if isinstance(cause, TimeoutError):
        return "WEB_REQUEST_TIMEOUT"
    if isinstance(cause, ssl.SSLError):
        return "WEB_TLS_ERROR"
    if isinstance(cause, ConnectionRefusedError):
        return "WEB_CONNECTION_REFUSED"
    if isinstance(cause, ConnectionResetError):
        return "WEB_CONNECTION_RESET"
    return code


def _trial_record(label: str, url: str) -> dict:
    url = validate_https_url(url)
    return {"candidate_id": _sample_id(url), "sample_only": True, "sample_status": "NOT_RUN",
            "site_url": url, "site_host": urlsplit(url).hostname or "", "seed_label": label,
            "name_hint": label, "description_hint": "", "entity_role_hint": "",
            "bkb_status": "NOT_CHECKED", "bkb_candidates": [], "visual_assets": {},
            "recognition_contract": BIR_BKB_CONTRACT, "classification_reason": "BIR_NOT_RUN",
            "identity_verified": False, "ready_for_staging": False}


def collect_review_samples(project_root: Path, *, sites=SAMPLE_SITES, recognizer=None,
                           on_progress=None) -> dict:
    """Run the same BIR/BKB pipeline as live recognition for every target.

    Load the model before replacing the old report; reuse it and search caches.
    Fetch/model failures are unknown, not new brands. Batch mode never incurs
    paid search calls implicitly, creates queue entries or changes the BKB.
    """
    if not (1 <= len(sites) <= SAMPLE_LIMIT):
        raise ValueError("REVIEW_SAMPLE_COUNT_INVALID")
    items = [_trial_record(label, url) for label, url in sites]
    if len({_sample_host_key(item["site_url"]) for item in items}) != len(items):
        raise ValueError("REVIEW_SAMPLE_DUPLICATE_HOST")
    store = ReviewSampleStore(project_root)
    store.load()
    recognize = recognizer or BirWebsiteRecognizer(Path(project_root), allow_paid_fallback=False)
    images = ReviewAssetStore(Path(project_root))
    document = {"schema_version": _SCHEMA, "samples": items, "recognition_contract": BIR_BKB_CONTRACT}
    store.save(document)
    for index, item in enumerate(items, start=1):
        try:
            observation = recognize(item["site_url"])
        except (WebFetchError, WebSafetyError, ValueError, OSError) as exc:
            item["sample_status"] = "NOT_VERIFIED"
            item["classification_reason"] = "BIR_INPUT_NOT_VERIFIED"
            item["fetch_error"] = _safe_fetch_error(exc)
        else:
            # Keep the stable sample identity/seed; do not persist the live
            # session ID or the full unbounded HTML/search report.
            for key, value in observation.row.items():
                if key not in {"candidate_id", "visual_assets", "_source", "_review"}:
                    item[key] = value
            item["visual_assets"] = images.store(item["candidate_id"], observation.evidence)
        store.save(document)
        if on_progress is not None:
            on_progress(index, len(items), item["site_url"])
    statuses = Counter(observed_bkb_status(x) for x in items)
    inferred = sum(bir_verdict(x) is not None for x in items)
    fetched = sum(x["sample_status"] == "FETCHED" for x in items)
    return {"total": len(items), "fetched": fetched, "not_verified": len(items) - fetched,
            "bir_inferred": inferred, "bir_no_verdict": len(items) - inferred,
            "failure_reasons": sample_failure_counts(items),
            "with_logo": sum("logo" in x["visual_assets"] for x in items),
            "with_screenshot": sum("screenshot" in x["visual_assets"] for x in items),
            "bkb_possible_existing": statuses["POSSIBLE_EXISTING"],
            "bkb_not_found": statuses["NOT_FOUND"], "bkb_unknown": statuses["NOT_CHECKED"],
            "path": str(SAMPLE_PATH).replace("\\", "/"),
            "bkb_mutated": False, "review_queue_mutated": False}
