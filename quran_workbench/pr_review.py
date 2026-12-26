"""PR Review workspace backend: GitHub PR / local branch diffing, review verdicts, and gh submission."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from .diff_assist import compute_word_diff
from .repo_store import RepoStore, parse_master_bytes
from .surah_meta import SURAH_META

DEFAULT_GITHUB_REPO = "kudanai/Quran-Translation"
PR_URL_RE = re.compile(
    r"(?:https?://github\.com/)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(\d+)"
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def parse_pr_reference(raw: str, default_repo: str = DEFAULT_GITHUB_REPO) -> tuple[str, int]:
    """Parse '#61', '61', 'owner/repo#61', or full GitHub PR URL into (owner/repo, number)."""
    s = (raw or "").strip()
    m = PR_URL_RE.search(s)
    if m:
        return m.group(1), int(m.group(2))
    m2 = re.fullmatch(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)", s)
    if m2:
        return m2.group(1), int(m2.group(2))
    m3 = re.fullmatch(r"#?(\d+)", s)
    if m3:
        return default_repo, int(m3.group(1))
    raise ValueError(f"Could not parse PR reference: {raw!r} (use e.g. #61 or full GitHub PR URL)")


class PRReviewManager:
    """Loads GitHub PRs or local branch diffs, persists verse verdicts, and submits reviews."""

    def __init__(self, cache_dir: Path, store: RepoStore) -> None:
        self.cache_dir = Path(cache_dir)
        self.store = store
        self.pr_blob_dir = self.cache_dir / "pr_blobs"
        self.reviews_dir = self.cache_dir / "pr_reviews"
        self.pr_blob_dir.mkdir(parents=True, exist_ok=True)
        self.reviews_dir.mkdir(parents=True, exist_ok=True)

    def _has_gh(self) -> bool:
        return shutil.which("gh") is not None

    def _gh_api_json(self, endpoint: str) -> Any:
        if self._has_gh():
            try:
                out = subprocess.check_output(
                    ["gh", "api", endpoint],
                    text=True,
                    encoding="utf-8",
                    stderr=subprocess.PIPE,
                    timeout=30,
                )
                return json.loads(out)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                pass
        resp = requests.get(
            f"https://api.github.com/{endpoint.lstrip('/')}",
            headers={"Accept": "application/vnd.github+json"},
            timeout=25,
        )
        resp.raise_for_status()
        return resp.json()

    def _fetch_raw_master_at_sha(self, repo_slug: str, sha: str) -> bytes:
        safe_name = f"{repo_slug.replace('/', '__')}__{sha}_master_dv.divehi.txt"
        cached = self.pr_blob_dir / safe_name
        if cached.exists() and cached.stat().st_size > 1000:
            return cached.read_bytes()
        url = f"https://raw.githubusercontent.com/{repo_slug}/{sha}/master_dv.divehi.txt"
        resp = requests.get(url, timeout=30)
        resp.raise_for_status()
        cached.write_bytes(resp.content)
        return resp.content

    def list_open_prs(self, repo_slug: str = DEFAULT_GITHUB_REPO) -> list[dict[str, Any]]:
        data = self._gh_api_json(f"repos/{repo_slug}/pulls?state=open&per_page=30")
        prs: list[dict[str, Any]] = []
        for pr in data:
            prs.append(
                {
                    "number": pr["number"],
                    "title": pr["title"],
                    "author": (pr.get("user") or {}).get("login", ""),
                    "head_ref": (pr.get("head") or {}).get("ref", ""),
                    "base_ref": (pr.get("base") or {}).get("ref", ""),
                    "html_url": pr.get("html_url", ""),
                    "updated_at": pr.get("updated_at", ""),
                    "repo": repo_slug,
                }
            )
        return prs

    def _review_file_path(self, review_key: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", review_key)
        return self.reviews_dir / f"{safe}.json"

    def load_review_state(self, review_key: str) -> dict[str, Any]:
        p = self._review_file_path(review_key)
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pass
        return {"review_key": review_key, "verdicts": {}, "summary_note": ""}

    def save_verse_verdict(
        self,
        review_key: str,
        surah: int,
        ayah: int,
        verdict: str,
        comment: str = "",
        suggestion: str = "",
    ) -> dict[str, Any]:
        if verdict not in ("pending", "approved", "changes_requested", "flagged"):
            raise ValueError("verdict must be pending, approved, changes_requested, or flagged")
        if "\n" in suggestion or "\r" in suggestion:
            raise ValueError("Suggested verse replacement must be a single line")
        state = self.load_review_state(review_key)
        vid = f"{surah}:{ayah}"
        if verdict == "pending" and not comment.strip() and not suggestion.strip():
            state["verdicts"].pop(vid, None)
        else:
            state["verdicts"][vid] = {
                "verdict": verdict,
                "comment": comment.strip(),
                "suggestion": suggestion.strip(),
                "updated_at": _utc_now_iso(),
            }
        _atomic_write_json(self._review_file_path(review_key), state)
        return state

    def _build_diff_items(
        self,
        base_parsed: dict[str, Any],
        head_parsed: dict[str, Any],
        review_state: dict[str, Any],
    ) -> list[dict[str, Any]]:
        try:
            issues_map = self.store.get_issues_map()
            marked_set = {(s, a) for s, ayahs in issues_map.items() for a in ayahs}
        except Exception:
            marked_set = set()

        verdicts = review_state.get("verdicts", {})
        items: list[dict[str, Any]] = []
        for (s, a), head_text in head_parsed["verses"].items():
            base_text = base_parsed["verses"].get((s, a), "")
            if base_text == head_text:
                continue
            vid = f"{s}:{a}"
            v_info = verdicts.get(vid, {})
            line_num = head_parsed["line_index"][(s, a)] + 1  # 1-indexed line in master_dv.divehi.txt
            items.append(
                {
                    "surah": s,
                    "ayah": a,
                    "english_name": SURAH_META.get(s, {}).get("english_name", f"Surah {s}"),
                    "line_number": line_num,
                    "base_text": base_text,
                    "head_text": head_text,
                    "word_diff": compute_word_diff(base_text, head_text),
                    "in_inshal_preset": (s, a) in marked_set,
                    "verdict": v_info.get("verdict", "pending"),
                    "comment": v_info.get("comment", ""),
                    "suggestion": v_info.get("suggestion", ""),
                }
            )
        return items

    def _summarize_counts(self, items: list[dict[str, Any]]) -> dict[str, int]:
        counts = {"total": len(items), "approved": 0, "changes_requested": 0, "flagged": 0, "pending": 0}
        for it in items:
            v = it["verdict"]
            if v in counts:
                counts[v] += 1
        return counts

    def load_github_pr(
        self, pr_ref: str, default_repo: str = DEFAULT_GITHUB_REPO
    ) -> dict[str, Any]:
        repo_slug, pr_num = parse_pr_reference(pr_ref, default_repo=default_repo)
        pr = self._gh_api_json(f"repos/{repo_slug}/pulls/{pr_num}")
        base_sha = pr["base"]["sha"]
        head_sha = pr["head"]["sha"]
        base_repo = (pr["base"].get("repo") or {}).get("full_name", repo_slug)
        head_repo = (pr["head"].get("repo") or {}).get("full_name", repo_slug)

        base_raw = self._fetch_raw_master_at_sha(base_repo, base_sha)
        head_raw = self._fetch_raw_master_at_sha(head_repo, head_sha)
        base_parsed = parse_master_bytes(base_raw)
        head_parsed = parse_master_bytes(head_raw)

        review_key = f"gh__{repo_slug.replace('/', '__')}__pr_{pr_num}"
        review_state = self.load_review_state(review_key)
        items = self._build_diff_items(base_parsed, head_parsed, review_state)

        return {
            "source": "github",
            "review_key": review_key,
            "repo": repo_slug,
            "pr_number": pr_num,
            "title": pr.get("title", f"PR #{pr_num}"),
            "author": (pr.get("user") or {}).get("login", ""),
            "state": pr.get("state", ""),
            "html_url": pr.get("html_url", ""),
            "base_ref": pr["base"].get("ref", ""),
            "base_sha": base_sha,
            "head_ref": pr["head"].get("ref", ""),
            "head_sha": head_sha,
            "can_submit_gh": self._has_gh(),
            "counts": self._summarize_counts(items),
            "items": items,
        }

    def load_local_branch_review(self, base_ref: str | None = None) -> dict[str, Any]:
        """Load diff between current local branch (working tree) and merge-base."""
        cur_parsed = self.store.load_current_parsed()
        if base_ref and self.store.mode == "repo" and self.store.git_info["is_git"]:
            base_parsed = self.store._load_git_blob_parsed(base_ref)
            if base_parsed is None:
                raise ValueError(f"Could not read master_dv.divehi.txt at ref {base_ref!r}")
            base_label = base_ref
        else:
            base_parsed = self.store.load_base_parsed()
            base_label = self.store.git_info.get("merge_base_name") or "base"

        branch_name = self.store.git_info.get("branch") or self.store.mode
        review_key = f"local__{branch_name}__{base_label}"
        review_state = self.load_review_state(review_key)
        items = self._build_diff_items(base_parsed, cur_parsed, review_state)

        return {
            "source": "local",
            "review_key": review_key,
            "repo": str(self.store.repo_path) if self.store.repo_path else "standalone",
            "pr_number": None,
            "title": f"Local Review: {base_label}..{branch_name}",
            "author": "local",
            "state": "local",
            "html_url": "",
            "base_ref": base_label,
            "base_sha": self.store.git_info.get("merge_base") or "",
            "head_ref": branch_name,
            "head_sha": "working-tree",
            "can_submit_gh": False,
            "counts": self._summarize_counts(items),
            "items": items,
        }

    def build_review_export(self, pr_data: dict[str, Any], summary_note: str = "") -> dict[str, Any]:
        """Build copyable markdown review summary AND structured GitHub inline review payload."""
        items = pr_data["items"]
        counts = pr_data["counts"]
        lines = [
            f"## PDF Verification Review — {pr_data['title']}",
            "",
            f"- **Verified Approved**: {counts['approved']} / {counts['total']}",
            f"- **Changes Requested**: {counts['changes_requested']}",
            f"- **Flagged / Needs Second Look**: {counts['flagged']}",
            f"- **Pending**: {counts['pending']}",
            "",
        ]
        if summary_note.strip():
            lines += [summary_note.strip(), ""]

        gh_comments: list[dict[str, Any]] = []
        notes_section: list[str] = []

        for it in items:
            if it["verdict"] not in ("changes_requested", "flagged") and not it["comment"] and not it["suggestion"]:
                continue
            s, a = it["surah"], it["ayah"]
            badge = "Changes requested" if it["verdict"] == "changes_requested" else it["verdict"].title()
            comment_parts: list[str] = []
            if it["comment"]:
                comment_parts.append(it["comment"])
            if it["suggestion"]:
                suggested_line = f"{s}|{a}|{it['suggestion']}"
                comment_parts.append(f"```suggestion\n{suggested_line}\n```")
            body = "\n\n".join(comment_parts) or f"Flagged `{s}:{a}` during Presidency PDF verification."

            notes_section.append(f"### `{s}:{a}` ({it['english_name']}) — {badge}\n\n{body}\n")
            gh_comments.append(
                {
                    "path": "master_dv.divehi.txt",
                    "line": it["line_number"],
                    "side": "RIGHT",
                    "body": body,
                }
            )

        if notes_section:
            lines.append("## Verse-by-Verse Notes")
            lines.append("")
            lines.extend(notes_section)

        markdown = "\n".join(lines).strip() + "\n"
        return {
            "markdown": markdown,
            "inline_comments_count": len(gh_comments),
            "gh_payload": {
                "commit_id": pr_data.get("head_sha") or "",
                "body": summary_note.strip() or f"Verified {counts['approved']}/{counts['total']} changed verses against official Presidency PDFs.",
                "comments": gh_comments,
            },
        }

    def submit_github_review(
        self,
        pr_ref: str,
        event: str = "COMMENT",
        summary_note: str = "",
        include_inline: bool = True,
    ) -> dict[str, Any]:
        """Submit a GitHub PR review (COMMENT / APPROVE / REQUEST_CHANGES) via gh CLI."""
        if event not in ("COMMENT", "APPROVE", "REQUEST_CHANGES"):
            raise ValueError("event must be COMMENT, APPROVE, or REQUEST_CHANGES")
        if not self._has_gh():
            raise RuntimeError("GitHub CLI (gh) is not installed on this machine")

        pr_data = self.load_github_pr(pr_ref)
        export = self.build_review_export(pr_data, summary_note=summary_note)
        payload: dict[str, Any] = {
            "commit_id": pr_data["head_sha"],
            "event": event,
            "body": export["markdown"] if not include_inline else export["gh_payload"]["body"],
        }
        if include_inline and export["gh_payload"]["comments"]:
            payload["comments"] = export["gh_payload"]["comments"]

        endpoint = f"repos/{pr_data['repo']}/pulls/{pr_data['pr_number']}/reviews"
        proc = subprocess.run(
            ["gh", "api", "--method", "POST", endpoint, "--input", "-"],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"gh review submission failed: {proc.stderr.strip() or proc.stdout.strip()}")
        resp = json.loads(proc.stdout)
        return {
            "review_id": resp.get("id"),
            "html_url": resp.get("html_url", pr_data["html_url"]),
            "state": resp.get("state", event),
            "inline_comments": len(payload.get("comments", [])),
        }
