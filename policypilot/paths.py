from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CORPUS = DATA / "corpus"
REGISTRY = DATA / "registry" / "dms_export.csv"
STORE = ROOT / "store"
OCR_CACHE = STORE / "ocr_cache"
