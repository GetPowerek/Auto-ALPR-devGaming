"""
Odczyt MODEL, TABLICE i LOKALIZACJA z ekranu (1920x1080).
Uruchomienie: python alpr_ocr.py [--out ŚCIEŻKA] albo przez alpr_service.py
Wyjście: MODEL|..., TABLICE|..., LOKALIZACJA|... (stdout lub plik UTF-8)
"""
from __future__ import annotations

import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import mss
import numpy as np
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

# Domyślne prostokąty (1920x1080, jak podałeś). Prawy dolny róg traktujemy jako INKLUSYWNIE.
REGIONS_1080P = {
    "model": (1455, 703, 1594, 730),
    "tablice": (1460, 811, 1594, 840),
    "lokalizacja": (424, 998, 677, 1048),
}


@dataclass(frozen=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left + 1

    @property
    def height(self) -> int:
        return self.bottom - self.top + 1

    def as_mss_dict(self, monitor_offset: tuple[int, int]) -> dict:
        ml, mt = monitor_offset
        return {
            "left": self.left + ml,
            "top": self.top + mt,
            "width": self.width,
            "height": self.height,
        }


def _box_from_tuple(t: tuple[int, int, int, int]) -> Box:
    return Box(left=t[0], top=t[1], right=t[2], bottom=t[3])


_engine: RapidOCR | None = None


def _get_engine() -> RapidOCR:
    global _engine
    if _engine is None:
        _engine = RapidOCR()
    return _engine


def grab_region_bgr(sct, box: Box) -> np.ndarray:
    mon = sct.monitors[1]
    offset = (mon["left"], mon["top"])
    region = box.as_mss_dict(offset)
    shot = np.array(sct.grab(region))
    return shot[:, :, :3]


def grab_boxes_bgr(sct, boxes: tuple[Box, ...]) -> tuple[np.ndarray, ...]:
    """Jeden zrzut obszaru obejmującego wszystkie prostokąty — szybciej niż osobne grab()."""
    mon = sct.monitors[1]
    ml, mt = mon["left"], mon["top"]
    min_l = min(b.left for b in boxes)
    min_t = min(b.top for b in boxes)
    max_r = max(b.right for b in boxes)
    max_b = max(b.bottom for b in boxes)
    w = max_r - min_l + 1
    h = max_b - min_t + 1
    region = {"left": min_l + ml, "top": min_t + mt, "width": w, "height": h}
    full = np.array(sct.grab(region))[:, :, :3]
    out: list[np.ndarray] = []
    for b in boxes:
        y0 = b.top - min_t
        x0 = b.left - min_l
        out.append(np.ascontiguousarray(full[y0 : y0 + b.height, x0 : x0 + b.width]))
    return tuple(out)


def warm_up() -> None:
    """Ładuje modele RapidOCR przy starcie (krótsza pierwsza reakcja na F11 w skrypcie trwale działającym)."""
    eng = _get_engine()
    dummy = np.zeros((32, 128, 3), dtype=np.uint8)
    try:
        eng(dummy)
    except Exception:
        pass


def ocr_region(img_bgr: np.ndarray) -> str:
    """Zwraca scalony tekst z jednego kadru (sortowanie linii wg góry-lewej)."""
    if img_bgr.size == 0:
        return ""
    pil = Image.fromarray(img_bgr[:, :, ::-1])  # BGR -> RGB
    w, h = pil.size
    if w < 200 or h < 40:
        pil = pil.resize((max(w * 2, 1), max(h * 2, 1)), Image.Resampling.LANCZOS)
        img_bgr = np.array(pil)[:, :, ::-1]

    engine = _get_engine()
    result, _ = engine(img_bgr)
    if not result:
        return ""

    def sort_key(item):
        box = item[0]
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        return (sum(ys) / len(ys), sum(xs) / len(xs))

    lines = sorted(result, key=sort_key)
    parts = [str(item[1]).strip() for item in lines if item[1]]
    return " ".join(parts).strip()


def _poly_center_y(poly: list) -> float:
    return sum(p[1] for p in poly) / len(poly)


def _poly_center_x(poly: list) -> float:
    return sum(p[0] for p in poly) / len(poly)


def ocr_region_multiline(img_bgr: np.ndarray, line_gap_px: float = 16.0) -> str:
    """
    Jak ocr_region, ale bloki o podobnym Y traktuje jako jedną linię,
    a linie HUD (np. ulica / dzielnica) łączy przecinkiem i spacją.
    """
    if img_bgr.size == 0:
        return ""
    pil = Image.fromarray(img_bgr[:, :, ::-1])
    w, h = pil.size
    if w < 200 or h < 40:
        pil = pil.resize((max(w * 2, 1), max(h * 2, 1)), Image.Resampling.LANCZOS)
        img_bgr = np.array(pil)[:, :, ::-1]

    engine = _get_engine()
    result, _ = engine(img_bgr)
    if not result:
        return ""

    items = [it for it in result if it[1]]
    items.sort(key=lambda it: _poly_center_y(it[0]))

    lines: list[list] = []
    for item in items:
        yc = _poly_center_y(item[0])
        if not lines:
            lines.append([item])
            continue
        ref_y = sum(_poly_center_y(x[0]) for x in lines[-1]) / len(lines[-1])
        if yc - ref_y > line_gap_px:
            lines.append([item])
        else:
            lines[-1].append(item)

    parts: list[str] = []
    for row in lines:
        row.sort(key=lambda it: _poly_center_x(it[0]))
        parts.append(" ".join(str(it[1]).strip() for it in row if it[1]))
    return ", ".join(p for p in parts if p).strip()


def normalize_model(raw: str) -> str:
    s = raw.upper()
    s = re.sub(r"[^A-Z0-9ĄĆĘŁŃÓŚŹŻ\s\-]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def normalize_tablice(raw: str) -> str:
    s = raw.upper()
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s


# Skróty (USA) → pełna forma. Dłuższe najpierw (np. PLZ przed PL).
_STREET_ABBREV: tuple[tuple[str, str], ...] = (
    ("BLVD", "Boulevard"),
    ("EXPY", "Expressway"),
    ("PKWY", "Parkway"),
    ("TUNL", "Tunnel"),
    ("XING", "Crossing"),
    ("ALY", "Alley"),
    ("AVE", "Avenue"),
    ("BRG", "Bridge"),
    ("CIR", "Circle"),
    ("FWY", "Freeway"),
    ("HLS", "Hills"),
    ("HWY", "Highway"),
    ("PLZ", "Plaza"),
    ("ROW", "Row"),
    ("TER", "Terrace"),
    ("TRL", "Trail"),
    ("VIS", "Vista"),
    ("WAY", "Way"),
    ("CT", "Court"),
    ("DR", "Drive"),
    ("LN", "Lane"),
    ("MT", "Mountain"),
    ("PL", "Place"),
    ("PT", "Point"),
    ("RD", "Road"),
    ("SQ", "Square"),
    ("ST", "Street"),
)


def expand_street_abbreviations(text: str) -> str:
    """Zamienia skróty typu ST, AVE na pełne nazwy (całe słowa, bez rozróżniania wielkości liter)."""
    s = text
    for abbr, full in _STREET_ABBREV:
        pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(abbr) + r"(?![A-Za-z0-9])", re.IGNORECASE)
        s = pat.sub(full, s)
    return re.sub(r"\s+", " ", s).strip()


def normalize_lokalizacja(raw: str) -> str:
    """
    Czyści tekst, zamienia „ / ” na „ a ”, rozwija skróty ulic (ST → Street itd.).
    Dwie linie z OCR (górna / dolna lokalizacja) powinny być już złączone przecinkiem.
    """
    s = re.sub(r"\s+", " ", raw.strip())
    s = re.sub(r"\s*/\s*", " a ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = expand_street_abbreviations(s)
    return re.sub(r"\s+", " ", s).strip()


def read_alpr() -> tuple[str, str, str]:
    """MODEL, TABLICE, LOKALIZACJA — jeden zrzut ekranu + równoległe OCR (1080p)."""
    model_box = _box_from_tuple(REGIONS_1080P["model"])
    tablice_box = _box_from_tuple(REGIONS_1080P["tablice"])
    lok_box = _box_from_tuple(REGIONS_1080P["lokalizacja"])
    with mss.MSS() as sct:
        img_m, img_t, img_l = grab_boxes_bgr(sct, (model_box, tablice_box, lok_box))
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_m = pool.submit(ocr_region, img_m)
        f_t = pool.submit(ocr_region, img_t)
        f_l = pool.submit(ocr_region_multiline, img_l)
        model_raw = f_m.result()
        tablice_raw = f_t.result()
        lok_raw = f_l.result()
    model = normalize_model(model_raw) or "?"
    tablice = normalize_tablice(tablice_raw) or "?"
    lokalizacja = normalize_lokalizacja(lok_raw) or "?"
    return model, tablice, lokalizacja


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", dest="out_path", default="", help="Zapis wyniku do pliku UTF-8 (zamiast stdout)")
    args = p.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    model, tablice, lokalizacja = read_alpr()

    lines = f"MODEL|{model}\nTABLICE|{tablice}\nLOKALIZACJA|{lokalizacja}\n"
    if args.out_path:
        Path(args.out_path).write_text(lines, encoding="utf-8")
    else:
        sys.stdout.write(lines)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
