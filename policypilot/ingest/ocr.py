"""OCR for image-only PDF pages (7 assurance reports are 96-dpi scans).

RapidOCR (ONNX, pip-only, runs on Windows and macOS) reads characters well
but drops the spaces between words. Raw OCR lines are cached per file hash
under store/ocr_cache/, and word boundaries are restored later by
`segment.py` using the vocabulary of the text-layer documents.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pypdf

from ..paths import OCR_CACHE

SCALE = 2.0  # upscaling fixes most character errors at 96 dpi


def needs_ocr(reader: pypdf.PdfReader) -> bool:
    text = "".join((p.extract_text() or "") for p in reader.pages[:3])
    return len(text.strip()) < 50


def _engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


def ocr_pdf(path: Path, engine=None) -> dict:
    """Return {"pages": [{"page": n, "width": w, "height": h, "lines": [...]}]}.

    Each line is {"text", "conf", "x0", "y0", "x1", "y1"} in original-image pixels.
    Cached by the SHA-256 of the file bytes.
    """
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    cache = OCR_CACHE / f"{sha}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    engine = engine or _engine()
    reader = pypdf.PdfReader(path)
    pages = []
    for pno, page in enumerate(reader.pages, start=1):
        imgs = page.images
        if not imgs:
            pages.append({"page": pno, "width": 0, "height": 0, "lines": []})
            continue
        img = cv2.imdecode(np.frombuffer(imgs[0].data, np.uint8), cv2.IMREAD_GRAYSCALE)
        h, w = img.shape
        big = cv2.resize(img, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_CUBIC)
        res, _ = engine(cv2.cvtColor(big, cv2.COLOR_GRAY2BGR))
        lines = []
        for box, text, conf in res or []:
            xs = [p[0] / SCALE for p in box]
            ys = [p[1] / SCALE for p in box]
            lines.append({"text": text, "conf": round(float(conf), 3),
                          "x0": round(min(xs), 1), "y0": round(min(ys), 1),
                          "x1": round(max(xs), 1), "y1": round(max(ys), 1)})
        pages.append({"page": pno, "width": w, "height": h, "lines": lines})
    out = {"path": str(path), "sha256": sha, "engine": f"rapidocr-onnxruntime scale={SCALE}", "pages": pages}
    OCR_CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def main(argv: list[str]) -> None:
    """Pre-warm the OCR cache for every image-only PDF in the corpus."""
    from ..paths import CORPUS
    engine = None
    for f in sorted(CORPUS.rglob("*.pdf")):
        if not needs_ocr(pypdf.PdfReader(f)):
            continue
        engine = engine or _engine()
        t = time.time()
        res = ocr_pdf(f, engine)
        n = sum(len(p["lines"]) for p in res["pages"])
        print(f"{time.time() - t:6.1f}s  {len(res['pages']):2d} pages {n:4d} lines  {f.relative_to(CORPUS)}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
