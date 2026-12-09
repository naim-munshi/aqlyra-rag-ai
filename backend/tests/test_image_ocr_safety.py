"""Bound image OCR before any high-memory raster operation.

Synthetic mock only: no user image bytes, provider API or production DB.
"""
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.parsers.image_parser import ImageOCRParser, MAX_OCR_IMAGE_PIXELS
from app.parsers.types import DocumentParsingError
from app.parsers import image_parser


@pytest.mark.parametrize("size", [(9001, 1000), (10000, 10000), (0, 20)])
def test_large_or_invalid_image_refused_before_decode(monkeypatch, size):
    source = Mock()
    source.__enter__ = Mock(return_value=source)
    source.__exit__ = Mock(return_value=False)
    source.format = "PNG"
    source.size = size
    monkeypatch.setattr(image_parser.Image, "open", lambda _: source)
    monkeypatch.setattr(
        image_parser.ImageOps, "exif_transpose",
        lambda _: pytest.fail("Oversized image was decoded"),
    )
    monkeypatch.setattr(
        image_parser.pytesseract, "image_to_string",
        lambda *a, **k: pytest.fail("Oversized image was OCR processed"),
    )
    with pytest.raises(DocumentParsingError, match="pixel limit"):
        ImageOCRParser().parse(Path("synthetic.png"))


def test_ocr_pixel_budget_matches_pdf_raster_budget():
    assert MAX_OCR_IMAGE_PIXELS == 9_000_000


def test_timeout_recovery_is_bounded_and_preserves_original_dimensions(tmp_path, monkeypatch):
    from PIL import Image
    from app.config.settings import settings

    path = tmp_path / "synthetic.png"
    Image.new("RGB", (2400, 1600), "white").save(path)
    monkeypatch.setattr(settings, "KNOWLEDGE_IMAGE_OCR_RECOVERY_ENABLED", True)
    monkeypatch.setattr(settings, "KNOWLEDGE_IMAGE_OCR_RECOVERY_TIMEOUT_SECONDS", 90)
    calls = []

    def ocr(image, *, lang, timeout):
        calls.append((image.size, lang, timeout))
        if len(calls) == 1:
            raise RuntimeError("Tesseract process timeout")
        return "Synthetic recovered source text."

    monkeypatch.setattr(image_parser.pytesseract, "image_to_string", ocr)
    result = ImageOCRParser().parse(path)
    assert calls == [((2400, 1600), "eng+jpn+ben", 30), ((1800, 1200), "eng+jpn+ben", 90)]
    assert result.units[0].content == "Synthetic recovered source text."
    metadata = result.units[0].metadata
    assert metadata["width"] == 2400 and metadata["height"] == 1600
    assert metadata["ocr_recovery_used"] is True


@pytest.mark.parametrize("enabled", [False, True])
def test_timeout_recovery_stops_after_bounded_attempts(tmp_path, monkeypatch, enabled):
    from PIL import Image
    from app.config.settings import settings

    path = tmp_path / "synthetic.png"
    Image.new("RGB", (100, 100), "white").save(path)
    monkeypatch.setattr(settings, "KNOWLEDGE_IMAGE_OCR_RECOVERY_ENABLED", enabled)
    ocr = Mock(side_effect=RuntimeError("Tesseract process timeout"))
    monkeypatch.setattr(image_parser.pytesseract, "image_to_string", ocr)
    with pytest.raises(DocumentParsingError, match="timed out"):
        ImageOCRParser().parse(path)
    assert ocr.call_count == (2 if enabled else 1)


def test_textless_image_is_never_retried_or_marked_searchable(tmp_path, monkeypatch):
    from PIL import Image
    from app.config.settings import settings

    path = tmp_path / "blank.png"
    Image.new("RGB", (100, 100), "white").save(path)
    monkeypatch.setattr(settings, "KNOWLEDGE_IMAGE_OCR_RECOVERY_ENABLED", True)
    ocr = Mock(return_value="  ")
    monkeypatch.setattr(image_parser.pytesseract, "image_to_string", ocr)
    with pytest.raises(DocumentParsingError, match="readable"):
        ImageOCRParser().parse(path)
    assert ocr.call_count == 1
