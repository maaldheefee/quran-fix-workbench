"""Repository / standalone master_dv.divehi.txt store, 3-way split-PR tracking, search, and safe commits."""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from .surah_meta import SURAH_META

ISSUES_URL = "https://inshal.dev/quran/marked/scanned_marked_verses.json"
DEFAULT_MASTER_URL = (
    "https://raw.githubusercontent.com/kudanai/Quran-Translation/inshal-fixes/master_dv.divehi.txt"
)
DEFAULT_DEV_URL = (
    "https://raw.githubusercontent.com/kudanai/Quran-Translation/dev/master_dv.divehi.txt"
)
# Exact dev commit SHA on kudanai/Quran-Translation right before PR #61 (inshal.dev fixes)
INSHAL_BASELINE_SHA = "c103113b654668082e9fd7498a36a501c6f8188a"
DEFAULT_BASELINE_URL = (
    f"https://raw.githubusercontent.com/kudanai/Quran-Translation/{INSHAL_BASELINE_SHA}/master_dv.divehi.txt"
)

VERSE_RE = re.compile(r"^(\d+)\|(\d+)\|(.*)$")
# Matches both legacy PR #61 notes ("Note: 3:191 ... (false report)") and structured trailers ("False-Report: 3:191")
FALSE_REPORT_PROSE_RE = re.compile(r"(\d+):(\d+)[^\n]*false report", re.IGNORECASE)
FALSE_REPORT_TRAILER_RE = re.compile(r"^False-Reports?:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
VERSE_REF_RE = re.compile(r"(\d+):(\d+)")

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


def parse_master_bytes(raw: bytes) -> dict[str, Any]:
    """Parse master_dv.divehi.txt preserving exact BOM, EOL, trailing newline, and comments."""
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    raw_body = raw[3:] if has_bom else raw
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


# Keep private alias for internal/backwards compatibility
_parse_master_bytes = parse_master_bytes


def _serialize_master(parsed: dict[str, Any]) -> bytes:
    eol = parsed["eol"]
    body = eol.join(parsed["lines"])
    if parsed["trailing_newline"]:
        body += eol
    raw = body.encode("utf-8")
    if parsed["has_bom"]:
        raw = b"\xef\xbb\xbf" + raw
    return raw


def parse_false_reports_from_log(log_text: str) -> dict[str, dict[str, str]]:
    """Extract false-report verse IDs from git commit messages (trailers + legacy prose)."""
    found: dict[str, dict[str, str]] = {}
    for m in FALSE_REPORT_TRAILER_RE.finditer(log_text):
        line_val = m.group(1).strip()
        # Extract note in parens if present
        note_m = re.search(r"\(([^)]+)\)", line_val)
        note = note_m.group(1).strip() if note_m else "Verified false report (git trailer)"
        for vm in VERSE_REF_RE.finditer(line_val):
            vid = f"{int(vm.group(1))}:{int(vm.group(2))}"
            found[vid] = {"note": note, "source": "git"}
    for m in FALSE_REPORT_PROSE_RE.finditer(log_text):
        vid = f"{int(m.group(1))}:{int(m.group(2))}"
        if vid not in found:
            found[vid] = {
                "note": "Flagged as false report in branch commit history",
                "source": "git",
            }
    return found


def format_verse_list_compact(surah: int, ayahs: list[int]) -> str:
    """Format ayahs for commit messages: e.g. '4:10, 17, 31'."""
    if not ayahs:
        return ""
    s_ayahs = sorted(set(ayahs))
    return f"{surah}:{s_ayahs[0]}" + (
        ", " + ", ".join(str(a) for a in s_ayahs[1:]) if len(s_ayahs) > 1 else ""
    )


class RepoStore:
    """Manages master_dv.divehi.txt, 3-way split-PR tracking, search, commits, and PR exports."""

    def __init__(self, cache_dir: Path, repo_path: Path | None = None) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.cache_dir / "config.json"
        self.review_state_path = self.cache_dir / "review_state.json"
        self.issues_path = self.cache_dir / "scanned_marked_verses.json"
        self.standalone_master_path = self.cache_dir / "master_dv.divehi.txt"
        self.standalone_draft_path = self.cache_dir / "draft_master_dv.divehi.txt"
        self.standalone_base_path = self.cache_dir / "base_master_dv.divehi.txt"

        cfg = self._load_config()
        self.baseline_sha: str = cfg.get("baseline_sha") or INSHAL_BASELINE_SHA

        self._cli_repo_override = repo_path is not None
        if repo_path is not None:
            self.repo_path: Path | None = Path(repo_path).expanduser().resolve()
        else:
            saved = cfg.get("repo_path")
            self.repo_path = Path(saved).expanduser().resolve() if saved else None

        self.mode: str = "standalone"
        self.git_info: dict[str, Any] = {
            "is_git": False,
            "branch": None,
            "merge_base": None,
            "merge_base_name": None,
            "baseline_sha": self.baseline_sha,
            "baseline_available": False,
        }
        self._git_blob_cache: dict[str, dict[str, Any]] = {}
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
        _atomic_write_bytes(
            self.config_path,
            json.dumps(cfg, indent=2, ensure_ascii=False).encode("utf-8"),
        )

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

    def set_repo_path(
        self, repo_path_str: str | None, baseline_sha: str | None = None
    ) -> dict[str, Any]:
        """Update and persist repo_path and optional baseline_sha."""
        cfg = self._load_config()
        if repo_path_str is not None:
            if not repo_path_str.strip():
                self.repo_path = None
                cfg["repo_path"] = None
            else:
                candidate = Path(repo_path_str.strip()).expanduser().resolve()
                self._validate_repo_dir(candidate)
                self.repo_path = candidate
                cfg["repo_path"] = str(candidate)
        if baseline_sha is not None:
            cleaned_sha = baseline_sha.strip() or INSHAL_BASELINE_SHA
            self.baseline_sha = cleaned_sha
            cfg["baseline_sha"] = cleaned_sha
        self._save_config(cfg)
        self._cli_repo_override = False
        self._git_blob_cache.clear()
        self.reload()
        return self.get_mode_info()

    def reload(self) -> None:
        self._git_false_reports = {}
        self.git_info = {
            "is_git": False,
            "branch": None,
            "merge_base": None,
            "merge_base_name": None,
            "baseline_sha": self.baseline_sha,
            "baseline_available": False,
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

    def _git_commit_exists(self, sha: str) -> bool:
        if not sha or self.repo_path is None:
            return False
        try:
            self._run_git("cat-file", "-e", f"{sha}^{{commit}}")
            return True
        except subprocess.CalledProcessError:
            return False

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

        # Check if historical inshal.dev baseline SHA exists in this repo's git history
        has_baseline = self._git_commit_exists(self.baseline_sha)
        self.git_info["baseline_available"] = has_baseline

        # Parse false-report trailers & legacy notes from baseline..HEAD (or merge_base..HEAD)
        log_range_start = self.baseline_sha if has_baseline else self.git_info["merge_base"]
        if log_range_start:
            try:
                log_body = self._run_git("log", f"{log_range_start}..HEAD", "--format=%B")
                self._git_false_reports = parse_false_reports_from_log(log_body)
            except subprocess.CalledProcessError:
                pass

    def _load_git_blob_parsed(self, rev: str) -> dict[str, Any] | None:
        if self.mode != "repo" or not self.git_info["is_git"] or self.repo_path is None:
            return None
        if rev in self._git_blob_cache:
            return self._git_blob_cache[rev]
        try:
            raw = subprocess.check_output(
                ["git", "show", f"{rev}:master_dv.divehi.txt"],
                cwd=self.repo_path,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError:
            return None
        parsed = parse_master_bytes(raw)
        self._git_blob_cache[rev] = parsed
        return parsed

    def active_write_path(self) -> Path:
        if self.mode == "repo":
            assert self.repo_path is not None
            return self.repo_path / "master_dv.divehi.txt"
        if self.standalone_draft_path.exists():
            return self.standalone_draft_path
        return self.standalone_master_path

    def load_current_parsed(self) -> dict[str, Any]:
        return parse_master_bytes(self.active_write_path().read_bytes())

    def load_head_parsed(self) -> dict[str, Any]:
        """Load committed HEAD version (or standalone snapshot before local draft edits)."""
        if self.mode == "repo" and self.git_info["is_git"]:
            head = self._load_git_blob_parsed("HEAD")
            if head is not None:
                return head
        if self.mode == "standalone":
            return parse_master_bytes(self.standalone_master_path.read_bytes())
        return self.load_current_parsed()

    def load_base_parsed(self) -> dict[str, Any]:
        """Load current PR branch merge-base (dev) version."""
        if self.mode == "repo" and self.git_info["merge_base"]:
            parsed = self._load_git_blob_parsed(self.git_info["merge_base"])
            if parsed is not None:
                return parsed
        if self.mode == "standalone" and self.standalone_base_path.exists():
            return parse_master_bytes(self.standalone_base_path.read_bytes())
        if self.mode == "standalone":
            return parse_master_bytes(self.standalone_master_path.read_bytes())
        return self.load_current_parsed()

    def load_baseline_parsed(self) -> dict[str, Any]:
        """Load historical campaign baseline (pre-PR #61 dev SHA) for cross-PR tracking."""
        if self.mode == "repo" and self.git_info["baseline_available"]:
            parsed = self._load_git_blob_parsed(self.baseline_sha)
            if parsed is not None:
                return parsed
        return self.load_base_parsed()

    def load_issues(self, refresh: bool = False) -> dict[str, Any]:
        if refresh or not self.issues_path.exists():
            resp = requests.get(ISSUES_URL, timeout=20, allow_redirects=True)
            resp.raise_for_status()
            data = resp.json()
            _atomic_write_bytes(
                self.issues_path,
                json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"),
            )
            return data
        return json.loads(self.issues_path.read_text(encoding="utf-8"))

    def get_issues_map(self, refresh: bool = False) -> dict[int, list[int]]:
        data = self.load_issues(refresh=refresh)
        return {
            int(entry["surah"]): sorted(int(a) for a in entry["ayahs"])
            for entry in data["surahs"]
        }

    def get_false_reports(self) -> dict[str, dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for k, v in self._git_false_reports.items():
            merged[k] = dict(v)
        for k, v in self.review_state.get("false_reports", {}).items():
            merged[k] = dict(v)
        return merged

    def _diff_verse_sets(
        self, a_parsed: dict[str, Any], b_parsed: dict[str, Any]
    ) -> set[tuple[int, int]]:
        changed: set[tuple[int, int]] = set()
        for key, b_text in b_parsed["verses"].items():
            a_text = a_parsed["verses"].get(key)
            if a_text is not None and a_text != b_text:
                changed.add(key)
        return changed

    def get_changed_verses(
        self,
        current_parsed: dict[str, Any] | None = None,
        base_parsed: dict[str, Any] | None = None,
    ) -> set[tuple[int, int]]:
        cur = current_parsed if current_parsed is not None else self.load_current_parsed()
        base = base_parsed if base_parsed is not None else self.load_base_parsed()
        return self._diff_verse_sets(base, cur)

    def get_three_way_changes(self) -> dict[str, set[tuple[int, int]]]:
        """Compute merged_fixed (baseline..dev), branch_fixed (dev..working), uncommitted (HEAD..working)."""
        cur = self.load_current_parsed()
        head = self.load_head_parsed()
        dev_base = self.load_base_parsed()
        baseline = self.load_baseline_parsed()

        branch_fixed = self._diff_verse_sets(dev_base, cur)
        merged_fixed = self._diff_verse_sets(baseline, dev_base) - branch_fixed
        uncommitted = self._diff_verse_sets(head, cur)
        return {
            "merged_fixed": merged_fixed,
            "branch_fixed": branch_fixed,
            "uncommitted": uncommitted,
            "all_fixed": merged_fixed | branch_fixed,
        }

    def search_verses(
        self, query: str, surah: int | None = None, limit: int = 80
    ) -> list[dict[str, Any]]:
        """Search across all 6,236 verses in master_dv.divehi.txt."""
        q = (query or "").strip()
        if not q:
            return []
        cur = self.load_current_parsed()
        q_low = q.lower()
        results: list[dict[str, Any]] = []

        # Direct surah:ayah lookup first
        m = re.fullmatch(r"(\d{1,3})\s*[:./\s-]\s*(\d{1,3})", q)
        if m:
            s_num, a_num = int(m.group(1)), int(m.group(2))
            txt = cur["verses"].get((s_num, a_num))
            if txt is not None:
                return [{"surah": s_num, "ayah": a_num, "text": txt}]

        for (s_num, a_num), txt in cur["verses"].items():
            if surah is not None and s_num != surah:
                continue
            if q_low in txt.lower():
                results.append({"surah": s_num, "ayah": a_num, "text": txt})
                if len(results) >= limit:
                    break
        return results

    def get_verse_details(self, surah: int, ayah: int) -> dict[str, Any]:
        cur = self.load_current_parsed()
        base = self.load_base_parsed()
        baseline = self.load_baseline_parsed()
        key = (surah, ayah)
        if key not in cur["verses"]:
            raise KeyError(f"Verse {surah}:{ayah} not found in master_dv.divehi.txt")
        current_text = cur["verses"][key]
        base_text = base["verses"].get(key, current_text)
        baseline_text = baseline["verses"].get(key, base_text)

        prev_text = cur["verses"].get((surah, ayah - 1))
        next_text = cur["verses"].get((surah, ayah + 1))

        vid = f"{surah}:{ayah}"
        false_reports = self.get_false_reports()
        is_false = vid in false_reports
        is_branch_modified = current_text != base_text
        is_merged_modified = (not is_branch_modified) and (base_text != baseline_text)

        if is_false:
            status = "false_report"
        elif is_branch_modified:
            status = "fixed"
        elif is_merged_modified:
            status = "merged"
        else:
            status = "remaining"

        return {
            "surah": surah,
            "ayah": ayah,
            "current_text": current_text,
            "base_text": base_text,
            "baseline_text": baseline_text,
            "is_modified": is_branch_modified,
            "is_merged_fixed": is_merged_modified,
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
        parsed = parse_master_bytes(raw)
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

        self.review_state["last_verse"] = f"{surah}:{ayah}"
        self._save_review_state()
        return self.get_verse_details(surah, ayah)

    def revert_verse(
        self, surah: int, ayah: int, paired_ayahs: list[int] | None = None
    ) -> dict[str, Any]:
        base = self.load_base_parsed()
        key = (surah, ayah)
        if key not in base["verses"]:
            raise KeyError(f"Verse {surah}:{ayah} not found in base file")
        return self.save_verse(surah, ayah, base["verses"][key], paired_ayahs=paired_ayahs)

    def set_review_status(
        self, surah: int, ayah: int, status: str, note: str = ""
    ) -> dict[str, Any]:
        if status not in ("remaining", "false_report"):
            raise ValueError("status must be 'remaining' or 'false_report'")
        vid = f"{surah}:{ayah}"
        fr = self.review_state.setdefault("false_reports", {})
        notes = self.review_state.setdefault("notes", {})
        if status == "false_report":
            fr[vid] = {
                "note": note.strip() or "Verified correct against official Presidency PDF",
                "updated_at": _utc_now_iso(),
                "source": "local",
            }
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
            "baseline_sha": self.baseline_sha,
            "git": self.git_info,
            "has_standalone_draft": self.mode == "standalone" and self.standalone_draft_path.exists(),
        }

    def build_progress_payload(self) -> dict[str, Any]:
        issues_map = self.get_issues_map()
        changes = self.get_three_way_changes()
        branch_changed = changes["branch_fixed"]
        merged_changed = changes["merged_fixed"]
        false_reports = self.get_false_reports()

        total = 0
        branch_fixed_count = 0
        merged_fixed_count = 0
        false_count = 0
        surahs_out: list[dict[str, Any]] = []

        for s in sorted(issues_map):
            ayah_items: list[dict[str, Any]] = []
            s_branch = 0
            s_merged = 0
            s_false = 0
            for a in issues_map[s]:
                total += 1
                vid = f"{s}:{a}"
                if vid in false_reports:
                    st = "false_report"
                    s_false += 1
                    false_count += 1
                elif (s, a) in branch_changed:
                    st = "fixed"
                    s_branch += 1
                    branch_fixed_count += 1
                elif (s, a) in merged_changed:
                    st = "merged"
                    s_merged += 1
                    merged_fixed_count += 1
                else:
                    st = "remaining"
                ayah_items.append(
                    {
                        "ayah": a,
                        "status": st,
                        "note": false_reports.get(vid, {}).get("note", ""),
                    }
                )
            s_done = s_branch + s_merged
            surahs_out.append(
                {
                    "surah": s,
                    "total": len(ayah_items),
                    "fixed": s_done,
                    "branch_fixed": s_branch,
                    "merged_fixed": s_merged,
                    "false_report": s_false,
                    "remaining": len(ayah_items) - s_done - s_false,
                    "ayahs": ayah_items,
                }
            )

        total_fixed = branch_fixed_count + merged_fixed_count
        remaining_count = total - total_fixed - false_count
        pct = round((total_fixed / total * 100.0), 1) if total else 0.0
        return {
            "total": total,
            "fixed": total_fixed,
            "branch_fixed": branch_fixed_count,
            "merged_fixed": merged_fixed_count,
            "false_report": false_count,
            "remaining": remaining_count,
            "percent": pct,
            "baseline_sha": self.baseline_sha,
            "baseline_available": self.git_info["baseline_available"],
            "changed_total_verses": len(branch_changed),
            "uncommitted_verses": len(changes["uncommitted"]),
            "surahs": surahs_out,
        }

    def build_surah_commit_preview(
        self, surah: int | None = None, preset: str = "inshal"
    ) -> dict[str, Any]:
        """Build per-surah uncommitted/branch diff summary and a properly phrased commit message."""
        changes = self.get_three_way_changes()
        uncommitted = changes["uncommitted"]
        branch_fixed = changes["branch_fixed"]
        issues_map = self.get_issues_map() if preset == "inshal" else {}
        local_false = self.review_state.get("false_reports", {})

        # Group uncommitted changes by surah; fall back to branch_fixed if working tree is clean
        source_set = uncommitted if uncommitted else branch_fixed
        source_kind = "working_tree" if uncommitted else "branch"

        by_surah: dict[int, list[int]] = {}
        for s, a in sorted(source_set):
            by_surah.setdefault(s, []).append(a)

        # Also include surahs that only have local false reports
        for vid in local_false:
            m = VERSE_REF_RE.fullmatch(vid)
            if m:
                s, _a = int(m.group(1)), int(m.group(2))
                by_surah.setdefault(s, [])

        surah_summaries: list[dict[str, Any]] = []
        for s in sorted(by_surah):
            meta = SURAH_META.get(s, {"english_name": f"Surah {s}"})
            edited_ayahs = sorted(by_surah[s])
            preset_set = set(issues_map.get(s, []))
            preset_edited = [a for a in edited_ayahs if a in preset_set]
            unreported_edited = [a for a in edited_ayahs if a not in preset_set]
            s_false = []
            for vid, info in sorted(local_false.items()):
                m = VERSE_REF_RE.fullmatch(vid)
                if m and int(m.group(1)) == s:
                    s_false.append({"ayah": int(m.group(2)), "note": info.get("note", "")})
            surah_summaries.append(
                {
                    "surah": s,
                    "english_name": meta["english_name"],
                    "edited_ayahs": edited_ayahs,
                    "preset_edited": preset_edited,
                    "unreported_edited": unreported_edited,
                    "false_reports": s_false,
                }
            )

        selected = (
            [x for x in surah_summaries if x["surah"] == surah]
            if surah is not None
            else surah_summaries
        )
        commit_message = self._compose_commit_message(selected, preset=preset)

        dirty_surahs = sorted({s for s, _a in uncommitted})
        can_commit_directly = (
            self.mode == "repo"
            and self.git_info["is_git"]
            and len(uncommitted) > 0
            and (surah is None or dirty_surahs == [surah])
        )
        warning = None
        if surah is not None and len(dirty_surahs) > 1 and surah in dirty_surahs:
            others = [s for s in dirty_surahs if s != surah]
            warning = (
                f"Uncommitted edits span multiple surahs ({dirty_surahs}). "
                f"Commit all modified surahs together or revert surahs {others} first to keep a single-surah commit."
            )

        return {
            "source_kind": source_kind,
            "dirty_surahs": dirty_surahs,
            "surahs": surah_summaries,
            "selected_surah": surah,
            "commit_message": commit_message,
            "can_commit_directly": can_commit_directly,
            "warning": warning,
        }

    def _compose_commit_message(
        self, selected: list[dict[str, Any]], preset: str = "inshal"
    ) -> str:
        if not selected:
            return "fix: update Dhivehi Quran translation"

        if len(selected) == 1:
            item = selected[0]
            s = item["surah"]
            en = item["english_name"]
            if preset == "inshal" and (item["preset_edited"] or item["false_reports"]):
                subject = f"fix(surah-{s}): update translation for {en} (inshal.dev issues)"
            else:
                subject = f"fix(surah-{s}): update Dhivehi translation for {en}"
        else:
            nums = [x["surah"] for x in selected]
            label = (
                f"Surahs {nums[0]}–{nums[-1]}"
                if nums == list(range(nums[0], nums[-1] + 1))
                else "Surahs " + ", ".join(str(n) for n in nums)
            )
            if preset == "inshal":
                subject = f"fix: update translation for {label} (inshal.dev issues)"
            else:
                subject = f"fix: update Dhivehi translation for {label}"

        body: list[str] = []
        trailers: list[str] = []

        for item in selected:
            s = item["surah"]
            if preset == "inshal":
                if item["preset_edited"]:
                    body.append(
                        f"Fixed verses (inshal.dev): {format_verse_list_compact(s, item['preset_edited'])}"
                    )
                if item["unreported_edited"]:
                    body.append(
                        f"Unreported fixes: {format_verse_list_compact(s, item['unreported_edited'])}"
                    )
            else:
                if item["edited_ayahs"]:
                    body.append(
                        f"Updated verses: {format_verse_list_compact(s, item['edited_ayahs'])}"
                    )
            for fr in item["false_reports"]:
                note = fr["note"] or "verified correct against official Presidency PDF"
                trailers.append(f"False-Report: {s}:{fr['ayah']} ({note})")

        if preset == "inshal":
            prog = self.build_progress_payload()
            body.append("")
            body.append(
                f"Overall inshal.dev progress: {prog['fixed']}/{prog['total']} ({prog['percent']:.1f}%)"
            )

        parts = [subject]
        if body:
            parts.append("\n".join(body).strip())
        if trailers:
            parts.append("\n".join(trailers))
        return "\n\n".join(parts) + "\n"

    def git_commit_master(self, message: str) -> dict[str, Any]:
        """Safely stage and commit ONLY master_dv.divehi.txt in repo mode."""
        if self.mode != "repo" or not self.git_info["is_git"] or self.repo_path is None:
            raise ValueError("Direct git commit requires a connected local git repository")
        msg = (message or "").strip()
        if not msg:
            raise ValueError("Commit message cannot be empty")
        changes = self.get_three_way_changes()
        if not changes["uncommitted"]:
            raise ValueError("No uncommitted changes in master_dv.divehi.txt")

        subprocess.run(
            ["git", "add", "--", "master_dv.divehi.txt"],
            cwd=self.repo_path,
            check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", msg, "--", "master_dv.divehi.txt"],
            cwd=self.repo_path,
            check=True,
        )
        sha = self._run_git("rev-parse", "--short", "HEAD")
        self._git_blob_cache.clear()
        self._inspect_git()
        return {"sha": sha, "message": msg}

    def build_pr_markdown(self, scope: str = "branch") -> dict[str, Any]:
        """Generate PR description markdown: 'branch' (scoped split PR) or 'campaign' (all 84 surahs)."""
        prog = self.build_progress_payload()
        changes = self.get_three_way_changes()
        branch_surahs = sorted({s for s, _a in changes["branch_fixed"]})
        total = prog["total"]
        fixed = prog["fixed"]
        pct = prog["percent"]
        bar_filled = int(pct / 5)
        overall_bar = "█" * bar_filled + "░" * (20 - bar_filled)

        if branch_surahs:
            if len(branch_surahs) == 1:
                s = branch_surahs[0]
                en = SURAH_META.get(s, {}).get("english_name", f"Surah {s}")
                pr_title = f"fix(surah-{s}): inshal.dev translation fixes for {en}"
            elif branch_surahs == list(range(branch_surahs[0], branch_surahs[-1] + 1)):
                pr_title = f"fix: inshal.dev translation fixes for Surahs {branch_surahs[0]}–{branch_surahs[-1]}"
            else:
                pr_title = "fix: inshal.dev translation fixes for Surahs " + ", ".join(
                    str(s) for s in branch_surahs
                )
        else:
            pr_title = "fix: update Dhivehi Quran translation (inshal.dev issues)"

        lines = [
            "Refer to <https://inshal.dev/quran/marked/scanned_marked_verses.json>",
            "",
            "## inshal.dev Issue Fix Progress",
            "",
            f"**{fixed}/{total}** issues fixed ({pct:.1f}% complete — "
            f"**{prog['merged_fixed']}** previously merged + **{prog['branch_fixed']}** in this PR, "
            f"baseline `{self.baseline_sha[:8]}`)",
            f"**{overall_bar}**",
            "",
        ]

        entries_to_show = prog["surahs"]
        if scope == "branch" and branch_surahs:
            branch_set = set(branch_surahs)
            entries_to_show = [e for e in prog["surahs"] if e["surah"] in branch_set]
            lines.append("### Surahs covered in this PR")
        else:
            lines.append("### Per-surah breakdown")

        lines += [
            "",
            "| Surah | Fixed (This PR) | Merged | Remaining | Progress |",
            "|-------|-----------------|--------|-----------|----------|",
        ]

        for s_entry in entries_to_show:
            s = s_entry["surah"]
            s_this = [str(x["ayah"]) for x in s_entry["ayahs"] if x["status"] == "fixed"]
            s_merged = [str(x["ayah"]) for x in s_entry["ayahs"] if x["status"] == "merged"]
            sr = []
            for x in s_entry["ayahs"]:
                if x["status"] == "false_report":
                    sr.append(f"{x['ayah']} (false report)")
                elif x["status"] == "remaining":
                    sr.append(str(x["ayah"]))
            pct_s = (s_entry["fixed"] / s_entry["total"] * 100.0) if s_entry["total"] else 0.0
            bf = int(pct_s / 10)
            sbar = "█" * bf + "░" * (10 - bf)
            lines.append(
                f"| {s} | {', '.join(s_this) if s_this else '-'} | "
                f"{', '.join(s_merged) if s_merged else '-'} | "
                f"{', '.join(sr) if sr else '-'} | {sbar} {pct_s:.0f}% |"
            )

        commit_preview = self.build_surah_commit_preview(surah=None, preset="inshal")
        return {
            "pr_title": pr_title,
            "scope": scope,
            "markdown": "\n".join(lines) + "\n",
            "commit_message": commit_preview["commit_message"],
            "stats": {
                "total": total,
                "fixed": fixed,
                "branch_fixed": prog["branch_fixed"],
                "merged_fixed": prog["merged_fixed"],
                "remaining": prog["remaining"],
                "false_report": prog["false_report"],
                "percent": pct,
                "baseline_sha": self.baseline_sha,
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
