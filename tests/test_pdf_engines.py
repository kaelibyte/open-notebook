"""Tests for the marker/MinerU PDF engine chain (utils/pdf_engines.py).

The chain is the piece that decides whether a PDF gets extracted at all, so
these tests cover the ordering, the skip-when-unconfigured rule, and the
guarantee that a failing engine never fails the ingestion. They stub the engines
themselves: marker needs ~1 GB of models and MinerU needs network and a token,
so the real library is exercised separately, not in the unit suite.
"""

import io
import zipfile

import pytest
from content_core.common import ExtractionOutput

from open_notebook.utils import pdf_engines
from open_notebook.utils.pdf_engines import (
    MinerUConfig,
    PdfEngineError,
    _markdown_from_zip,
    extract_pdf,
    is_native_pdf_engine,
    pdf_engine_chain,
)


def _output(text: str) -> ExtractionOutput:
    return ExtractionOutput(
        content=text, source_type="file", identified_type="application/pdf"
    )


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(b"%PDF-1.4 fake")
    return str(path)


class TestEngineSelection:
    @pytest.mark.parametrize(
        "engine, expected",
        [
            ("marker", ["marker", "mineru"]),
            ("marker", ["marker", "mineru"]),
            ("mineru", ["mineru"]),
            ("auto", ["marker", "mineru"]),
            (None, ["marker", "mineru"]),
            ("", ["marker", "mineru"]),
            # A stale or unexpected value must still prefer the best engine.
            ("docling", ["marker", "mineru"]),
        ],
    )
    def test_chain_order(self, engine, expected):
        assert pdf_engine_chain(engine) == expected

    def test_only_pdf_engines_are_native(self):
        assert is_native_pdf_engine("marker") is True
        assert is_native_pdf_engine("mineru") is True
        assert is_native_pdf_engine("MARker") is True
        assert is_native_pdf_engine("docling") is False
        assert is_native_pdf_engine("simple") is False
        assert is_native_pdf_engine(None) is False
        assert is_native_pdf_engine("") is False


class TestFallbackChain:
    @pytest.mark.asyncio
    async def test_marker_success_short_circuits(self, pdf, monkeypatch):
        """A working marker must not call MinerU or content-core."""

        def marker_ok(_path):
            return _output("from marker")

        async def mineru_boom(*_a, **_k):
            raise AssertionError("MinerU must not run when marker succeeded")

        async def fallback():
            raise AssertionError("content-core must not run when marker succeeded")

        monkeypatch.setattr(pdf_engines, "extract_pdf_marker", marker_ok)
        monkeypatch.setattr(pdf_engines, "extract_pdf_mineru", mineru_boom)

        result = await extract_pdf(
            pdf,
            engine="marker",
            mineru=MinerUConfig(token="t"),
            content_core_fallback=fallback,
        )
        assert result.content == "from marker"

    @pytest.mark.asyncio
    async def test_marker_failure_falls_through_to_mineru(self, pdf, monkeypatch):
        def marker_fail(_path):
            raise PdfEngineError("marker", "no text")

        async def mineru_ok(_path, _config):
            return _output("from mineru")

        async def fallback():
            raise AssertionError("content-core must not run when MinerU succeeded")

        monkeypatch.setattr(pdf_engines, "extract_pdf_marker", marker_fail)
        monkeypatch.setattr(pdf_engines, "extract_pdf_mineru", mineru_ok)

        result = await extract_pdf(
            pdf,
            engine="marker",
            mineru=MinerUConfig(token="t"),
            content_core_fallback=fallback,
        )
        assert result.content == "from mineru"

    @pytest.mark.asyncio
    async def test_both_fail_falls_through_to_content_core(self, pdf, monkeypatch):
        def marker_fail(_path):
            raise PdfEngineError("marker", "no text")

        async def mineru_fail(_path, _config):
            raise PdfEngineError("mineru", "api down")

        async def fallback():
            return _output("from content-core")

        monkeypatch.setattr(pdf_engines, "extract_pdf_marker", marker_fail)
        monkeypatch.setattr(pdf_engines, "extract_pdf_mineru", mineru_fail)

        result = await extract_pdf(
            pdf,
            engine="marker",
            mineru=MinerUConfig(token="t"),
            content_core_fallback=fallback,
        )
        assert result.content == "from content-core"

    @pytest.mark.asyncio
    async def test_unconfigured_mineru_is_skipped(self, pdf, monkeypatch):
        """Without a token, MinerU is never called and ingestion still works."""
        calls = []

        def marker_fail(_path):
            raise PdfEngineError("marker", "no text")

        async def mineru_should_not_run(*_a, **_k):
            calls.append("mineru")
            raise AssertionError("MinerU ran despite no token")

        async def fallback():
            return _output("from content-core")

        monkeypatch.setattr(pdf_engines, "extract_pdf_marker", marker_fail)
        monkeypatch.setattr(pdf_engines, "extract_pdf_mineru", mineru_should_not_run)

        result = await extract_pdf(
            pdf, engine="marker", mineru=None, content_core_fallback=fallback
        )
        assert result.content == "from content-core"
        assert calls == []

    @pytest.mark.asyncio
    async def test_unexpected_marker_crash_does_not_break_ingestion(
        self, pdf, monkeypatch
    ):
        """A crash inside a vendored engine must degrade, not fail the source."""

        def marker_crash(_path):
            raise RuntimeError("onnxruntime exploded")

        async def fallback():
            return _output("from content-core")

        monkeypatch.setattr(pdf_engines, "extract_pdf_marker", marker_crash)

        result = await extract_pdf(
            pdf, engine="marker", mineru=None, content_core_fallback=fallback
        )
        assert result.content == "from content-core"

    @pytest.mark.asyncio
    async def test_mineru_selected_does_not_retry_marker(self, pdf, monkeypatch):
        """Choosing MinerU means exactly that; marker is not tried first."""
        order = []

        async def mineru_fail(_path, _config):
            order.append("mineru")
            raise PdfEngineError("mineru", "api down")

        async def fallback():
            order.append("content-core")
            return _output("from content-core")

        def marker_records_call(_path):
            order.append("marker")
            return _output("marker")

        monkeypatch.setattr(pdf_engines, "extract_pdf_marker", marker_records_call)
        monkeypatch.setattr(pdf_engines, "extract_pdf_mineru", mineru_fail)

        await extract_pdf(
            pdf,
            engine="mineru",
            mineru=MinerUConfig(token="t"),
            content_core_fallback=fallback,
        )
        assert order == ["mineru", "content-core"]

    @pytest.mark.asyncio
    async def test_content_core_error_propagates(self, pdf, monkeypatch):
        """The last link's failure is the caller's to translate, not swallowed."""

        def marker_fail(_path):
            raise PdfEngineError("marker", "no text")

        async def fallback():
            raise ValueError("unsupported")

        monkeypatch.setattr(pdf_engines, "extract_pdf_marker", marker_fail)

        with pytest.raises(ValueError, match="unsupported"):
            await extract_pdf(
                pdf, engine="marker", mineru=None, content_core_fallback=fallback
            )


class TestMinerUZip:
    """The result archive's member name varies between hosted API and SDK."""

    @staticmethod
    def _zip(members: dict[str, str]) -> zipfile.ZipFile:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            for name, content in members.items():
                archive.writestr(name, content)
        buf.seek(0)
        return zipfile.ZipFile(buf)

    def test_hosted_api_member(self):
        assert _markdown_from_zip(self._zip({"full.md": "hosted"})) == "hosted"

    def test_local_sdk_member(self):
        assert _markdown_from_zip(self._zip({"markdown.md": "sdk"})) == "sdk"

    def test_falls_back_to_any_markdown_outside_images(self):
        archive = self._zip({"images/a.png": "", "notes.md": "other"})
        assert _markdown_from_zip(archive) == "other"

    def test_missing_markdown_raises_engine_error(self):
        with pytest.raises(PdfEngineError):
            _markdown_from_zip(self._zip({"images/a.png": ""}))


class TestMinerUConfig:
    @pytest.mark.asyncio
    async def test_oversized_file_fails_before_network(self, pdf, monkeypatch):
        monkeypatch.setattr(pdf_engines, "MINERU_MAX_UPLOAD_BYTES", 10)
        with pytest.raises(PdfEngineError, match="above the API"):
            await pdf_engines.extract_pdf_mineru(pdf, MinerUConfig(token="t"))
