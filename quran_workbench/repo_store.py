"""Repository / standalone master_dv.divehi.txt store, safe atomic writer, and PR #61 progress tracker."""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

ISSUES_URL = "https://inshal.dev/quran/marked/scanned_marked_verses.json"
DEFAULT_MASTER_URL = (
    "https://raw.githubusercontent.com/kudanai/Quran-Translation/inshal-fixes/master_dv.divehi.txt"
)
DEFAULT_BASE_URL = (
    "https://raw.githubusercontent.com/kudanai/Quran-Translation/dev/master_dv.divehi.txt"
)

VERSE_RE = re.compile(r"^(\d+)\|(\d+)\|(.*)$")
FALSE_REPORT_RE = re.compile(r"(\d+):(\d+)[^\n]*false report", re.IGNORECASE)
MERGE_BASE_CANDIDATES = [
    "dev",
    "origin/dev",
    "origin/master",
    "origin/main",
    "master",
    "main",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _parse_master_bytes(raw: bytes) -> dict[str, Any]:
    """Parse master_dv.divehi.txt preserving exact BOM, EOL, trailing newline, and comments."""
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    if has_bom:
        raw_body = raw[3:]
    else:
        raw_body = raw
    crlf_count = raw_body.count(b"\r\n")
    lf_only_count = raw_body.count(b"\n") - crlf_count
    eol = "\r\n" if crlf_count >= lf_only_count and crlf_count > 0 else "\n"
    trailing_newline = raw_body.endswith(b"\r\n") or raw_body.endswith(b"\n")

    text = raw_body.decode("utf-8")
    lines = text.splitlines()
    verses: dict[tuple[int, int], str] = {}
    line_index: dict[tuple[int, int], int] = {}
    for idx, line in enumerate(lines):
        m = VERSE_RE.match(line)
        if m:
            key = (int(m.group(1)), int(m.group(2)))
            verses[key] = m.group(3)
            line_index[key] = idx

    return {
        "has_bom": has_bom,
        "eol": eol,
        "trailing_newline": trailing_newline,
        "lines": lines,
        "verses": verses,
        "line_index": line_index,
        "total_lines": len(lines),
    }


def _serialize_master(parsed: dict[str, Any]) -> bytes:
    eol = parsed["eol"]
    body = eol.join(parsed["lines"])
    if parsed["trailing_newline"]:
        body += eol
    raw = body.encode("utf-8")
    if parsed["has_bom"]:
        raw = b"\xef\xbb\xbf" + raw
    return raw


class RepoStore:
    """Manages master_dv.divehi.txt, marked issues, review state, git diffs, and PR reports."""

    def __init__(self, cache_dir: Path, repo_path: Path | None = None) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.cache_dir / "config.json"
        self.review_state_path = self.cache_dir / "review_state.json"
        self.issues_path = self.cache_dir / "scanned_marked_verses.json"
        self.standalone_master_path = self.cache_dir / "master_dv.divehi.txt"
        self.standalone_draft_path = self.cache_dir / "draft_master_dv.divehi.txt"
        self.standalone_base_path = self.cache_dir / "base_master_dv.divehi.txt"

        self._cli_repo_override = repo_path is not None
        if repo_path is not None:
            resolved = Path(repo_path).expanduser().resolve()
            self.repo_path: Path | None = resolved
        else:
            cfg = self._load_config()
            saved = cfg.get("repo_path")
            self.repo_path = Path(saved).expanduser().resolve() if saved else None

        self.mode: str = "standalone"
        self.git_info: dict[str, Any] = {
            "is_git": False,
            "branch": None,
            "merge_base": None,
            "merge_base_name": None,
        }
        self._base_parsed_cache_key: str | None = None
        self._base_parsed_cache: dict[str, Any] | None = None
        self._git_false_reports: dict[str, dict[str, str]] = {}
        self.review_state: dict[str, Any] = self._load_review_state()
        self.reload()

    def _load_config(self) -> dict[str, Any]:
        if self.config_path.exists():
            try:
                return json.loads(self.config_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return {}
        return {}

    def _save_config(self, cfg: dict[str, Any]) -> None:
        _atomic_write_bytes(self.config_path, json.dumps(cfg, indent=2, ensure_ascii=False).encode("utf-8"))

    def _load_review_state(self) -> dict[str, Any]:
        default = {"false_reports": {}, "notes": {}, "last_verse": "4:10"}
        if self.review_state_path.exists():
            try:
                data = json.loads(self.review_state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    default.update(data)
            except (json.JSONDecodeError, OSError):
                pass
        return default

    def _save_review_state(self) -> None:
        _atomic_write_bytes(
            self.review_state_path,
            json.dumps(self.review_state, indent=2, ensure_ascii=False).encode("utf-8"),
        )

    def _validate_repo_dir(self, path: Path) -> Path:
        master = path / "master_dv.divehi.txt"
        if not path.exists() or not path.is_dir():
            raise ValueError(f"Repository directory does not exist: {path}")
        if not master.exists():
            raise ValueError(f"No master_dv.divehi.txt found in: {path}")
        return master

    def set_repo_path(self, repo_path_str: str | None) -> dict[str, Any]:
        """Update and persist repo_path (pass empty/None to return to standalone mode)."""
        if not repo_path_str or not repo_path_str.strip():
            self.repo_path = None
            self._save_config({"repo_path": None})
        else:
            candidate = Path(repo_path_str.strip()).expanduser().resolve()
            self._validate_repo_dir(candidate)
            self.repo_path = candidate
            self._save_config({"repo_path": str(candidate)})
        self._cli_repo_override = False
        self._base_parsed_cache_key = None
        self._base_parsed_cache = None
        self.reload()
        return self.get_mode_info()

    def reload(self) -> None:
        """Reload current mode, git status, and file paths."""
        self._git_false_reports = {}
        self.git_info = {
            "is_git": False,
            "branch": None,
            "merge_base": None,
            "merge_base_name": None,
        }
        if self.repo_path is not None:
            self._validate_repo_dir(self.repo_path)
            self.mode = "repo"
            self._inspect_git()
        else:
            self.mode = "standalone"
            self._ensure_standalone_master()

    def _ensure_standalone_master(self) -> None:
        if self.standalone_master_path.exists():
            return
        resp = requests.get(DEFAULT_MASTER_URL, timeout=30)
        resp.raise_for_status()
        _atomic_write_bytes(self.standalone_master_path, resp.content)

    def _run_git(self, *args: str) -> str:
        assert self.repo_path is not None
        return subprocess.check_output(
            ["git", *args],
            cwd=self.repo_path,
            text=True,
            encoding="utf-8",
            stderr=subprocess.DEVNULL,
        ).strip()

    def _inspect_git(self) -> None:
        if self.repo_path is None or not (self.repo_path / ".git").exists():
            return
        self.git_info["is_git"] = True
        try:
            self.git_info["branch"] = self._run_git("rev-parse", "--abbrev-ref", "HEAD")
        except subprocess.CalledProcessError:
            pass
        for candidate in MERGE_BASE_CANDIDATES:
            try:
                base = self._run_git("merge-base", candidate, "HEAD")
                self.git_info["merge_base"] = base
                self.git_info["merge_base_name"] = candidate
                break
            except subprocess.CalledProcessError:
                continue
        if self.git_info["merge_base"]:
            try:
                log_body = self._run_git("log", f"{self.git_info['merge_base']}..HEAD", "--format=%B")
                for m in FALSE_REPORT_RE.finditer(log_body):
                    vid = f"{int(m.group(1))}:{int(m.group(2))}"
                    self._git_false_reports[vid] = {
                        "note": "Flagged as false report in branch commit history",
                        "source": "git",
                    }
            except subprocess.CalledProcessError:
                pass

    def active_write_path(self) -> Path:
        if self.mode == "repo":
            assert self.repo_path is not None
            return self.repo_path / "master_dv.divehi.txt"
        if self.standalone_draft_path.exists():
            return self.standalone_draft_path
        return self.standalone_master_path

    def load_current_parsed(self) -> dict[str, Any]:
        return _parse_master_bytes(self.active_write_path().read_bytes())

    def load_base_parsed(self) -> dict[str, Any]:
        if self.mode == "repo" and self.git_info["merge_base"]:
            sha = self.git_info["merge_base"]
            if self._base_parsed_cache_key == sha and self._base_parsed_cache is not None:
                return self._base_parsed_cache
            assert self.repo_path is not None
            raw = subprocess.check_output(
                ["git", "show", f"{sha}:master_dv.divehi.txt"],
                cwd=self.repo_path,
                stderr=subprocess.DEVNULL,
            )
            parsed = _parse_master_bytes(raw)
            self._base_parsed_cache_key = sha
            self._base_parsed_cache = parsed
            return parsed
        if self.mode == "standalone" and self.standalone_base_path.exists():
            return _parse_master_bytes(self.standalone_base_path.read_bytes())
        if self.mode == "standalone":
            return _parse_master_bytes(self.standalone_master_path.read_bytes())
        return self.load_current_parsed()

    def load_issues(self, refresh: bool = False) -> dict[str, Any]:
        if refresh or not self.issues_path.exists():
            resp = requests.get(ISSUES_URL, timeout=20, allow_redirects=True)
            resp.raise_for_status()
            data = resp.json()
            _atomic_write_bytes(
                self.issues_path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            )
            return data
        return json.loads(self.issues_path.read_text(encoding="utf-8"))

    def get_issues_map(self, refresh: bool = False) -> dict[int, list[int]]:
        data = self.load_issues(refresh=refresh)
        return {int(entry["surah"]): sorted(int(a) for a in entry["ayahs"]) for entry in data["surahs"]}

    def get_false_reports(self) -> dict[str, dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for k, v in self._git_false_reports.items():
            merged[k] = dict(v)
        for k, v in self.review_state.get("false_reports", {}).items():
            merged[k] = dict(v)
        return merged

    def get_changed_verses(
        self,
        current_parsed: dict[str, Any] | None = None,
        base_parsed: dict[str, Any] | None = None,
    ) -> set[tuple[int, int]]:
        cur = current_parsed if current_parsed is not None else self.load_current_parsed()
        base = base_parsed if base_parsed is not None else self.load_base_parsed()
        changed: set[tuple[int, int]] = set()
        for key, cur_text in cur["verses"].items():
            base_text = base["verses"].get(key)
            if base_text is not None and base_text != cur_text:
                changed.add(key)
        return changed

    def get_verse_details(self, surah: int, ayah: int) -> dict[str, Any]:
        cur = self.load_current_parsed()
        base = self.load_base_parsed()
        key = (surah, ayah)
        if key not in cur["verses"]:
            raise KeyError(f"Verse {surah}:{ayah} not found in master_dv.divehi.txt")
        current_text = cur["verses"][key]
        base_text = base["verses"].get(key, current_text)

        # Previous & next context within surah (or across boundaries)
        prev_text = cur["verses"].get((surah, ayah - 1))
        next_text = cur["verses"].get((surah, ayah + 1))

        vid = f"{surah}:{ayah}"
        false_reports = self.get_false_reports()
        is_false = vid in false_reports
        is_modified = current_text != base_text
        if is_false:
            status = "false_report"
        elif is_modified:
            status = "fixed"
        else:
            status = "remaining"

        return {
            "surah": surah,
            "ayah": ayah,
            "current_text": current_text,
            "base_text": base_text,
            "is_modified": is_modified,
            "prev_text": prev_text,
            "next_text": next_text,
            "status": status,
            "note": false_reports.get(vid, {}).get("note")
            or self.review_state.get("notes", {}).get(vid, ""),
        }

    def save_verse(
        self,
        surah: int,
        ayah: int,
        new_text: str,
        paired_ayahs: list[int] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(new_text, str):
            raise ValueError("Verse text must be a string")
        if "\n" in new_text or "\r" in new_text:
            raise ValueError("Verse text must be a single line (no newlines allowed)")
        cleaned = new_text.strip()
        if not cleaned:
            raise ValueError("Verse text cannot be empty")

        target_path = (
            (self.repo_path / "master_dv.divehi.txt")
            if self.mode == "repo" and self.repo_path is not None
            else self.standalone_draft_path
        )
        source_path = self.active_write_path()
        raw = source_path.read_bytes()
        parsed = _parse_master_bytes(raw)
        orig_count = parsed["total_lines"]

        targets = [ayah]
        if paired_ayahs:
            for pa in paired_ayahs:
                if pa != ayah and pa not in targets:
                    targets.append(int(pa))

        for t_ayah in targets:
            key = (surah, t_ayah)
            if key not in parsed["line_index"]:
                raise KeyError(f"Verse {surah}:{t_ayah} not found")
            line_idx = parsed["line_index"][key]
            parsed["lines"][line_idx] = f"{surah}|{t_ayah}|{cleaned}"
            parsed["verses"][key] = cleaned

        if len(parsed["lines"]) != orig_count:
            raise RuntimeError(
                f"Row count invariant violated: expected {orig_count}, got {len(parsed['lines'])}"
            )

        out_bytes = _serialize_master(parsed)
        _atomic_write_bytes(target_path, out_bytes)

        # If saving a fix to a verse previously marked false report, leave it visible as fixed only if user clears or keep explicit?
        # Update last_verse.
        self.review_state["last_verse"] = f"{surah}:{ayah}"
        self._save_review_state()
        return self.get_verse_details(surah, ayah)

    def revert_verse(self, surah: int, ayah: int, paired_ayahs: list[int] | None = None) -> dict[str, Any]:
        base = self.load_base_parsed()
        key = (surah, ayah)
        if key not in base["verses"]:
            raise KeyError(f"Verse {surah}:{ayah} not found in base file")
        base_text = base["verses"][key]
        return self.save_verse(surah, ayah, base_text, paired_ayahs=paired_ayahs)

    def set_review_status(
        self, surah: int, ayah: int, status: str, note: str = ""
    ) -> dict[str, Any]:
        if status not in ("remaining", "false_report"):
            raise ValueError("status must be 'remaining' or 'false_report'")
        vid = f"{surah}:{ayah}"
        fr = self.review_state.setdefault("false_reports", {})
        notes = self.review_state.setdefault("notes", {})
        if status == "false_report":
            fr[vid] = {"note": note.strip(), "updated_at": _utc_now_iso(), "source": "local"}
        else:
            fr.pop(vid, None)
            if note.strip():
                notes[vid] = note.strip()
            else:
                notes.pop(vid, None)
        self.review_state["last_verse"] = vid
        self._save_review_state()
        return self.get_verse_details(surah, ayah)

    def set_last_verse(self, surah: int, ayah: int) -> None:
        self.review_state["last_verse"] = f"{surah}:{ayah}"
        self._save_review_state()

    def get_mode_info(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "repo_path": str(self.repo_path) if self.repo_path else None,
            "write_path": str(
                (self.repo_path / "master_dv.divehi.txt")
                if self.mode == "repo" and self.repo_path
                else self.standalone_draft_path
            ),
            "git": self.git_info,
            "has_standalone_draft": self.mode == "standalone" and self.standalone_draft_path.exists(),
        }

    def build_progress_payload(self) -> dict[str, Any]:
        issues_map = self.get_issues_map()
        cur = self.load_current_parsed()
        base = self.load_base_parsed()
        changed = self.get_changed_verses(cur, base)
        false_reports = self.get_false_reports()

        total = 0
        fixed_count = 0
        false_count = 0
        surahs_out: list[dict[str, Any]] = []
        for s in sorted(issues_map):
            ayah_items: list[dict[str, Any]] = []
            s_fixed = 0
            s_false = 0
            for a in issues_map[s]:
                total += 1
                vid = f"{s}:{a}"
                if vid in false_reports:
                    st = "false_report"
                    s_false += 1
                    false_count += 1
                elif (s, a) in changed:
                    st = "fixed"
                    s_fixed += 1
                    fixed_count += 1
                else:
                    st = "remaining"
                ayah_items.append(
                    {
                        "ayah": a,
                        "status": st,
                        "note": false_reports.get(vid, {}).get("note", ""),
                    }
                )
            surahs_out.append(
                {
                    "surah": s,
                    "total": len(ayah_items),
                    "fixed": s_fixed,
                    "false_report": s_false,
                    "remaining": len(ayah_items) - s_fixed - s_false,
                    "ayahs": ayah_items,
                }
            )
        remaining_count = total - fixed_count - false_count
        pct = round((fixed_count / total * 100.0), 1) if total else 0.0
        return {
            "total": total,
            "fixed": fixed_count,
            "false_report": false_count,
            "remaining": remaining_count,
            "percent": pct,
            "changed_total_verses": len(changed),
            "surahs": surahs_out,
        }

    def build_pr_markdown(self) -> dict[str, Any]:
        prog = self.build_progress_payload()
        total = prog["total"]
        fixed = prog["fixed"]
        pct = prog["percent"]
        bar_filled = int(pct / 5)
        overall_bar = "█" * bar_filled + "░" * (20 - bar_filled)

        lines = [
            "Refer to <https://inshal.dev/quran/marked/scanned_marked_verses.json>",
            "",
            "## inshal.dev Issue Fix Progress",
            "",
            f"**{fixed}/{total}** issues fixed ({pct:.1f}% complete)",
            f"**{overall_bar}**",
            "",
            "### Per-surah breakdown",
            "",
            "| Surah | Fixed | Remaining | Progress |",
            "|-------|-------|-----------|----------|",
        ]
        newly_fixed: list[str] = []
        false_list: list[str] = []

        for s_entry in prog["surahs"]:
            s = s_entry["surah"]
            sf = [str(x["ayah"]) for x in s_entry["ayahs"] if x["status"] == "fixed"]
            sr = []
            for x in s_entry["ayahs"]:
                if x["status"] == "false_report":
                    sr.append(f"{x['ayah']} (false report)")
                    false_list.append(f"{s}:{x['ayah']}")
                elif x["status"] == "remaining":
                    sr.append(str(x["ayah"]))
            if sf:
                newly_fixed.append(f"{s}:{', '.join(sf[:8])}{'...' if len(sf) > 8 else ''}")
            pct_s = (len(sf) / s_entry["total"] * 100.0) if s_entry["total"] else 0.0
            bf = int(pct_s / 10)
            sbar = "█" * bf + "░" * (10 - bf)
            fixed_str = ", ".join(sf) if sf else "-"
            rem_str = ", ".join(sr) if sr else "-"
            lines.append(f"| {s} | {fixed_str} | {rem_str} | {sbar} {pct_s:.0f}% |")

        commit_lines = [
            f"fix: update translation for inshal.dev issues ({fixed}/{total}, {pct:.1f}%)",
            "",
        ]
        if newly_fixed:
            commit_lines.append("Fixed verses:")
            for item in newly_fixed:
                commit_lines.append(f"  - {item}")
        if false_list:
            commit_lines.append(f"Verified false reports: {', '.join(false_list)}")

        return {
            "markdown": "\n".join(lines) + "\n",
            "commit_message": "\n".join(commit_lines),
            "stats": {
                "total": total,
                "fixed": fixed,
                "remaining": prog["remaining"],
                "false_report": prog["false_report"],
                "percent": pct,
            },
        }

    def build_unified_diff(self) -> str:
        cur_parsed = self.load_current_parsed()
        base_parsed = self.load_base_parsed()
        diff_lines = difflib.unified_diff(
            base_parsed["lines"],
            cur_parsed["lines"],
            fromfile="a/master_dv.divehi.txt",
            tofile="b/master_dv.divehi.txt",
            lineterm="",
        )
        return "\n".join(diff_lines) + "\n"
