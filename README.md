# Quran Fix Workbench

A local web browser, proofreading editor, and **PR review workspace** for maintaining the Dhivehi Quran translation in [`kudanai/Quran-Translation`](https://github.com/kudanai/Quran-Translation) against the authoritative PDFs from [The President's Office of Maldives](https://presidency.gov.mv/quran/).

Instead of manually scrolling through multi-dozen-page PDFs to locate a single ayah and squinting across windows, the workbench automatically indexes all 114 Presidency PDFs, crops any ayah at high resolution, highlights likely Thaana differences, supports selectable review presets (including the 463-issue [`inshal.dev`](https://inshal.dev/quran/marked/scanned_marked_verses.json) campaign), tracks merged vs. branch fixes across split PRs, composes per-surah commits, and lets reviewers verify GitHub PRs verse-by-verse.

---

## Features

- **Full Quran Browser + Selectable Queue Presets**:
  - **Full Browser (All 114 Surahs)**: Browse all 6,236 ayahs with expandable per-surah ayah grids and instant full-text search in Dhivehi/Arabic across `master_dv.divehi.txt`.
  - **Preset: `inshal.dev` Marked Fixes (463)**: Filter by `Remaining`, `This PR`, `Merged`, `False`, or `All`.
  - **Preset: Custom Verse List**: Paste any verse list (`4:10, 4:17, 5:4-6` or JSON) for ad-hoc review sessions.
- **Exact Ayah Cropping & Full-Page PDF Navigator**: Automatically crops any ayah in **Translation** or **Arabic + Translation** modes (handling multi-page ayahs like `2:282`, page-boundary splits like `4:153`, combined blocks like `4:150–151`, and Surah 1's inline layout), plus interactive **Full Page** browsing with clickable ayah overlays.
- **Split-PR Campaign Tracking Across Merged PRs (Zero Extra Files in Repo)**:
  - Uses the historical `dev` baseline commit SHA (`c103113b654668082e9fd7498a36a501c6f8188a`, pre-PR #61) to classify every `inshal.dev` issue as **Merged** (`baseline..dev`), **Fixed in This PR** (`dev..working_tree`), **False Report** (parsed from `False-Report:` git commit trailers and legacy notes across `baseline..HEAD`), or **Remaining**.
  - **Per-Surah Commit & Split-PR Helper**: Composes Conventional Commit messages (`fix(surah-4): update translation for An-Nisa' (inshal.dev issues)`) with structured `False-Report:` trailers, safely commits `master_dv.divehi.txt` directly in repo mode, and generates scoped **This PR Only (Split PR)** or **Full Campaign** markdown.
- **Dedicated PR Review Workspace**:
  - Load any GitHub PR (`#61`, URL, or Open PRs picker) or your local git branch diff.
  - Inspect each changed verse against its cropped Presidency PDF, word-level Base→Proposed diff, and automated Proposed-vs-PDF Thaana check.
  - Mark verses **Approved** (`a`), **Request Change** (`c`) with comment + optional RTL ```` ```suggestion ```` replacement, or **Flag**.
  - Export markdown review summaries or submit directly to GitHub (with inline line suggestions on `master_dv.divehi.txt`) via `gh`.
- **Safe Editing & Dhivehi Webfonts**:
  - Atomic writes preserving UTF-8 without BOM, CRLF (`\r\n`), trailing Tanzil `#` comments, and the exact 6,247-row count.
  - Uses `Tharujamaanu` (default) and `Faruma` hosted at [`fonts.hassaanmv.com`](https://fonts.hassaanmv.com/LLMs.txt).

---

## Quick Start (Local Python)

### 1. Prerequisites

- **Python 3.11+**
- **Poppler CLI utilities** (`pdftotext` and `pdftoppm`):
  - **macOS (Homebrew)**: `brew install poppler`
  - **Ubuntu / Debian**: `sudo apt install poppler-utils`
  - **Arch Linux**: `sudo pacman -S poppler`
  - **Windows**: Install Poppler (e.g. `winget install oschwartz10612.Poppler` or via WSL2) and ensure `pdftotext` / `pdftoppm` are on `PATH`.

### 2. Install Python dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Run the workbench

**Against a local `kudanai/Quran-Translation` checkout (recommended for committing to PR #61):**

```bash
python3 app.py --repo /path/to/Quran-Translation --open
```

**Standalone Draft mode** (auto-downloads `master_dv.divehi.txt` from the PR branch, saves edits to `.cache/draft_master_dv.divehi.txt`, and lets you export a `.patch`):

```bash
python3 app.py --port 5177 --open
```

You can also set or change the local repo path anytime inside **Settings** (gear icon, top right).

### 4. Optional: Pre-index all 84 marked surahs

By default, surah PDFs are downloaded from `presidency.gov.mv` and indexed on first visit (~1–2 seconds per surah) and cached permanently in `.cache/`. To pre-cache all 84 marked surahs up front so every marked verse opens instantaneously:

```bash
python3 scripts/preindex.py
```

Other options:
- `python3 scripts/preindex.py --all` — pre-index all 114 surahs
- `python3 scripts/preindex.py --sample` — pre-index the 7 representative test surahs (`1, 2, 4, 9, 19, 101, 112`)
- `python3 scripts/preindex.py --surahs 4,5,6` — pre-index specific surahs

---

## Quick Start (Docker)

No local Python or Poppler install required:

```bash
docker build -t quran-fix-workbench .

# Standalone mode (persists PDF/index cache in ./.cache):
docker run --rm -p 5177:5177 \
  -v "$(pwd)/.cache:/app/.cache" \
  quran-fix-workbench

# Direct editing against a local Quran-Translation checkout:
docker run --rm -p 5177:5177 \
  -v /path/to/Quran-Translation:/repo \
  -v "$(pwd)/.cache:/app/.cache" \
  -e QFW_REPO_PATH=/repo \
  quran-fix-workbench
```

Then open **http://127.0.0.1:5177**.

---

## CLI Options & Environment Variables

| Option | Env var | Default | Description |
| --- | --- | --- | --- |
| `--repo PATH` | `QFW_REPO_PATH` | *(standalone)* | Path to local `Quran-Translation` checkout |
| `--cache-dir PATH` | `QFW_CACHE_DIR` | `./.cache` | Directory for cached PDFs, indexes, renders, and review state |
| `--host HOST` | — | `127.0.0.1` | Host interface to bind |
| `--port PORT` | — | `5177` | Port to bind |
| `--open` | — | `false` | Automatically open browser on startup |

---

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+S` / `Cmd+S` | Save current verse fix |
| `Ctrl+Enter` / `Cmd+Enter` | Save fix and jump to next verse in queue |
| `j` / `k` | Next / Previous verse in queue (outside text inputs) |
| `/` or `g` | Focus quick-jump input (e.g. `4:10`, `2:282`, `s19`) |
| `1` / `2` / `3` | Switch view: Translation / Arabic + Translation / Full Page |
| `[` / `]` | Previous / Next PDF page in Full Page view |
| `f` | Mark or clear False Report on current verse (Browse & Edit) |
| `a` / `c` | Approve / Request Change on verse (PR Review mode) |
| `?` | Open shortcuts reference |
| `Esc` | Close modal or blur active input |

---

## How the PDF Indexer & Diff Assist Work

- The Presidency PDFs (`presidency.gov.mv/quran/sura/{1..114}.pdf`) were typeset in Adobe InDesign CS with embedded `Faruma` (Dhivehi), `NaskhTraditionalMT-Bold` (ayah numbers + embedded Arabic words), and `HQPB1..5` (Quranic Arabic).
- `quran_workbench/pdf_indexer.py` parses `pdftotext -bbox-layout` XML, decodes `NaskhTraditionalMT-Bold` ayah markers (`©...™`), separates Arabic and translation word streams before horizontal line clustering, filters off-frame clipped InDesign `HQPB` overflow layers, and builds a chronological line stream so multi-page ayahs and page-boundary splits segment cleanly.
- Because `NaskhTraditionalMT-Bold` uses legacy glyph encodings for embedded Arabic words, `quran_workbench/diff_assist.py` compares **Thaana consonant skeletons only** and marks embedded Arabic tokens in blue so proofreaders always verify Arabic words and punctuation directly against the cropped PDF image.

---

## Project Structure

```text
├── app.py                        # Flask server + REST API + WSGI create_app()
├── quran_workbench/
│   ├── surah_meta.py             # Metadata for all 114 surahs / 6,236 ayahs
│   ├── pdf_indexer.py            # PDF downloader, ayah boundary indexer, Pillow cropper
│   ├── diff_assist.py            # Thaana suspect-diff & word-level edit diff
│   ├── repo_store.py             # Safe CRLF writer, 3-way split-PR tracking, search, commits
│   └── pr_review.py              # GitHub PR / local branch diffing, verdicts & gh submission
├── static/
│   ├── index.html                # Workbench shell
│   ├── styles.css                # Archival proofreading theme (Paper / Dusk, RTL)
│   └── app.js                    # Queue, crop viewer, full-page overlays, RTL editor
├── scripts/
│   └── preindex.py               # Batch PDF downloader & pre-indexer CLI
├── tests/
│   └── test_workbench.py         # Unit & API integration tests
├── Dockerfile
├── requirements.txt
└── LICENSE
```

---

## Running Tests

```bash
# Optional on a fresh clone to run the PDF-backed tests:
python3 scripts/preindex.py --sample

python3 -m unittest discover -s tests -v
node --check static/app.js
```

## License

MIT — see [LICENSE](LICENSE).
