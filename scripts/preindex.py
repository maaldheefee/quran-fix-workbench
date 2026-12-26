#!/usr/bin/env python3
"""Pre-download and pre-index Presidency Quran PDFs for instant local proofreading."""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from quran_workbench.pdf_indexer import PDFIndexer
from quran_workbench.repo_store import RepoStore

SAMPLE_SURAHS = [1, 2, 4, 9, 19, 101, 112]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Pre-download and pre-index Presidency Quran PDFs into .cache/"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--marked",
        action="store_true",
        default=True,
        help="Pre-index all surahs with marked issues on inshal.dev (default, 84 surahs)",
    )
    group.add_argument(
        "--all",
        action="store_true",
        help="Pre-index all 114 surahs",
    )
    group.add_argument(
        "--sample",
        action="store_true",
        help="Pre-index the 7 representative test surahs (1, 2, 4, 9, 19, 101, 112)",
    )
    group.add_argument(
        "--surahs",
        type=str,
        default=None,
        help="Comma-separated list of surah numbers (e.g. 4,5,6)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Concurrent download/index workers (default: 4)",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Rebuild JSON indexes even if already cached",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=ROOT_DIR / ".cache",
        help="Cache directory path (default: ./.cache)",
    )
    args = parser.parse_args()

    cache_dir = args.cache_dir.expanduser().resolve()
    indexer = PDFIndexer(cache_dir)
    store = RepoStore(cache_dir)

    if args.surahs:
        surahs = sorted({int(x.strip()) for x in args.surahs.split(",") if x.strip()})
    elif args.all:
        surahs = list(range(1, 115))
    elif args.sample:
        surahs = list(SAMPLE_SURAHS)
    else:
        issues = store.get_issues_map()
        surahs = sorted(issues.keys())

    print(f"Pre-indexing {len(surahs)} surah(s) into {cache_dir} with {args.workers} worker(s)...")

    def _work(s: int) -> tuple[int, int, int]:
        idx = indexer.get_index(s, rebuild=args.rebuild)
        return s, idx["total_pages"], idx["interpolated_count"]

    ok = 0
    failed: list[tuple[int, str]] = []
    interpolated: list[tuple[int, int]] = []

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(_work, s): s for s in surahs}
        for fut in as_completed(futures):
            s = futures[fut]
            try:
                _, pages, ic = fut.result()
                ok += 1
                if ic:
                    interpolated.append((s, ic))
                print(f"  [{ok:>3}/{len(surahs)}] Surah {s:>3}: {pages:>2} page(s)" + (f" ({ic} interpolated)" if ic else ""))
            except Exception as exc:
                failed.append((s, str(exc)))
                print(f"  [ERR] Surah {s:>3}: {exc}", file=sys.stderr)

    print(f"\nFinished: {ok}/{len(surahs)} indexed, {len(failed)} failed.")
    if interpolated:
        print(f"Interpolated ayahs: {sorted(interpolated)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
