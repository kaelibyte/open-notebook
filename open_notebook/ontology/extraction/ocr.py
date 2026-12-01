"""OCR engines that run on this machine.

Two backends are supported, both local and both reported as unavailable rather
than silently skipped when missing:

``vision``
    Apple's Vision framework (``VNRecognizeTextRequest``). On macOS the ``vision``
    command line tool ships with the system, so no install is needed; it is
    invoked through the small Swift program this module writes into its private
    scratch directory and compiles once with the system Swift compiler. Language
    detection is on, which is what keeps a bilingual (English/Chinese) page from
    being recognised as one language only.

``tesseract``
    A local ``tesseract`` binary. Languages come from the configured list.

The protected Linux deployment ships neither: it configures one of them, or
imports text-layer PDFs only and reports scanned pages as unsupported.
"""

from __future__ import annotations

import asyncio
import json
import platform
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from loguru import logger

from open_notebook.ontology.extraction import ExtractionFailed
from open_notebook.ontology.extraction.layout import Word

OCR_TIMEOUT_SECONDS = 120

#: Where an ``auto`` engine looks for a local Tesseract. An explicit
#: ``tesseract`` selection also accepts ``tesseract`` on ``PATH``.
TESSERACT_HINTS = ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract")

#: The Vision helper. It reads one image, writes one line of JSON per
#: recognised line of text to stdout, and never touches the network.
_VISION_SOURCE = r"""
import Foundation
import ImageIO
import Vision

let arguments = CommandLine.arguments
guard arguments.count > 1 else {
    FileHandle.standardError.write("usage: vision-ocr <image>\n".data(using: .utf8)!)
    exit(64)
}
let url = URL(fileURLWithPath: arguments[1])
guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
    FileHandle.standardError.write("cannot read image\n".data(using: .utf8)!)
    exit(65)
}
let width = CGFloat(image.width)
let height = CGFloat(image.height)
let request = VNRecognizeTextRequest()
request.recognitionLevel = VNRequestTextRecognitionLevel.accurate
request.usesLanguageCorrection = true
let wanted = (arguments.count > 2 ? arguments[2] : "").split(separator: ",").map(String.init)
if let supported = try? request.supportedRecognitionLanguages() {
    let selected = wanted.filter { supported.contains($0) }
    if !selected.isEmpty { request.recognitionLanguages = selected }
}
if #available(macOS 13.0, *) { request.automaticallyDetectsLanguage = true }
let handler = VNImageRequestHandler(cgImage: image, options: [:])
do {
    try handler.perform([request])
} catch {
    FileHandle.standardError.write("ocr failed: \(error)\n".data(using: .utf8)!)
    exit(66)
}
var lines: [String] = []
for observation in (request.results ?? []) {
    guard let candidate = observation.topCandidates(1).first else { continue }
    let box = observation.boundingBox
    let text = candidate.string
        .replacingOccurrences(of: "\\", with: "\\\\")
        .replacingOccurrences(of: "\"", with: "\\\"")
        .replacingOccurrences(of: "\n", with: " ")
    lines.append(String(
        format: "{\"text\":\"%@\",\"confidence\":%.4f,\"x0\":%.2f,\"top\":%.2f,\"x1\":%.2f,\"bottom\":%.2f}",
        text, candidate.confidence,
        box.minX * width, (1 - box.maxY) * height,
        box.maxX * width, (1 - box.minY) * height
    ))
}
print("[" + lines.joined(separator: ",") + "]")
"""


@dataclass(frozen=True)
class OcrWords:
    words: list[Word]
    engine: str
    version: str


def _vision_helper(scratch: Path) -> Path | None:
    """The compiled Vision helper in ``scratch``, building it on first use."""
    binary = scratch / "vision-ocr"
    if binary.exists() and binary.stat().st_size > 0:
        return binary
    source = scratch / "vision-ocr.swift"
    source.write_text(_VISION_SOURCE, encoding="utf-8")
    try:
        result = subprocess.run(
            ["swiftc", "-O", "-o", str(binary), str(source)],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning(f"Could not build the Vision OCR helper: {error}")
        return None
    if result.returncode != 0 or not binary.exists():
        logger.warning(f"Could not build the Vision OCR helper: {result.stderr[-800:]}")
        return None
    return binary


def vision_available(scratch: Path | None) -> bool:
    if platform.system() != "Darwin" or shutil.which("swiftc") is None:
        return False
    if scratch is None:
        return False
    return _vision_helper(scratch) is not None


def tesseract_binary() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for hint in TESSERACT_HINTS:
        if Path(hint).is_file():
            return hint
    return None


def tesseract_available() -> bool:
    return tesseract_binary() is not None


def select_engine(configured: str, scratch: Path | None) -> str | None:
    """The OCR engine that will actually run, or None when none can."""
    if configured == "none":
        return None
    if configured in ("vision", "tesseract"):
        return configured
    if vision_available(scratch):
        return "vision"
    if tesseract_available():
        return "tesseract"
    return None


def _version_of(engine: str) -> str:
    try:
        if engine == "tesseract":
            binary = tesseract_binary()
            if not binary:
                return "unknown"
            result = subprocess.run(
                [binary, "--version"], capture_output=True, text=True, timeout=20
            )
            return result.stdout.splitlines()[0].strip() if result.stdout else "unknown"
        return f"macos-{platform.mac_ver()[0]}"
    except (OSError, subprocess.SubprocessError, IndexError):
        return "unknown"


def ocr_image(
    image_path: Path,
    *,
    engine: str,
    languages: str | None,
    scratch: Path,
) -> OcrWords:
    """OCR one rendered page image with the chosen local engine."""
    if engine == "vision":
        words = _vision_words(image_path, languages, scratch)
    elif engine == "tesseract":
        words = _tesseract_words(image_path, languages)
    else:
        raise ExtractionFailed("ocr_unsupported", f"unknown OCR engine {engine!r}")
    return OcrWords(words=words, engine=engine, version=_version_of(engine))


def _vision_words(image_path: Path, languages: str | None, scratch: Path) -> list[Word]:
    helper = _vision_helper(scratch)
    if helper is None:
        raise ExtractionFailed(
            "ocr_unsupported", "The Vision OCR helper is unavailable"
        )
    command = [str(helper), str(image_path)]
    if languages:
        command.append(languages)
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=OCR_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ExtractionFailed("ocr_failed", f"Vision OCR failed: {error}") from error
    if result.returncode != 0:
        raise ExtractionFailed(
            "ocr_failed", f"Vision OCR failed: {result.stderr.strip()[-500:]}"
        )
    try:
        payload = json.loads(result.stdout or "[]")
    except ValueError as error:
        raise ExtractionFailed(
            "ocr_failed", "Vision OCR returned an unreadable result"
        ) from error
    words: list[Word] = []
    for line in payload:
        text = str(line.get("text") or "").strip()
        if not text:
            continue
        # Vision reports a text box per line; each word is placed inside it by
        # spreading the box over the words so callers keep one layout model.
        words.extend(_spread(text, line))
    return words


def _spread(text: str, line: dict[str, object]) -> list[Word]:
    x0 = float(line["x0"])  # type: ignore[arg-type]
    x1 = float(line["x1"])  # type: ignore[arg-type]
    top = float(line["top"])  # type: ignore[arg-type]
    bottom = float(line["bottom"])  # type: ignore[arg-type]
    confidence = float(line.get("confidence", 1.0))  # type: ignore[arg-type]
    parts = text.split()
    if not parts:
        return []
    weights = [max(len(part), 1) for part in parts]
    total = sum(weights)
    words: list[Word] = []
    cursor = x0
    width = max(x1 - x0, 0.1)
    for part, weight in zip(parts, weights):
        span = width * weight / total
        words.append(
            Word(
                text=part,
                x0=cursor,
                top=top,
                x1=cursor + span,
                bottom=bottom,
                confidence=confidence,
            )
        )
        cursor += span
    return words


def _tesseract_words(image_path: Path, languages: str | None) -> list[Word]:
    binary = tesseract_binary()
    if binary is None:
        raise ExtractionFailed(
            "ocr_unsupported", "No local tesseract binary is available"
        )
    command = [binary, str(image_path), "stdout", "tsv"]
    if languages:
        command[3:3] = ["-l", languages]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=OCR_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ExtractionFailed("ocr_failed", f"tesseract failed: {error}") from error
    if result.returncode != 0:
        raise ExtractionFailed(
            "ocr_failed", f"tesseract failed: {result.stderr.strip()[-500:]}"
        )
    words: list[Word] = []
    for row in result.stdout.splitlines()[1:]:
        columns = row.split("\t")
        if len(columns) < 12 or columns[0] != "5":
            continue
        text = columns[11].strip()
        if not text:
            continue
        try:
            left, top, width, height = (int(value) for value in columns[6:10])
            confidence = float(columns[10]) / 100.0
        except ValueError:
            continue
        words.append(
            Word(
                text=text,
                x0=float(left),
                top=float(top),
                x1=float(left + width),
                bottom=float(top + height),
                confidence=confidence,
            )
        )
    return words


async def ocr_page(
    image_path: Path,
    *,
    engine: str,
    languages: str | None,
    scratch: Path,
) -> OcrWords:
    """Run :func:`ocr_image` off the event loop."""
    return await asyncio.to_thread(
        ocr_image, image_path, engine=engine, languages=languages, scratch=scratch
    )


def scratch_directory(prefix: str = "ontology-ocr-") -> Path:
    """A fresh private directory an OCR run may write into."""
    return Path(tempfile.mkdtemp(prefix=prefix))


def supported_languages(engine: str, scratch: Path) -> Sequence[str]:
    """The languages an engine advertises, for diagnostics only."""
    if engine != "tesseract":
        return ()
    binary = tesseract_binary()
    if binary is None:
        return ()
    try:
        result = subprocess.run(
            [binary, "--list-langs"], capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    return [line for line in result.stdout.splitlines()[1:] if line.strip()]
