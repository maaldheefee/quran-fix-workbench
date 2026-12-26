"""PDF downloader, ayah boundary indexer, and cached high-res cropper for Presidency Quran PDFs."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tempfile
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw

from .surah_meta import SURAH_META, get_surah

INDEX_VERSION = 1

# NaskhTraditionalMT-Bold CID/legacy digit mapping observed across Presidency PDFs
DIGIT_MAP: dict[str, str] = {
    "±": "0",
    "≤": "1",
    "≥": "2",
    "¥": "3",
    "µ": "4",
    "∂": "5",
    "∑": "6",
    "∏": "7",
    "π": "8",
    "∫": "9",
}
MARKER_RE = re.compile(r"©([^™]+)™")
DIGIT_RUN_RE = re.compile(r"[±≤≥¥µ∂∑∏π∫]+")
RANGE_SEPS = set("-–—−≠")


def _has_thaana(text: str) -> bool:
    return any("\u0780" <= ch <= "\u07bf" for ch in text)


def _reverse_thaana_runs(text: str) -> str:
    """Reverse contiguous Thaana runs (pdftotext -bbox-layout emits Faruma in visual LTR)."""
    if not _has_thaana(text):
        return ""
    out: list[str] = []
    buf: list[str] = []
    for ch in text:
        if "\u0780" <= ch <= "\u07b1":
            buf.append(ch)
        else:
            if buf:
                out.append("".join(reversed(buf)))
                buf.clear()
    if buf:
        out.append("".join(reversed(buf)))
    return "".join(out)


def _decode_digits(raw: str, reverse: bool = False) -> int | None:
    if not raw or any(ch not in DIGIT_MAP for ch in raw):
        return None
    s = "".join(DIGIT_MAP[ch] for ch in raw)
    if reverse:
        s = s[::-1]
    try:
        return int(s)
    except ValueError:
        return None


def _extract_mushaf_page(words: list[dict[str, Any]], prev_mushaf: int | None) -> int | None:
    """Extract Mushaf page number from top header (yMin < 55, centered)."""
    candidates: list[str] = []
    for w in words:
        if w["y0"] < 55.0 and 160.0 < w["x0"] < 330.0:
            t = w["text"].strip()
            m = DIGIT_RUN_RE.fullmatch(t)
            if m:
                candidates.append(m.group(0))
    if not candidates:
        return None
    raw = "".join(candidates)
    fwd = _decode_digits(raw, reverse=False)
    rev = _decode_digits(raw, reverse=True)
    if fwd is None and rev is None:
        return None
    if fwd == rev:
        return fwd
    # Use previous Mushaf page continuity when available (Arabic-Indic headers can appear reversed)
    if prev_mushaf is not None:
        expected = prev_mushaf + 1
        if rev == expected:
            return rev
        if fwd == expected:
            return fwd
        if fwd is not None and rev is not None:
            return rev if abs(rev - expected) <= abs(fwd - expected) else fwd
    # pdftotext -bbox-layout emits centered Mushaf page header digits in logical LTR order
    return fwd if fwd is not None else rev


def _parse_marker_token(text: str) -> list[int] | None:
    """Decode ©...™ marker into sorted ayah numbers list, or None if not a valid marker."""
    m = MARKER_RE.search(text)
    if not m:
        return None
    inner = m.group(1)
    parts = DIGIT_RUN_RE.findall(inner)
    if not parts:
        return None
    nums: list[int] = []
    for p in parts:
        val = _decode_digits(p, reverse=False)
        if val is not None and val > 0:
            nums.append(val)
    if not nums:
        return None
    seps = set(DIGIT_RUN_RE.sub("", inner))
    if len(nums) >= 2 and (seps & RANGE_SEPS):
        lo, hi = min(nums), max(nums)
        if 1 <= hi - lo <= 20:
            return list(range(lo, hi + 1))
    return sorted(set(nums))


def _cluster_words_into_lines(
    words: list[dict[str, Any]], y_tolerance: float, kind: str, page: int
) -> list[dict[str, Any]]:
    """Cluster same-kind words into horizontal visual lines."""
    if not words:
        return []
    ordered = sorted(words, key=lambda w: ((w["y0"] + w["y1"]) / 2.0, w["x0"]))
    lines: list[dict[str, Any]] = []
    for w in ordered:
        yc = (w["y0"] + w["y1"]) / 2.0
        placed = False
        for line in lines:
            if abs(yc - line["yc"]) < y_tolerance:
                line["words"].append(w)
                line["y0"] = min(line["y0"], w["y0"])
                line["y1"] = max(line["y1"], w["y1"])
                line["x0"] = min(line["x0"], w["x0"])
                line["x1"] = max(line["x1"], w["x1"])
                line["yc"] = (line["y0"] + line["y1"]) / 2.0
                placed = True
                break
        if not placed:
            lines.append(
                {
                    "page": page,
                    "kind": kind,
                    "y0": w["y0"],
                    "y1": w["y1"],
                    "x0": w["x0"],
                    "x1": w["x1"],
                    "yc": yc,
                    "words": [w],
                }
            )
    lines.sort(key=lambda ln: ln["y0"])
    for ln in lines:
        if kind == "TRANS":
            # Logical RTL order
            ln["words"].sort(key=lambda w: -w["x1"])
        else:
            ln["words"].sort(key=lambda w: w["x0"])
    return lines


def _group_lines_into_slices(
    lines: list[dict[str, Any]], page_dims: dict[int, tuple[float, float]]
) -> list[dict[str, Any]]:
    """Group consecutive lines by page into horizontal full-frame bounding slices."""
    by_page: dict[int, list[dict[str, Any]]] = {}
    for ln in lines:
        by_page.setdefault(ln["page"], []).append(ln)
    slices: list[dict[str, Any]] = []
    for pg in sorted(by_page):
        pw, _ph = page_dims[pg]
        plines = by_page[pg]
        y0 = min(ln["y0"] for ln in plines)
        y1 = max(ln["y1"] for ln in plines)
        slices.append(
            {
                "page": pg,
                "x0": 48.0,
                "y0": round(y0, 2),
                "x1": round(pw - 48.0, 2),
                "y1": round(y1, 2),
            }
        )
    return slices


def _serialize_thaana_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for ln in lines:
        if ln["kind"] != "TRANS":
            continue
        words_out: list[dict[str, Any]] = []
        for w in ln["words"]:
            t = w["text"]
            if "©" in t and "™" in t:
                continue
            th = _reverse_thaana_runs(t)
            if th:
                words_out.append(
                    {
                        "x0": round(w["x0"], 2),
                        "y0": round(w["y0"], 2),
                        "x1": round(w["x1"], 2),
                        "y1": round(w["y1"], 2),
                        "thaana": th,
                    }
                )
        if words_out:
            serialized.append(
                {
                    "page": ln["page"],
                    "y0": round(ln["y0"], 2),
                    "y1": round(ln["y1"], 2),
                    "words": words_out,
                }
            )
    return serialized


def _merge_page_slices(
    arabic_slices: list[dict[str, Any]], dhivehi_slices: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Combine Arabic and Dhivehi slices per page for 'both' display mode."""
    by_page: dict[int, dict[str, Any]] = {}
    for s in arabic_slices + dhivehi_slices:
        pg = s["page"]
        if pg not in by_page:
            by_page[pg] = dict(s)
        else:
            cur = by_page[pg]
            cur["x0"] = min(cur["x0"], s["x0"])
            cur["y0"] = min(cur["y0"], s["y0"])
            cur["x1"] = max(cur["x1"], s["x1"])
            cur["y1"] = max(cur["y1"], s["y1"])
    return [by_page[pg] for pg in sorted(by_page)]


PAD_PRESETS: dict[str, tuple[float, float]] = {
    "tight": (3.0, 4.0),
    "normal": (10.0, 12.0),
    "generous": (22.0, 24.0),
}


class PDFIndexer:
    """Downloads, caches, indexes, renders, and crops Presidency Quran PDFs."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.pdf_dir = self.cache_dir / "pdfs"
        self.index_dir = self.cache_dir / "index"
        self.render_dir = self.cache_dir / "renders"
        for d in (self.pdf_dir, self.index_dir, self.render_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._meta_lock = threading.Lock()
        self._download_locks: dict[int, threading.RLock] = {}
        self._index_locks: dict[int, threading.RLock] = {}
        self._render_locks: dict[tuple[int, int, int], threading.RLock] = {}
        self._index_mem: dict[int, dict[str, Any]] = {}

    def _get_download_lock(self, surah: int) -> threading.RLock:
        with self._meta_lock:
            return self._download_locks.setdefault(surah, threading.RLock())

    def _get_index_lock(self, surah: int) -> threading.RLock:
        with self._meta_lock:
            return self._index_locks.setdefault(surah, threading.RLock())

    def _get_render_lock(self, key: tuple[int, int, int]) -> threading.RLock:
        with self._meta_lock:
            return self._render_locks.setdefault(key, threading.RLock())

    def pdf_path(self, surah: int) -> Path:
        get_surah(surah)
        return self.pdf_dir / f"sura_{surah}.pdf"

    def is_cached(self, surah: int) -> bool:
        p = self.pdf_path(surah)
        return p.exists() and p.stat().st_size > 1000

    def get_cache_status(self) -> dict[str, Any]:
        cached = [s for s in sorted(SURAH_META) if self.is_cached(s)]
        return {
            "cached_surahs": cached,
            "cached_count": len(cached),
            "total_surahs": len(SURAH_META),
        }

    def get_pdf_path(self, surah: int) -> Path:
        meta = get_surah(surah)
        path = self.pdf_path(surah)
        if path.exists() and path.stat().st_size > 1000:
            return path
        lock = self._get_download_lock(surah)
        with lock:
            if path.exists() and path.stat().st_size > 1000:
                return path
            url = meta["pdf_url"]
            resp = requests.get(url, stream=True, timeout=(10, 30))
            resp.raise_for_status()
            fd, tmp_name = tempfile.mkstemp(prefix=f"sura_{surah}_", suffix=".tmp", dir=self.pdf_dir)
            tmp_path = Path(tmp_name)
            try:
                first_chunk = True
                with os.fdopen(fd, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        if first_chunk:
                            if not chunk.startswith(b"%PDF"):
                                raise ValueError(f"Downloaded file for surah {surah} is not a valid PDF")
                            first_chunk = False
                        fh.write(chunk)
                os.replace(tmp_path, path)
            except Exception:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
                raise
        return path

    def _index_path(self, surah: int) -> Path:
        return self.index_dir / f"sura_{surah}_v{INDEX_VERSION}.json"

    def get_index(self, surah: int, rebuild: bool = False) -> dict[str, Any]:
        get_surah(surah)
        if not rebuild and surah in self._index_mem:
            return self._index_mem[surah]
        ipath = self._index_path(surah)
        lock = self._get_index_lock(surah)
        with lock:
            if not rebuild and ipath.exists():
                data = json.loads(ipath.read_text(encoding="utf-8"))
                self._index_mem[surah] = data
                return data
            pdf_file = self.get_pdf_path(surah)
            data = self._build_index(surah, pdf_file)
            tmp_path = ipath.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, ipath)
            self._index_mem[surah] = data
            return data

    def _build_index(self, surah: int, pdf_file: Path) -> dict[str, Any]:
        expected_count = get_surah(surah)["ayah_count"]
        xml_out = subprocess.check_output(
            ["pdftotext", "-bbox-layout", str(pdf_file), "-"],
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        xml_clean = re.sub(r' xmlns="[^"]+"', "", xml_out)
        root = ET.fromstring(xml_clean)
        pages_el = root.findall(".//page")
        total_pages = len(pages_el)

        page_dims: dict[int, tuple[float, float]] = {}
        page_mushaf: dict[int, int | None] = {}
        all_lines: list[dict[str, Any]] = []
        raw_marker_candidates: list[dict[str, Any]] = []
        prev_mushaf: int | None = None

        for pi, page_el in enumerate(pages_el, 1):
            pw = float(page_el.attrib["width"])
            ph = float(page_el.attrib["height"])
            page_dims[pi] = (pw, ph)

            all_page_words: list[dict[str, Any]] = []
            arabic_words: list[dict[str, Any]] = []
            trans_words: list[dict[str, Any]] = []

            for w_el in page_el.findall(".//word"):
                text = w_el.text or ""
                if not text.strip():
                    continue
                x0 = float(w_el.attrib["xMin"])
                y0 = float(w_el.attrib["yMin"])
                x1 = float(w_el.attrib["xMax"])
                y1 = float(w_el.attrib["yMax"])
                w = {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "text": text}
                all_page_words.append(w)

                # Filter header/footer outside content frame using yMin (Mushaf page # extends past yMax=62)
                if y0 < 60.0 or y0 > ph - 45.0:
                    continue

                h = y1 - y0
                is_arabic = (
                    "\ufffd" in text
                    and h > 24.0
                    and not _has_thaana(text)
                    and "©" not in text
                    and "™" not in text
                )
                if is_arabic:
                    arabic_words.append(w)
                else:
                    trans_words.append(w)

            mushaf = _extract_mushaf_page(all_page_words, prev_mushaf)
            page_mushaf[pi] = mushaf
            if mushaf is not None:
                prev_mushaf = mushaf

            ar_lines = _cluster_words_into_lines(arabic_words, y_tolerance=10.0, kind="ARABIC", page=pi)
            tr_lines = _cluster_words_into_lines(trans_words, y_tolerance=8.0, kind="TRANS", page=pi)

            # Filter out clipped/off-frame phantom HQPB layers and tiny inline Arabic words embedded in Dhivehi lines
            filtered_ar_lines: list[dict[str, Any]] = []
            for aln in ar_lines:
                ovl_any_tr = any(abs(tln["yc"] - aln["yc"]) < 12.0 for tln in tr_lines)
                ovl_non_marker_tr = any(
                    abs(tln["yc"] - aln["yc"]) < 12.0
                    and not any("©" in w["text"] and "™" in w["text"] for w in tln["words"])
                    for tln in tr_lines
                )
                left_clipped_stub = aln["x0"] < 45.0 and aln["x1"] < 340.0
                left_clipped_ovl = aln["x0"] < 45.0 and ovl_non_marker_tr
                right_clipped_ovl = aln["x1"] > pw - 40.0 and ovl_any_tr
                tiny_inline = (aln["x1"] - aln["x0"]) < 45.0 and ovl_any_tr
                if left_clipped_stub or left_clipped_ovl or right_clipped_ovl or tiny_inline:
                    continue
                filtered_ar_lines.append(aln)
            ar_lines = filtered_ar_lines

            # Identify ayah markers on TRANS lines
            for ln in tr_lines:
                ln["markers"] = []
                for w in ln["words"]:
                    if "©" not in w["text"] or "™" not in w["text"]:
                        continue
                    is_title_box = (pi == 1 and w["x1"] < 350.0 and w["y0"] < 200.0) or (
                        surah == 1 and pi == 2 and w["y0"] < 180.0
                    )
                    if is_title_box:
                        continue
                    if surah > 1 and w["x1"] <= 360.0:
                        continue
                    nums = _parse_marker_token(w["text"])
                    if not nums:
                        continue
                    # Ignore out-of-range numbers (e.g. stray references)
                    if any(n > expected_count for n in nums):
                        continue
                    entry = {"nums": nums, "word": w, "page": pi, "y0": w["y0"], "y1": w["y1"]}
                    ln["markers"].append(entry)
                    raw_marker_candidates.append(entry)

            merged_page_lines = ar_lines + tr_lines
            merged_page_lines.sort(key=lambda ln: (round(ln["y0"], 1), 0 if ln["kind"] == "ARABIC" else 1))
            all_lines.extend(merged_page_lines)

        ayahs: dict[str, dict[str, Any]] = {}
        if surah == 1:
            ayahs = self._segment_surah_1(all_lines, page_dims, page_mushaf, expected_count)
        else:
            ayahs = self._segment_standard_surah(all_lines, page_dims, page_mushaf, expected_count)

        # Ensure every ayah 1..expected_count exists via graceful interpolation if ever needed
        interpolated_count = self._interpolate_missing_ayahs(ayahs, page_dims, page_mushaf, expected_count)

        return {
            "version": INDEX_VERSION,
            "surah": surah,
            "expected_ayahs": expected_count,
            "total_pages": total_pages,
            "page_dims": {str(k): [round(v[0], 2), round(v[1], 2)] for k, v in page_dims.items()},
            "page_mushaf": {str(k): v for k, v in page_mushaf.items()},
            "interpolated_count": interpolated_count,
            "ayahs": ayahs,
        }

    def _segment_surah_1(
        self,
        all_lines: list[dict[str, Any]],
        page_dims: dict[int, tuple[float, float]],
        page_mushaf: dict[int, int | None],
        expected_count: int,
    ) -> dict[str, dict[str, Any]]:
        """Special inline layout for Surah 1: page 1 Arabic, page 2 continuous Dhivehi paragraph."""
        p1_lines = [ln for ln in all_lines if ln["page"] == 1 and ln["y0"] > 185.0]
        p2_trans = [ln for ln in all_lines if ln["page"] == 2 and ln["kind"] == "TRANS" and ln["y0"] >= 180.0]

        arabic_slices = _group_lines_into_slices(p1_lines, page_dims) if p1_lines else [
            {"page": 1, "x0": 48.0, "y0": 210.0, "x1": round(page_dims[1][0] - 48.0, 2), "y1": 555.0}
        ]
        # Collect inline markers on page 2 sorted by ayah number
        marker_by_ayah: dict[int, dict[str, Any]] = {}
        for ln in p2_trans:
            for m in ln.get("markers", []):
                for n in m["nums"]:
                    if 1 <= n <= expected_count and n not in marker_by_ayah:
                        marker_by_ayah[n] = m

        p2_max_y = max((ln["y1"] for ln in p2_trans), default=520.0)
        ayahs: dict[str, dict[str, Any]] = {}
        for k in range(1, expected_count + 1):
            mk = marker_by_ayah.get(k)
            if not mk:
                continue
            y0 = max(180.0, mk["y0"] - 4.0)
            nxt = marker_by_ayah.get(k + 1)
            if nxt:
                y1 = max(mk["y1"] + 4.0, nxt["y1"] + 4.0)
            else:
                y1 = p2_max_y + 6.0
            dh_lines = [ln for ln in p2_trans if ln["y1"] >= y0 and ln["y0"] <= y1]
            pw, _ph = page_dims[2]
            dh_slice = {
                "page": 2,
                "x0": 48.0,
                "y0": round(y0, 2),
                "x1": round(pw - 48.0, 2),
                "y1": round(y1, 2),
            }
            both_slices = arabic_slices + [dh_slice]
            pages = sorted({s["page"] for s in both_slices})
            mushaf_pages = [page_mushaf.get(p) for p in pages]
            w = mk["word"]
            ayahs[str(k)] = {
                "ayah": k,
                "combined_ayahs": [k],
                "interpolated": False,
                "pages": [2],
                "both_pages": pages,
                "mushaf_pages": [page_mushaf.get(2)],
                "dhivehi_slices": [dh_slice],
                "arabic_slices": arabic_slices,
                "both_slices": both_slices,
                "marker_box": {
                    "page": 2,
                    "x0": round(w["x0"], 2),
                    "y0": round(w["y0"], 2),
                    "x1": round(w["x1"], 2),
                    "y1": round(w["y1"], 2),
                },
                "thaana_lines": _serialize_thaana_lines(dh_lines),
            }
        return ayahs

    def _segment_standard_surah(
        self,
        all_lines: list[dict[str, Any]],
        page_dims: dict[int, tuple[float, float]],
        page_mushaf: dict[int, int | None],
        expected_count: int,
    ) -> dict[str, dict[str, Any]]:
        marker_blocks: list[tuple[int, list[int], dict[str, Any]]] = []
        for idx, ln in enumerate(all_lines):
            for m in ln.get("markers", []):
                nums = m["nums"]
                if nums and all(1 <= n <= expected_count for n in nums):
                    marker_blocks.append((idx, nums, m["word"]))

        # Deduplicate standalone vs combined if a standalone marker already covers a number
        standalone_nums = {nums[0] for _idx, nums, _w in marker_blocks if len(nums) == 1}
        filtered_blocks: list[tuple[int, list[int], dict[str, Any]]] = []
        for idx, nums, w in marker_blocks:
            if len(nums) > 1:
                kept = [n for n in nums if n not in standalone_nums]
                if not kept:
                    continue
                nums = kept
            filtered_blocks.append((idx, nums, w))

        # Keep first valid chronological occurrence for each ayah number
        seen_ayahs: set[int] = set()
        unique_blocks: list[tuple[int, list[int], dict[str, Any]]] = []
        for idx, nums, w in filtered_blocks:
            fresh = [n for n in nums if n not in seen_ayahs]
            if not fresh:
                continue
            seen_ayahs.update(fresh)
            unique_blocks.append((idx, sorted(fresh), w))

        ayahs: dict[str, dict[str, Any]] = {}
        for bi, (idx, nums, w) in enumerate(unique_blocks):
            next_idx = unique_blocks[bi + 1][0] if bi + 1 < len(unique_blocks) else len(all_lines)
            dh_lines: list[dict[str, Any]] = []
            for j in range(idx, next_idx):
                ln = all_lines[j]
                if j > idx and ln["kind"] == "ARABIC":
                    break
                if ln["kind"] == "TRANS":
                    dh_lines.append(ln)
            if not dh_lines:
                dh_lines = [all_lines[idx]]

            ar_lines: list[dict[str, Any]] = []
            j = idx - 1
            while j >= 0 and all_lines[j]["kind"] == "ARABIC":
                ar_lines.append(all_lines[j])
                j -= 1
            ar_lines.reverse()

            dh_slices = _group_lines_into_slices(dh_lines, page_dims)
            ar_slices = _group_lines_into_slices(ar_lines, page_dims)
            both_slices = _merge_page_slices(ar_slices, dh_slices)
            dh_pages = sorted({s["page"] for s in dh_slices})
            both_pages = sorted({s["page"] for s in both_slices})
            thaana_lines = _serialize_thaana_lines(dh_lines)
            marker_box = {
                "page": all_lines[idx]["page"],
                "x0": round(w["x0"], 2),
                "y0": round(w["y0"], 2),
                "x1": round(w["x1"], 2),
                "y1": round(w["y1"], 2),
            }

            for n in nums:
                ayahs[str(n)] = {
                    "ayah": n,
                    "combined_ayahs": nums,
                    "interpolated": False,
                    "pages": dh_pages,
                    "both_pages": both_pages,
                    "mushaf_pages": [page_mushaf.get(p) for p in dh_pages],
                    "dhivehi_slices": dh_slices,
                    "arabic_slices": ar_slices,
                    "both_slices": both_slices,
                    "marker_box": marker_box,
                    "thaana_lines": thaana_lines,
                }
        return ayahs

    def _interpolate_missing_ayahs(
        self,
        ayahs: dict[str, dict[str, Any]],
        page_dims: dict[int, tuple[float, float]],
        page_mushaf: dict[int, int | None],
        expected_count: int,
    ) -> int:
        missing = [k for k in range(1, expected_count + 1) if str(k) not in ayahs]
        if not missing:
            return 0
        total_pages = len(page_dims)
        for k in missing:
            prev_k = next((i for i in range(k - 1, 0, -1) if str(i) in ayahs and not ayahs[str(i)]["interpolated"]), None)
            next_k = next((i for i in range(k + 1, expected_count + 1) if str(i) in ayahs and not ayahs[str(i)]["interpolated"]), None)
            if prev_k is not None:
                ps = ayahs[str(prev_k)]["dhivehi_slices"][-1]
                start_page, start_y = ps["page"], ps["y1"] + 6.0
            else:
                start_page, start_y = 1, 70.0
            if next_k is not None:
                ns = ayahs[str(next_k)]["dhivehi_slices"][0]
                end_page, end_y = ns["page"], ns["y0"] - 6.0
            else:
                end_page, end_y = total_pages, page_dims[total_pages][1] - 50.0

            slices: list[dict[str, Any]] = []
            for p in range(start_page, end_page + 1):
                pw, ph = page_dims[p]
                y0 = start_y if p == start_page else 65.0
                y1 = end_y if p == end_page else ph - 50.0
                if y1 <= y0:
                    y0 = max(62.0, min(y0, ph - 90.0))
                    y1 = min(ph - 45.0, y0 + 80.0)
                slices.append({"page": p, "x0": 48.0, "y0": round(y0, 2), "x1": round(pw - 48.0, 2), "y1": round(y1, 2)})

            pages = sorted({s["page"] for s in slices})
            ayahs[str(k)] = {
                "ayah": k,
                "combined_ayahs": [k],
                "interpolated": True,
                "pages": pages,
                "both_pages": pages,
                "mushaf_pages": [page_mushaf.get(p) for p in pages],
                "dhivehi_slices": slices,
                "arabic_slices": [],
                "both_slices": slices,
                "marker_box": None,
                "thaana_lines": [],
            }
        return len(missing)

    def render_page_png(self, surah: int, page: int, dpi: int = 220) -> Path:
        dpi = max(96, min(360, int(dpi)))
        idx = self.get_index(surah)
        if page < 1 or page > idx["total_pages"]:
            raise ValueError(f"Page {page} out of range for surah {surah} (1..{idx['total_pages']})")
        out_path = self.render_dir / f"sura_{surah}_p{page}_r{dpi}.png"
        if out_path.exists() and out_path.stat().st_size > 1000:
            return out_path
        lock = self._get_render_lock((surah, page, dpi))
        with lock:
            if out_path.exists() and out_path.stat().st_size > 1000:
                return out_path
            pdf_file = self.get_pdf_path(surah)
            with tempfile.TemporaryDirectory(dir=self.render_dir) as tmpdir:
                prefix = Path(tmpdir) / "page"
                subprocess.run(
                    [
                        "pdftoppm",
                        "-png",
                        "-r",
                        str(dpi),
                        "-f",
                        str(page),
                        "-l",
                        str(page),
                        "-singlefile",
                        str(pdf_file),
                        str(prefix),
                    ],
                    check=True,
                )
                generated = Path(f"{prefix}.png")
                if not generated.exists():
                    raise RuntimeError(f"pdftoppm failed to render surah {surah} page {page}")
                os.replace(generated, out_path)
        return out_path

    def crop_slice_bytes(
        self,
        surah: int,
        page: int,
        y0_pt: float,
        y1_pt: float,
        x0_pt: float = 48.0,
        x1_pt: float | None = None,
        dpi: int = 220,
        pad_top: float = 10.0,
        pad_bot: float = 12.0,
        highlight_boxes: list[dict[str, Any]] | None = None,
    ) -> bytes:
        idx = self.get_index(surah)
        pw, ph = idx["page_dims"][str(page)]
        if x1_pt is None:
            x1_pt = pw - 48.0
        png_path = self.render_page_png(surah, page, dpi=dpi)
        scale = dpi / 72.0

        cy0_pt = max(60.0, y0_pt - pad_top)
        cy1_pt = min(ph - 44.0, y1_pt + pad_bot)
        cx0_pt = max(36.0, x0_pt)
        cx1_pt = min(pw - 36.0, x1_pt)

        with Image.open(png_path) as im:
            w_px, h_px = im.size
            box = (
                max(0, int(round(cx0_pt * scale))),
                max(0, int(round(cy0_pt * scale))),
                min(w_px, int(round(cx1_pt * scale))),
                min(h_px, int(round(cy1_pt * scale))),
            )
            if box[2] <= box[0] or box[3] <= box[1]:
                raise ValueError("Invalid crop box dimensions")
            cropped = im.crop(box).convert("RGBA")

            if highlight_boxes:
                overlay = Image.new("RGBA", cropped.size, (0, 0, 0, 0))
                draw = ImageDraw.Draw(overlay)
                for hb in highlight_boxes:
                    if hb.get("page") not in (None, page):
                        continue
                    hx0 = int(round((hb["x0"] - cx0_pt) * scale))
                    hy0 = int(round((hb["y0"] - cy0_pt) * scale))
                    hx1 = int(round((hb["x1"] - cx0_pt) * scale))
                    hy1 = int(round((hb["y1"] - cy0_pt) * scale))
                    hx0 = max(0, min(cropped.width, hx0))
                    hx1 = max(0, min(cropped.width, hx1))
                    hy0 = max(0, min(cropped.height, hy0))
                    hy1 = max(0, min(cropped.height, hy1))
                    if hx1 > hx0 and hy1 > hy0:
                        fill = hb.get("fill", (245, 158, 11, 44))
                        outline = hb.get("outline", (217, 119, 6, 150))
                        draw.rectangle([hx0, hy0, hx1, hy1], fill=fill, outline=outline, width=2)
                cropped = Image.alpha_composite(cropped, overlay)

            out = io.BytesIO()
            cropped.convert("RGB").save(out, format="PNG", optimize=False)
            return out.getvalue()

    def render_full_page_bytes(
        self, surah: int, page: int, dpi: int = 180, highlight_ayah: int | None = None
    ) -> bytes:
        png_path = self.render_page_png(surah, page, dpi=dpi)
        if highlight_ayah is None:
            return png_path.read_bytes()
        idx = self.get_index(surah)
        entry = idx["ayahs"].get(str(highlight_ayah))
        if not entry:
            return png_path.read_bytes()
        scale = dpi / 72.0
        boxes = [s for s in entry["dhivehi_slices"] if s["page"] == page]
        if not boxes:
            return png_path.read_bytes()
        with Image.open(png_path) as im:
            base = im.convert("RGBA")
            overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            for b in boxes:
                rect = [
                    max(0, int(round((b["x0"] - 4) * scale))),
                    max(0, int(round((b["y0"] - 3) * scale))),
                    min(base.width, int(round((b["x1"] + 4) * scale))),
                    min(base.height, int(round((b["y1"] + 4) * scale))),
                ]
                draw.rectangle(rect, fill=(245, 158, 11, 38), outline=(180, 83, 9, 140), width=2)
            composed = Image.alpha_composite(base, overlay)
            out = io.BytesIO()
            composed.convert("RGB").save(out, format="PNG")
            return out.getvalue()

    def get_page_layout(self, surah: int, page: int) -> dict[str, Any]:
        idx = self.get_index(surah)
        if page < 1 or page > idx["total_pages"]:
            raise ValueError(f"Page {page} out of range for surah {surah}")
        pw, ph = idx["page_dims"][str(page)]
        seen_blocks: set[tuple[int, ...]] = set()
        blocks: list[dict[str, Any]] = []
        for a_str, entry in sorted(idx["ayahs"].items(), key=lambda kv: int(kv[0])):
            if page not in entry["both_pages"]:
                continue
            combo = tuple(entry["combined_ayahs"])
            if combo in seen_blocks:
                continue
            seen_blocks.add(combo)
            dh_boxes = [
                {
                    "x0": round(s["x0"] / pw, 5),
                    "y0": round(s["y0"] / ph, 5),
                    "x1": round(s["x1"] / pw, 5),
                    "y1": round(s["y1"] / ph, 5),
                }
                for s in entry["dhivehi_slices"]
                if s["page"] == page
            ]
            ar_boxes = [
                {
                    "x0": round(s["x0"] / pw, 5),
                    "y0": round(s["y0"] / ph, 5),
                    "x1": round(s["x1"] / pw, 5),
                    "y1": round(s["y1"] / ph, 5),
                }
                for s in entry["arabic_slices"]
                if s["page"] == page
            ]
            blocks.append(
                {
                    "ayah": entry["ayah"],
                    "combined_ayahs": entry["combined_ayahs"],
                    "dhivehi_boxes": dh_boxes,
                    "arabic_boxes": ar_boxes,
                }
            )
        return {
            "surah": surah,
            "page": page,
            "total_pages": idx["total_pages"],
            "mushaf_page": idx["page_mushaf"].get(str(page)),
            "width_pt": pw,
            "height_pt": ph,
            "ayah_blocks": blocks,
        }
