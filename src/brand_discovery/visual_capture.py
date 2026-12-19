"""Offline browser rendering and optional OCR for research-only BIR evidence.

The HTML was already retrieved through PublicHttpsFetcher. Never navigate a
browser to the supplied URL or let untrusted HTML trigger network requests.
This produces an isolated HTML rendering, NOT a faithful live-page screenshot:
external CSS/fonts/images and JavaScript are deliberately unavailable.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from .metrics import start_ns, elapsed_ms

_MAX_HTML = 800_000
_MAX_SCREENSHOT = 2 * 1024 * 1024
_VIEWPORT = {"width": 1280, "height": 720}


@dataclass(frozen=True)
class VisualCapture:
    screenshot_bytes: bytes | None
    ocr_text: str
    ocr_backend: str
    render_mode: str = "ISOLATED_HTML_NO_EXTERNAL_RESOURCES"
    render_error: str | None = None
    ocr_error: str | None = None
    render_ms: float | None = None
    ocr_ms: float | None = None

    @property
    def screenshot_sha256(self) -> str | None:
        return hashlib.sha256(self.screenshot_bytes).hexdigest() if self.screenshot_bytes else None


def _offline_render(html: str) -> bytes:
    """Render previously fetched HTML; retry a transient browser launch once.

    Stage-specific, fixed errors make Windows browser failures diagnosable
    without serializing exception strings or untrusted website content.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("BIR_PLAYWRIGHT_NOT_INSTALLED") from exc

    for attempt in range(2):
        stage = "BROWSER_START"
        try:
            with sync_playwright() as playwright:
                stage = "BROWSER_LAUNCH"
                browser = playwright.chromium.launch(headless=True, timeout=12000)
                try:
                    stage = "BROWSER_CONTEXT"
                    context = browser.new_context(
                        viewport=_VIEWPORT,
                        device_scale_factor=1,
                        java_script_enabled=False,
                        service_workers="block",
                        accept_downloads=False,
                        offline=True,
                    )
                    try:
                        # Deny all external resources even if offline mode changes.
                        context.route("**/*", lambda route: route.abort())
                        page = context.new_page()
                        page.set_default_timeout(12000)
                        stage = "HTML_SET_CONTENT"
                        page.set_content(html, wait_until="domcontentloaded", timeout=12000)
                        stage = "SCREENSHOT"
                        return page.screenshot(
                            type="jpeg", quality=70, full_page=False,
                            scale="css", animations="disabled", timeout=12000,
                        )
                    finally:
                        context.close()
                finally:
                    browser.close()
        except Exception as exc:
            label = type(exc).__name__
            timeout = label == "TimeoutError"
            # Do not retry permanent missing-browser errors or failed page render.
            if attempt == 0 and stage in {"BROWSER_START", "BROWSER_LAUNCH"} and label in {
                "TimeoutError", "TargetClosedError"
            }:
                continue
            suffix = "TIMEOUT" if timeout else "FAILED"
            raise RuntimeError(f"BIR_RENDER_{stage}_{suffix}") from exc
    raise RuntimeError("BIR_RENDER_BROWSER_LAUNCH_FAILED")


def _ocr(screenshot: bytes) -> str:
    try:
        import pytesseract
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("BIR_OCR_DEPENDENCY_MISSING") from exc
    try:
        with Image.open(io.BytesIO(screenshot)) as image:
            raw = pytesseract.image_to_string(image, config="--psm 11", timeout=30)
    except Exception as exc:
        raise RuntimeError("BIR_TESSERACT_UNAVAILABLE") from exc
    return " ".join(str(raw).replace("\x00", " ").split())[:12000]


def capture_visual(html_bytes: bytes, *, renderer=None, ocr=None) -> VisualCapture:
    """One bounded capture; persist stage timings even on a partial failure."""
    if not isinstance(html_bytes, bytes) or len(html_bytes) > 2 * 1024 * 1024:
        return VisualCapture(None, "", "NOT_RUN", render_error="BIR_RENDER_HTML_INVALID")
    html = html_bytes.decode("utf-8-sig", "replace")[:_MAX_HTML]
    render_start = start_ns()
    try:
        image = (renderer or _offline_render)(html)
        if not isinstance(image, bytes) or not image or len(image) > _MAX_SCREENSHOT:
            raise RuntimeError("BIR_RENDER_IMAGE_SIZE_INVALID")
        from PIL import Image
        with Image.open(io.BytesIO(image)) as decoded:
            if decoded.format not in {"JPEG", "PNG"} or not (0 < decoded.width <= 2048 and 0 < decoded.height <= 2048):
                raise RuntimeError("BIR_RENDER_IMAGE_FORMAT_INVALID")
            decoded.verify()
    except RuntimeError as exc:
        return VisualCapture(None, "", "NOT_RUN", render_error=str(exc),
                             render_ms=elapsed_ms(render_start))
    except Exception:
        return VisualCapture(None, "", "NOT_RUN", render_error="BIR_RENDER_IMAGE_INVALID",
                             render_ms=elapsed_ms(render_start))
    render_ms = elapsed_ms(render_start)
    ocr_start = start_ns()
    try:
        text = (ocr or _ocr)(image)
        if not isinstance(text, str):
            raise RuntimeError("BIR_OCR_OUTPUT_INVALID")
        cleaned = " ".join(text.replace("\x00", " ").split())[:12000]
        return VisualCapture(image, cleaned, "TESSERACT" if ocr is None else "INJECTED",
                             render_ms=render_ms, ocr_ms=elapsed_ms(ocr_start))
    except RuntimeError as exc:
        return VisualCapture(image, "", "UNAVAILABLE", ocr_error=str(exc),
                             render_ms=render_ms, ocr_ms=elapsed_ms(ocr_start))
    except Exception:
        return VisualCapture(image, "", "UNAVAILABLE", ocr_error="BIR_OCR_FAILED",
                             render_ms=render_ms, ocr_ms=elapsed_ms(ocr_start))
