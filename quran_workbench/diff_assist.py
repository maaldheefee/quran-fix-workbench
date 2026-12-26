"""Thaana consonant-anchored suspect diff assistant and live word-level diff."""

from __future__ import annotations

import difflib
import re
from typing import Any

# Thaana Unicode blocks:
# Consonants: U+0780..U+07A5 (+ U+07B1 Naa)
# Fili (vowel diacritics & sukun): U+07A6..U+07B0
def _is_thaana_consonant(ch: str) -> bool:
    return ("\u0780" <= ch <= "\u07a5") or ch == "\u07b1"


def _is_thaana_fili(ch: str) -> bool:
    return "\u07a6" <= ch <= "\u07b0"


def _is_thaana(ch: str) -> bool:
    return "\u0780" <= ch <= "\u07b1"


def _is_arabic(ch: str) -> bool:
    return (
        "\u0600" <= ch <= "\u06ff"
        or "\u0750" <= ch <= "\u077f"
        or "\u08a0" <= ch <= "\u08ff"
        or "\ufb50" <= ch <= "\ufdff"
        or "\ufe70" <= ch <= "\ufeff"
    )


_TOKEN_RE = re.compile(r"\s+|[^\s]+")


def _extract_skeleton(text: str) -> tuple[str, list[str]]:
    """Return (consonant_skeleton, sorted_fili_per_consonant)."""
    cons: list[str] = []
    fili: list[str] = []
    for ch in text:
        if _is_thaana_consonant(ch):
            cons.append(ch)
            fili.append("")
        elif _is_thaana_fili(ch) and fili:
            fili[-1] += ch
    fili_norm = ["".join(sorted(f)) for f in fili]
    return "".join(cons), fili_norm


def _reconstruct_pdf_skeleton(
    thaana_lines: list[dict[str, Any]],
) -> tuple[str, list[str], list[dict[str, Any]]]:
    """Build consonant skeleton and line coordinate map from serialized PDF thaana_lines."""
    cons: list[str] = []
    fili: list[str] = []
    coords: list[dict[str, Any]] = []
    for ln in thaana_lines:
        page = ln["page"]
        ly0 = ln["y0"]
        ly1 = ln["y1"]
        for w in ln.get("words", []):
            th = w.get("thaana", "")
            for ch in th:
                if _is_thaana_consonant(ch):
                    cons.append(ch)
                    fili.append("")
                    coords.append(
                        {
                            "page": page,
                            "y0": ly0,
                            "y1": ly1,
                            "x0": w["x0"],
                            "x1": w["x1"],
                        }
                    )
                elif _is_thaana_fili(ch) and fili:
                    fili[-1] += ch
    fili_norm = ["".join(sorted(f)) for f in fili]
    return "".join(cons), fili_norm, coords


def analyze_thaana_diff(
    master_text: str, thaana_lines: list[dict[str, Any]]
) -> dict[str, Any]:
    """Compare master_dv Thaana skeleton against extracted PDF Faruma Thaana.

    Embedded Arabic words are encoded with legacy glyphs in the PDF, so they are
    tagged as 'arabic' rather than diffed — always verify against the PDF crop image.
    """
    if not thaana_lines:
        return {
            "available": False,
            "similarity": 1.0,
            "diff_count": 0,
            "has_differences": False,
            "summary": "No extractable Thaana text layer for this block — inspect PDF image directly.",
            "master_tokens": [{"text": master_text, "kind": "equal"}],
            "pdf_diff_lines": [],
            "opcodes_preview": [],
        }

    # Build master skeleton + char->token index mapping
    raw_parts = _TOKEN_RE.findall(master_text)
    mst_cons_list: list[str] = []
    mst_fili_list: list[str] = []
    mst_tok_idx: list[int] = []
    token_kinds: list[str] = []

    for ti, part in enumerate(raw_parts):
        if part.isspace():
            token_kinds.append("space")
            continue
        has_ar = any(_is_arabic(c) for c in part)
        has_th = any(_is_thaana(c) for c in part)
        if has_ar and not has_th:
            token_kinds.append("arabic")
            continue
        if not has_th:
            token_kinds.append("punct")
            continue
        token_kinds.append("equal")
        for ch in part:
            if _is_thaana_consonant(ch):
                mst_cons_list.append(ch)
                mst_fili_list.append("")
                mst_tok_idx.append(ti)
            elif _is_thaana_fili(ch) and mst_fili_list:
                mst_fili_list[-1] += ch

    mst_cons = "".join(mst_cons_list)
    mst_fili = ["".join(sorted(f)) for f in mst_fili_list]

    pdf_cons, pdf_fili, pdf_coords = _reconstruct_pdf_skeleton(thaana_lines)
    sm = difflib.SequenceMatcher(None, mst_cons, pdf_cons, autojunk=False)
    similarity = round(sm.ratio(), 4)

    diff_token_indices: set[int] = set()
    diff_line_keys: dict[tuple[int, float, float], dict[str, Any]] = {}
    opcodes_preview: list[dict[str, str]] = []
    diff_count = 0

    def _mark_pdf_lines(j1: int, j2: int) -> None:
        lo = max(0, min(j1, len(pdf_coords) - 1)) if pdf_coords else 0
        hi = max(lo + 1, min(j2, len(pdf_coords))) if pdf_coords else 0
        for idx in range(lo, hi):
            c = pdf_coords[idx]
            key = (c["page"], c["y0"], c["y1"])
            if key not in diff_line_keys:
                diff_line_keys[key] = {"page": c["page"], "y0": c["y0"], "y1": c["y1"]}

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        diff_count += 1
        for ci in range(i1, i2):
            diff_token_indices.add(mst_tok_idx[ci])
        if j1 == j2 and i1 < i2 and pdf_coords:
            _mark_pdf_lines(max(0, j1 - 1), min(len(pdf_coords), j1 + 1))
        else:
            _mark_pdf_lines(j1, j2)
        if len(opcodes_preview) < 12:
            # Show small readable snippet from master token context
            opcodes_preview.append(
                {
                    "tag": tag,
                    "master": mst_cons[i1:i2],
                    "pdf": pdf_cons[j1:j2],
                }
            )

    # Secondary pass: check major vowel/fili differences only when consonant lengths agree closely
    vowel_diffs = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            continue
        for k in range(i2 - i1):
            mf = mst_fili[i1 + k]
            pf = pdf_fili[j1 + k]
            if mf and pf and mf != pf:
                # Ignore single adjacent vowel swaps that sometimes occur during PDF extraction
                prev_ok = (k > 0 and pdf_fili[j1 + k - 1] == mf)
                next_ok = (k + 1 < (i2 - i1) and pdf_fili[j1 + k + 1] == mf)
                if not prev_ok and not next_ok:
                    vowel_diffs += 1
                    diff_token_indices.add(mst_tok_idx[i1 + k])
                    c = pdf_coords[j1 + k]
                    key = (c["page"], c["y0"], c["y1"])
                    if key not in diff_line_keys:
                        diff_line_keys[key] = {"page": c["page"], "y0": c["y0"], "y1": c["y1"]}

    master_tokens: list[dict[str, str]] = []
    for ti, part in enumerate(raw_parts):
        kind = token_kinds[ti]
        if ti in diff_token_indices and kind == "equal":
            kind = "diff"
        master_tokens.append({"text": part, "kind": kind})

    pdf_diff_lines = sorted(
        diff_line_keys.values(), key=lambda d: (d["page"], d["y0"])
    )
    has_differences = (diff_count > 0) or (vowel_diffs > 0)

    if not has_differences:
        summary = f"Thaana skeleton matches PDF ({similarity * 100:.1f}%). Still visually check embedded Arabic words & punctuation."
    elif diff_count == 0 and vowel_diffs > 0:
        summary = f"Consonants match ({similarity * 100:.1f}%), with {vowel_diffs} possible vowel/fili difference(s) highlighted."
    else:
        summary = f"{diff_count} Thaana difference region(s) flagged ({similarity * 100:.1f}% skeleton match). Confirm against PDF image."

    return {
        "available": True,
        "similarity": similarity,
        "diff_count": diff_count,
        "vowel_diff_count": vowel_diffs,
        "has_differences": has_differences,
        "summary": summary,
        "master_tokens": master_tokens,
        "pdf_diff_lines": pdf_diff_lines,
        "opcodes_preview": opcodes_preview,
    }


def compute_word_diff(base_text: str, current_text: str) -> list[dict[str, str]]:
    """Compute compact word-level diff ops between base_text and current_text."""
    if base_text == current_text:
        return [{"op": "equal", "text": current_text}] if current_text else []
    a = base_text.split()
    b = current_text.split()
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    ops: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            ops.append({"op": "equal", "text": " ".join(a[i1:i2])})
        elif tag == "delete":
            ops.append({"op": "delete", "text": " ".join(a[i1:i2])})
        elif tag == "insert":
            ops.append({"op": "insert", "text": " ".join(b[j1:j2])})
        elif tag == "replace":
            ops.append({"op": "delete", "text": " ".join(a[i1:i2])})
            ops.append({"op": "insert", "text": " ".join(b[j1:j2])})
    return ops
