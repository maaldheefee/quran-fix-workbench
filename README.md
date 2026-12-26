# Quran Fix Workbench

A local web proofreading workbench for reviewing and fixing Dhivehi Quran translation issues tracked in [`kudanai/Quran-Translation` PR #61](https://github.com/kudanai/Quran-Translation/pull/61) against the authoritative PDFs from [The President's Office of Maldives](https://presidency.gov.mv/quran/) and the marked issue list at [`inshal.dev`](https://inshal.dev/quran/marked/scanned_marked_verses.json).

Instead of manually scrolling through multi-dozen-page PDFs to locate a single ayah and squinting across windows, the workbench automatically indexes the official Presidency PDFs, crops the exact ayah at high resolution, highlights likely Thaana differences, and writes fixes safely back into `master_dv.divehi.txt`.

---

## Features

- **Exact Ayah Cropping**: Automatically locates and crops any ayah from the official `presidency.gov.mv/quran/sura/{1..114}.pdf` files in **Translation** or **Arabic + Translation** modes — handling multi-page ayahs (e.g. `2:282`), page-boundary splits (e.g. `4:153`), combined PDF translation blocks (e.g. `4:150–151`), and Surah 1's inline paragraph layout.
- **Interactive Full-Page PDF Navigator**: Switch to **Full Page** mode to step through pages (`[` / `]`) with clickable ayah bounding-box overlays and quick-jump chips.
- **Suspect Thaana Diff Assist**: Compares `master_dv.divehi.txt` Thaana consonant skeletons against the PDF's Faruma text layer to flag likely mismatch tokens (and optionally tint suspect lines on the PDF crop), while tagging embedded Arabic words for visual inspection against the PDF image.
- **Safe Editing for `master_dv.divehi.txt`**:
  - Atomic writes (`temp file + os.replace`).
  - Preserves UTF-8 **without BOM**, exact **CRLF (`\r\n`)** line endings, trailing Tanzil `#` comment lines, and the exact **6,247-row** invariant.
  - Rejects embedded newlines and empty edits.
  - Includes one-click inserts for `،`, `؟`, and the repo's exact `اللَّه` sequence (`\u0627\u0644\u0644\u0651\u064e\u0647`), plus paired-ayah sync for combined PDF translations.
- **Dhivehi Webfonts**: Uses `Tharujamaanu` (default, built for mixed Thaana + vocalized Arabic) and `Faruma` (matching the Presidency PDF typeface) hosted at [`fonts.hassaanmv.com`](https://fonts.hassaanmv.com/LLMs.txt), switchable right in the editor toolbar.
- **PR #61 Progress & Export**: Detects fixed verses via git merge-base diff (mirroring `scripts/inshal_progress.py`), tracks false reports, and exports PR-ready progress markdown, commit messages, and unified `.patch` files.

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
| `f` | Mark or clear False Report on current verse |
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
│   └── repo_store.py             # Safe CRLF master_dv writer, git progress & PR export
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
