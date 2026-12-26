#!/usr/bin/env python3
"""Flask server for Quran Fix Workbench."""

from __future__ import annotations

import argparse
import os
import webbrowser
from pathlib import Path
from threading import Timer
from typing import Any

from flask import Flask, Response, jsonify, request, send_from_directory

from quran_workbench.diff_assist import analyze_thaana_diff, compute_word_diff
from quran_workbench.pdf_indexer import PAD_PRESETS, PDFIndexer
from quran_workbench.pr_review import DEFAULT_GITHUB_REPO, PRReviewManager
from quran_workbench.repo_store import RepoStore
from quran_workbench.surah_meta import SURAH_LIST, get_surah

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def create_app(
    cache_dir: Path | None = None,
    repo_path: Path | None = None,
) -> Flask:
    env_cache = os.environ.get("QFW_CACHE_DIR", "").strip()
    env_repo = os.environ.get("QFW_REPO_PATH", "").strip()
    resolved_cache = (
        Path(cache_dir)
        if cache_dir is not None
        else (Path(env_cache) if env_cache else BASE_DIR / ".cache")
    )
    resolved_repo = (
        Path(repo_path)
        if repo_path is not None
        else (Path(env_repo) if env_repo else None)
    )
    indexer = PDFIndexer(resolved_cache)
    store = RepoStore(resolved_cache, repo_path=resolved_repo)
    pr_manager = PRReviewManager(resolved_cache, store)

    app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
    app.config["JSON_AS_ASCII"] = False
    app.config["INDEXER"] = indexer
    app.config["STORE"] = store
    app.config["PR_MANAGER"] = pr_manager

    def _error(msg: str, status: int = 400):
        return jsonify({"ok": False, "error": msg}), status

    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/favicon.ico")
    def favicon():
        return ("", 204)

    @app.get("/api/bootstrap")
    def api_bootstrap():
        try:
            cache_status = indexer.get_cache_status()
            cached_set = set(cache_status["cached_surahs"])
            surahs = [{**s, "cached": s["number"] in cached_set} for s in SURAH_LIST]
            prog = store.build_progress_payload()
            changes = store.get_three_way_changes()
            return jsonify(
                {
                    "ok": True,
                    "mode_info": store.get_mode_info(),
                    "cache_status": {
                        "cached_count": cache_status["cached_count"],
                        "total_surahs": cache_status["total_surahs"],
                    },
                    "surahs": surahs,
                    "marked": prog,
                    "branch_changed_verses": [
                        f"{s}:{a}" for s, a in sorted(changes["branch_fixed"])
                    ],
                    "uncommitted_verses": [
                        f"{s}:{a}" for s, a in sorted(changes["uncommitted"])
                    ],
                    "last_verse": store.review_state.get("last_verse", "4:10"),
                }
            )
        except Exception as exc:
            return _error(str(exc), 500)

    @app.get("/api/search")
    def api_search():
        try:
            q = request.args.get("q", "").strip()
            surah_raw = request.args.get("surah")
            surah_num = int(surah_raw) if surah_raw and surah_raw.isdigit() else None
            limit = max(1, min(200, int(request.args.get("limit", "60"))))
            results = store.search_verses(q, surah=surah_num, limit=limit)
            return jsonify({"ok": True, "query": q, "results": results})
        except Exception as exc:
            return _error(str(exc), 500)

    @app.get("/api/ayah/<int:surah>/<int:ayah>")
    def api_ayah(surah: int, ayah: int):
        try:
            meta = get_surah(surah)
            if ayah < 1 or ayah > meta["ayah_count"]:
                return _error(f"Ayah {surah}:{ayah} out of range (1..{meta['ayah_count']})", 404)

            pad = request.args.get("pad", "normal")
            if pad not in PAD_PRESETS:
                pad = "normal"
            dpi = max(96, min(360, int(request.args.get("dpi", "220"))))

            verse = store.get_verse_details(surah, ayah)

            pdf_index = indexer.get_index(surah)
            entry = pdf_index["ayahs"].get(str(ayah))
            if not entry:
                return _error(f"Could not locate ayah {surah}:{ayah} in PDF index", 500)

            store.set_last_verse(surah, ayah)

            diff_info = analyze_thaana_diff(verse["current_text"], entry.get("thaana_lines", []))
            edit_diff = compute_word_diff(verse["base_text"], verse["current_text"])

            pdf_payload = {
                "pages": entry["pages"],
                "both_pages": entry["both_pages"],
                "mushaf_pages": entry["mushaf_pages"],
                "combined_ayahs": entry["combined_ayahs"],
                "interpolated": entry["interpolated"],
                "total_pdf_pages": pdf_index["total_pages"],
                "pdf_url": meta["pdf_url"],
                "dhivehi_slices": entry["dhivehi_slices"],
                "arabic_slices": entry["arabic_slices"],
                "both_slices": entry["both_slices"],
                "has_marker_box": entry.get("marker_box") is not None,
                "pad": pad,
                "dpi": dpi,
            }

            return jsonify(
                {
                    "ok": True,
                    "surah_meta": meta,
                    "verse": verse,
                    "pdf": pdf_payload,
                    "diff_assist": diff_info,
                    "edit_diff": edit_diff,
                }
            )
        except KeyError as exc:
            return _error(str(exc), 404)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.post("/api/diff-check/<int:surah>/<int:ayah>")
    def api_diff_check(surah: int, ayah: int):
        """Compare arbitrary proposed text (e.g., PR head_text) against the indexed PDF Thaana layer."""
        try:
            meta = get_surah(surah)
            if ayah < 1 or ayah > meta["ayah_count"]:
                return _error(f"Ayah {surah}:{ayah} out of range", 404)
            payload = request.get_json(silent=True) or {}
            text = payload.get("text", "")
            pdf_index = indexer.get_index(surah)
            entry = pdf_index["ayahs"].get(str(ayah))
            if not entry:
                return _error(f"No PDF index entry for {surah}:{ayah}", 404)
            diff_info = analyze_thaana_diff(text, entry.get("thaana_lines", []))
            return jsonify({"ok": True, "diff_assist": diff_info})
        except Exception as exc:
            return _error(str(exc), 500)

    @app.get("/api/crop/<int:surah>/<int:ayah>/<int:slice_idx>")
    def api_crop(surah: int, ayah: int, slice_idx: int):
        try:
            meta = get_surah(surah)
            if ayah < 1 or ayah > meta["ayah_count"]:
                return _error(f"Ayah {surah}:{ayah} out of range", 404)
            mode = request.args.get("mode", "translation")
            if mode not in ("translation", "both"):
                mode = "translation"
            pad = request.args.get("pad", "normal")
            pad_top, pad_bot = PAD_PRESETS.get(pad, PAD_PRESETS["normal"])
            dpi = max(96, min(360, int(request.args.get("dpi", "220"))))
            overlay = request.args.get("overlay", "0") in ("1", "true", "yes")

            pdf_index = indexer.get_index(surah)
            entry = pdf_index["ayahs"].get(str(ayah))
            if not entry:
                return _error(f"No PDF index entry for {surah}:{ayah}", 404)

            slices = entry["dhivehi_slices"] if mode == "translation" else entry["both_slices"]
            if not slices:
                slices = entry["dhivehi_slices"]
            if slice_idx < 0 or slice_idx >= len(slices):
                return _error(f"Slice index {slice_idx} out of range (0..{len(slices)-1})", 404)

            sl = slices[slice_idx]
            highlights: list[dict[str, Any]] = []

            mb = entry.get("marker_box")
            if surah == 1 and mb and mb["page"] == sl["page"]:
                highlights.append(
                    {
                        "page": mb["page"],
                        "x0": mb["x0"] - 3.0,
                        "y0": mb["y0"] - 2.0,
                        "x1": mb["x1"] + 3.0,
                        "y1": mb["y1"] + 2.0,
                        "fill": (245, 158, 11, 56),
                        "outline": (180, 83, 9, 175),
                    }
                )

            if overlay:
                verse = store.get_verse_details(surah, ayah)
                diff_info = analyze_thaana_diff(verse["current_text"], entry.get("thaana_lines", []))
                pw, _ph = pdf_index["page_dims"][str(sl["page"])]
                for dl in diff_info["pdf_diff_lines"]:
                    if dl["page"] == sl["page"]:
                        highlights.append(
                            {
                                "page": dl["page"],
                                "x0": 48.0,
                                "y0": dl["y0"] - 1.5,
                                "x1": pw - 48.0,
                                "y1": dl["y1"] + 1.5,
                                "fill": (245, 158, 11, 36),
                                "outline": (217, 119, 6, 120),
                            }
                        )

            img_bytes = indexer.crop_slice_bytes(
                surah=surah,
                page=sl["page"],
                y0_pt=sl["y0"],
                y1_pt=sl["y1"],
                x0_pt=sl["x0"],
                x1_pt=sl["x1"],
                dpi=dpi,
                pad_top=pad_top,
                pad_bot=pad_bot,
                highlight_boxes=highlights or None,
            )
            resp = Response(img_bytes, mimetype="image/png")
            resp.headers["Cache-Control"] = "no-store" if overlay else "private, max-age=300"
            return resp
        except Exception as exc:
            return _error(str(exc), 500)

    @app.get("/api/pdf/<int:surah>/page/<int:page>")
    def api_pdf_page(surah: int, page: int):
        try:
            get_surah(surah)
            dpi = max(96, min(300, int(request.args.get("dpi", "180"))))
            hl_raw = request.args.get("highlight_ayah")
            hl_ayah = int(hl_raw) if hl_raw and hl_raw.isdigit() else None
            img_bytes = indexer.render_full_page_bytes(surah, page, dpi=dpi, highlight_ayah=hl_ayah)
            resp = Response(img_bytes, mimetype="image/png")
            resp.headers["Cache-Control"] = "private, max-age=300"
            return resp
        except ValueError as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.get("/api/pdf/<int:surah>/page/<int:page>/layout")
    def api_pdf_page_layout(surah: int, page: int):
        try:
            get_surah(surah)
            layout = indexer.get_page_layout(surah, page)
            return jsonify({"ok": True, **layout})
        except ValueError as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.put("/api/verse/<int:surah>/<int:ayah>")
    def api_save_verse(surah: int, ayah: int):
        try:
            get_surah(surah)
            payload = request.get_json(silent=True) or {}
            text = payload.get("text", "")
            apply_paired = bool(payload.get("apply_to_paired", False))

            paired: list[int] | None = None
            if apply_paired:
                pdf_index = indexer.get_index(surah)
                entry = pdf_index["ayahs"].get(str(ayah))
                if entry and len(entry["combined_ayahs"]) > 1:
                    paired = entry["combined_ayahs"]

            verse = store.save_verse(surah, ayah, text, paired_ayahs=paired)
            pdf_index = indexer.get_index(surah)
            entry = pdf_index["ayahs"].get(str(ayah), {})
            diff_info = analyze_thaana_diff(verse["current_text"], entry.get("thaana_lines", []))
            edit_diff = compute_word_diff(verse["base_text"], verse["current_text"])
            prog = store.build_progress_payload()
            changes = store.get_three_way_changes()

            return jsonify(
                {
                    "ok": True,
                    "verse": verse,
                    "updated_ayahs": paired if paired else [ayah],
                    "diff_assist": diff_info,
                    "edit_diff": edit_diff,
                    "progress": {
                        "total": prog["total"],
                        "fixed": prog["fixed"],
                        "branch_fixed": prog["branch_fixed"],
                        "merged_fixed": prog["merged_fixed"],
                        "false_report": prog["false_report"],
                        "remaining": prog["remaining"],
                        "percent": prog["percent"],
                    },
                    "branch_changed_verses": [
                        f"{s}:{a}" for s, a in sorted(changes["branch_fixed"])
                    ],
                    "uncommitted_verses": [
                        f"{s}:{a}" for s, a in sorted(changes["uncommitted"])
                    ],
                    "marked": prog,
                }
            )
        except (ValueError, KeyError) as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.post("/api/verse/<int:surah>/<int:ayah>/revert")
    def api_revert_verse(surah: int, ayah: int):
        try:
            get_surah(surah)
            payload = request.get_json(silent=True) or {}
            apply_paired = bool(payload.get("apply_to_paired", False))
            paired: list[int] | None = None
            if apply_paired:
                pdf_index = indexer.get_index(surah)
                entry = pdf_index["ayahs"].get(str(ayah))
                if entry and len(entry["combined_ayahs"]) > 1:
                    paired = entry["combined_ayahs"]
            verse = store.revert_verse(surah, ayah, paired_ayahs=paired)
            pdf_index = indexer.get_index(surah)
            entry = pdf_index["ayahs"].get(str(ayah), {})
            diff_info = analyze_thaana_diff(verse["current_text"], entry.get("thaana_lines", []))
            edit_diff = compute_word_diff(verse["base_text"], verse["current_text"])
            prog = store.build_progress_payload()
            changes = store.get_three_way_changes()
            return jsonify(
                {
                    "ok": True,
                    "verse": verse,
                    "diff_assist": diff_info,
                    "edit_diff": edit_diff,
                    "branch_changed_verses": [
                        f"{s}:{a}" for s, a in sorted(changes["branch_fixed"])
                    ],
                    "uncommitted_verses": [
                        f"{s}:{a}" for s, a in sorted(changes["uncommitted"])
                    ],
                    "marked": prog,
                }
            )
        except (ValueError, KeyError) as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.post("/api/review/<int:surah>/<int:ayah>")
    def api_review_verse(surah: int, ayah: int):
        try:
            get_surah(surah)
            payload = request.get_json(silent=True) or {}
            status = payload.get("status", "remaining")
            note = payload.get("note", "")
            verse = store.set_review_status(surah, ayah, status=status, note=note)
            prog = store.build_progress_payload()
            return jsonify({"ok": True, "verse": verse, "marked": prog})
        except (ValueError, KeyError) as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.post("/api/settings")
    def api_settings():
        try:
            payload = request.get_json(silent=True) or {}
            repo_str = payload.get("repo_path") if "repo_path" in payload else None
            baseline_sha = payload.get("baseline_sha") if "baseline_sha" in payload else None
            mode_info = store.set_repo_path(repo_str, baseline_sha=baseline_sha)
            prog = store.build_progress_payload()
            return jsonify({"ok": True, "mode_info": mode_info, "marked": prog})
        except ValueError as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.post("/api/issues/refresh")
    def api_issues_refresh():
        try:
            store.load_issues(refresh=True)
            prog = store.build_progress_payload()
            return jsonify({"ok": True, "marked": prog})
        except Exception as exc:
            return _error(f"Failed to refresh issues from inshal.dev: {exc}", 502)

    @app.post("/api/cache/prefetch/<int:surah>")
    def api_cache_prefetch(surah: int):
        try:
            get_surah(surah)
            idx = indexer.get_index(surah)
            return jsonify(
                {
                    "ok": True,
                    "surah": surah,
                    "total_pages": idx["total_pages"],
                    "interpolated_count": idx["interpolated_count"],
                    "cache_status": indexer.get_cache_status(),
                }
            )
        except KeyError as exc:
            return _error(str(exc), 404)
        except Exception as exc:
            return _error(f"Failed to cache/index surah {surah}: {exc}", 502)

    @app.get("/api/git/commit-preview")
    def api_git_commit_preview():
        try:
            surah_raw = request.args.get("surah")
            surah_num = int(surah_raw) if surah_raw and surah_raw.isdigit() else None
            preset = request.args.get("preset", "inshal")
            preview = store.build_surah_commit_preview(surah=surah_num, preset=preset)
            return jsonify({"ok": True, **preview})
        except Exception as exc:
            return _error(str(exc), 500)

    @app.post("/api/git/commit")
    def api_git_commit():
        try:
            payload = request.get_json(silent=True) or {}
            msg = payload.get("message", "")
            res = store.git_commit_master(msg)
            prog = store.build_progress_payload()
            return jsonify({"ok": True, **res, "marked": prog, "mode_info": store.get_mode_info()})
        except ValueError as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.get("/api/export/pr-summary")
    def api_export_pr_summary():
        try:
            scope = request.args.get("scope", "branch")
            if scope not in ("branch", "campaign"):
                scope = "branch"
            return jsonify({"ok": True, **store.build_pr_markdown(scope=scope)})
        except Exception as exc:
            return _error(str(exc), 500)

    @app.get("/api/export/patch")
    def api_export_patch():
        try:
            patch_text = store.build_unified_diff()
            download = request.args.get("download", "0") in ("1", "true", "yes")
            headers = {}
            if download:
                headers["Content-Disposition"] = 'attachment; filename="quran-fixes.patch"'
            return Response(patch_text, mimetype="text/x-diff; charset=utf-8", headers=headers)
        except Exception as exc:
            return _error(str(exc), 500)

    # --- PR Review Workspace API ---

    @app.get("/api/pr-review/open")
    def api_pr_review_open():
        try:
            repo_slug = request.args.get("repo", DEFAULT_GITHUB_REPO).strip() or DEFAULT_GITHUB_REPO
            prs = pr_manager.list_open_prs(repo_slug=repo_slug)
            return jsonify({"ok": True, "repo": repo_slug, "prs": prs})
        except Exception as exc:
            return _error(f"Could not fetch open PRs: {exc}", 502)

    @app.post("/api/pr-review/load")
    def api_pr_review_load():
        try:
            payload = request.get_json(silent=True) or {}
            source = payload.get("source", "github")
            if source == "local":
                base_ref = payload.get("base_ref") or None
                data = pr_manager.load_local_branch_review(base_ref=base_ref)
            else:
                pr_ref = payload.get("pr_ref", "")
                repo_slug = payload.get("repo", DEFAULT_GITHUB_REPO).strip() or DEFAULT_GITHUB_REPO
                data = pr_manager.load_github_pr(pr_ref, default_repo=repo_slug)
            return jsonify({"ok": True, "pr": data})
        except ValueError as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(f"Could not load PR diff: {exc}", 502)

    @app.post("/api/pr-review/verdict")
    def api_pr_review_verdict():
        try:
            payload = request.get_json(silent=True) or {}
            review_key = payload.get("review_key", "")
            if not review_key:
                return _error("review_key is required", 400)
            surah = int(payload["surah"])
            ayah = int(payload["ayah"])
            verdict = payload.get("verdict", "pending")
            comment = payload.get("comment", "")
            suggestion = payload.get("suggestion", "")
            state = pr_manager.save_verse_verdict(
                review_key=review_key,
                surah=surah,
                ayah=ayah,
                verdict=verdict,
                comment=comment,
                suggestion=suggestion,
            )
            return jsonify({"ok": True, "state": state})
        except (ValueError, KeyError) as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    @app.post("/api/pr-review/export")
    def api_pr_review_export():
        try:
            payload = request.get_json(silent=True) or {}
            source = payload.get("source", "github")
            summary_note = payload.get("summary_note", "")
            if source == "local":
                pr_data = pr_manager.load_local_branch_review(base_ref=payload.get("base_ref") or None)
            else:
                repo_slug = payload.get("repo", DEFAULT_GITHUB_REPO).strip() or DEFAULT_GITHUB_REPO
                pr_data = pr_manager.load_github_pr(payload.get("pr_ref", ""), default_repo=repo_slug)
            export = pr_manager.build_review_export(pr_data, summary_note=summary_note)
            return jsonify({"ok": True, **export, "counts": pr_data["counts"]})
        except Exception as exc:
            return _error(str(exc), 400)

    @app.post("/api/pr-review/submit")
    def api_pr_review_submit():
        try:
            payload = request.get_json(silent=True) or {}
            pr_ref = payload.get("pr_ref", "")
            event = payload.get("event", "COMMENT")
            summary_note = payload.get("summary_note", "")
            include_inline = bool(payload.get("include_inline", True))
            res = pr_manager.submit_github_review(
                pr_ref=pr_ref,
                event=event,
                summary_note=summary_note,
                include_inline=include_inline,
            )
            return jsonify({"ok": True, **res})
        except ValueError as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(str(exc), 500)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Quran Fix Workbench local server")
    parser.add_argument("--repo", type=Path, default=None, help="Path to local Quran-Translation repo checkout")
    parser.add_argument("--port", type=int, default=5177, help="Port to bind (default: 5177)")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Cache directory path")
    parser.add_argument("--open", action="store_true", help="Open browser automatically on startup")
    args = parser.parse_args()

    app = create_app(cache_dir=args.cache_dir, repo_path=args.repo)
    url = f"http://{args.host}:{args.port}"
    print(f"Quran Fix Workbench running at {url}")
    mode_info = app.config["STORE"].get_mode_info()
    print(f"  Mode: {mode_info['mode']} ({mode_info['write_path']})")
    if args.open:
        Timer(0.6, lambda: webbrowser.open(url)).start()
    app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
