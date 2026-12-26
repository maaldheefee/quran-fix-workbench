"""Automated test suite for Quran Fix Workbench."""

from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app import create_app
from quran_workbench.diff_assist import analyze_thaana_diff, compute_word_diff
from quran_workbench.pdf_indexer import PDFIndexer
from quran_workbench.pr_review import PRReviewManager, parse_pr_reference
from quran_workbench.repo_store import RepoStore, parse_false_reports_from_log
from quran_workbench.surah_meta import SURAH_LIST, SURAH_META, TOTAL_AYAHS

PROJECT_DIR = Path(__file__).resolve().parent.parent
SEED_CACHE = PROJECT_DIR / ".cache"
SEEDED_SURAHS = {
    1: 7,
    2: 286,
    4: 176,
    9: 129,
    19: 98,
    101: 11,
    112: 4,
}


def _has_seeded_pdfs() -> bool:
    return all((SEED_CACHE / "pdfs" / f"sura_{s}.pdf").exists() for s in SEEDED_SURAHS)


def _has_seeded_master() -> bool:
    return (SEED_CACHE / "master_dv.divehi.txt").exists() and (
        SEED_CACHE / "scanned_marked_verses.json"
    ).exists()


class TestSurahMeta(unittest.TestCase):
    def test_counts(self) -> None:
        self.assertEqual(len(SURAH_LIST), 114)
        self.assertEqual(len(SURAH_META), 114)
        self.assertEqual(TOTAL_AYAHS, 6236)
        self.assertEqual(SURAH_META[1]["ayah_count"], 7)
        self.assertEqual(SURAH_META[2]["ayah_count"], 286)
        self.assertEqual(SURAH_META[114]["ayah_count"], 6)


@unittest.skipUnless(_has_seeded_pdfs(), "Run 'python3 scripts/preindex.py --sample' to cache sample PDFs")
class TestPDFIndexer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.indexer = PDFIndexer(SEED_CACHE)

    def test_all_seeded_pdfs_full_coverage_and_zero_anomalies(self) -> None:
        for surah, expected_count in SEEDED_SURAHS.items():
            with self.subTest(surah=surah):
                idx = self.indexer.get_index(surah, rebuild=True)
                self.assertEqual(idx["expected_ayahs"], expected_count)
                self.assertEqual(len(idx["ayahs"]), expected_count)
                self.assertEqual(idx["interpolated_count"], 0, f"Surah {surah} had interpolated ayahs")
                for a in range(1, expected_count + 1):
                    entry = idx["ayahs"][str(a)]
                    self.assertFalse(entry["interpolated"], f"{surah}:{a} interpolated")
                    self.assertTrue(entry["dhivehi_slices"], f"{surah}:{a} missing dhivehi_slices")
                    if surah > 1:
                        self.assertTrue(entry["arabic_slices"], f"{surah}:{a} missing arabic_slices")

    def test_combined_ayah_4_150_151(self) -> None:
        idx = self.indexer.get_index(4)
        e150 = idx["ayahs"]["150"]
        e151 = idx["ayahs"]["151"]
        self.assertEqual(e150["combined_ayahs"], [150, 151])
        self.assertEqual(e151["combined_ayahs"], [150, 151])
        self.assertEqual(e150["pages"], [50])
        self.assertEqual(e150["dhivehi_slices"], e151["dhivehi_slices"])

    def test_multipage_ayah_2_282(self) -> None:
        idx = self.indexer.get_index(2)
        e = idx["ayahs"]["282"]
        self.assertEqual(e["pages"], [94, 95])
        self.assertEqual(e["both_pages"], [93, 94, 95])

    def test_split_page_boundary_ayah_4_153(self) -> None:
        idx = self.indexer.get_index(4)
        e = idx["ayahs"]["153"]
        self.assertEqual(e["arabic_slices"][0]["page"], 50)
        self.assertEqual(e["dhivehi_slices"][0]["page"], 51)

    def test_surah_1_inline_marker_box(self) -> None:
        idx = self.indexer.get_index(1)
        e = idx["ayahs"]["5"]
        self.assertEqual(e["pages"], [2])
        self.assertIsNotNone(e["marker_box"])
        self.assertEqual(e["marker_box"]["page"], 2)

    def test_uncached_surah_download_and_index_no_deadlock(self) -> None:
        from unittest.mock import MagicMock, patch

        sample_pdf_bytes = (SEED_CACHE / "pdfs" / "sura_112.pdf").read_bytes()
        with tempfile.TemporaryDirectory(prefix="qfw_lock_") as tmp:
            idxr = PDFIndexer(Path(tmp))
            fake_resp = MagicMock()
            fake_resp.iter_content.return_value = [sample_pdf_bytes]
            fake_resp.raise_for_status.return_value = None
            with patch("quran_workbench.pdf_indexer.requests.get", return_value=fake_resp):
                idx = idxr.get_index(112)
            self.assertEqual(idx["expected_ayahs"], 4)
            self.assertEqual(len(idx["ayahs"]), 4)

    def test_crop_images_valid_png(self) -> None:
        targets = [(1, 5), (4, 10), (4, 150), (4, 153), (2, 282)]
        for surah, ayah in targets:
            with self.subTest(surah=surah, ayah=ayah):
                entry = self.indexer.get_index(surah)["ayahs"][str(ayah)]
                sl = entry["dhivehi_slices"][0]
                data = self.indexer.crop_slice_bytes(
                    surah=surah,
                    page=sl["page"],
                    y0_pt=sl["y0"],
                    y1_pt=sl["y1"],
                    x0_pt=sl["x0"],
                    x1_pt=sl["x1"],
                    dpi=150,
                )
                self.assertTrue(data.startswith(b"\x89PNG"))
                with Image.open(io.BytesIO(data)) as im:
                    self.assertGreater(im.width, 300)
                    self.assertGreater(im.height, 30)


@unittest.skipUnless(_has_seeded_pdfs() and _has_seeded_master(), "Run 'python3 scripts/preindex.py --sample' to cache sample data")
class TestDiffAssist(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from quran_workbench.repo_store import parse_master_bytes

        cls.indexer = PDFIndexer(SEED_CACHE)
        cls.master_verses = parse_master_bytes(
            (SEED_CACHE / "master_dv.divehi.txt").read_bytes()
        )["verses"]

    def test_clean_verse_4_1_high_similarity(self) -> None:
        entry = self.indexer.get_index(4)["ayahs"]["1"]
        res = analyze_thaana_diff(self.master_verses[(4, 1)], entry["thaana_lines"])
        self.assertTrue(res["available"])
        self.assertGreaterEqual(res["similarity"], 0.98)
        self.assertEqual(res["diff_count"], 0)

    def test_marked_verse_4_10_detects_real_differences(self) -> None:
        entry = self.indexer.get_index(4)["ayahs"]["10"]
        res = analyze_thaana_diff(self.master_verses[(4, 10)], entry["thaana_lines"])
        self.assertTrue(res["has_differences"])
        self.assertGreater(res["diff_count"], 0)
        diff_words = [t["text"] for t in res["master_tokens"] if t["kind"] == "diff"]
        joined = " ".join(diff_words)
        # In 4:10 PDF says އަނިޔާވެރިވުމުގެގޮތުން / ކައިބަނޑަށްއަޅައިއުޅޭކަން / އަލިފާނެވެ (no parens)
        self.assertTrue(
            any(w in joined for w in ["އަނިޔާވެރިކަމުގެގޮތުން", "ކައިއުޅޭކަން", "ނަރަކައިގެ"]),
            f"Expected 4:10 diff words, got: {diff_words}",
        )

    def test_compute_word_diff(self) -> None:
        ops = compute_word_diff("alpha beta gamma", "alpha delta gamma")
        self.assertEqual(
            ops,
            [
                {"op": "equal", "text": "alpha"},
                {"op": "delete", "text": "beta"},
                {"op": "insert", "text": "delta"},
                {"op": "equal", "text": "gamma"},
            ],
        )


@unittest.skipUnless(_has_seeded_master(), "Run 'python3 scripts/preindex.py --sample' to cache master_dv.divehi.txt")
class TestRepoStoreSafeWrite(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="qfw_store_"))
        shutil.copy(SEED_CACHE / "master_dv.divehi.txt", self.tmp / "master_dv.divehi.txt")
        shutil.copy(SEED_CACHE / "scanned_marked_verses.json", self.tmp / "scanned_marked_verses.json")
        self.repo_dir = self.tmp / "repo"
        self.repo_dir.mkdir()
        shutil.copy(SEED_CACHE / "master_dv.divehi.txt", self.repo_dir / "master_dv.divehi.txt")
        self.store = RepoStore(self.tmp / "cache", repo_path=self.repo_dir)
        shutil.copy(SEED_CACHE / "scanned_marked_verses.json", self.tmp / "cache" / "scanned_marked_verses.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_preserves_crlf_no_bom_row_count_and_comments(self) -> None:
        master_path = self.repo_dir / "master_dv.divehi.txt"
        orig_raw = master_path.read_bytes()
        orig_lines = orig_raw.decode("utf-8").splitlines()
        self.assertEqual(len(orig_lines), 6247)
        self.assertFalse(orig_raw.startswith(b"\xef\xbb\xbf"))

        new_text = "ހަމަކަށަވަރުން، އަނިޔާވެރިވުމުގެގޮތުން يتيم ންގެ މުދާ ކައިއުޅޭ މީހުން (ދަންނާށެވެ!)"
        self.store.save_verse(4, 10, new_text)

        updated_raw = master_path.read_bytes()
        self.assertFalse(updated_raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(updated_raw.count(b"\r\n"), 6247)
        self.assertEqual(updated_raw.count(b"\n"), 6247)

        updated_lines = updated_raw.decode("utf-8").splitlines()
        self.assertEqual(len(updated_lines), 6247)
        diffs = [i for i, (a, b) in enumerate(zip(orig_lines, updated_lines)) if a != b]
        self.assertEqual(len(diffs), 1)
        self.assertEqual(updated_lines[diffs[0]], f"4|10|{new_text}")
        # Verify trailing Tanzil comments intact
        self.assertEqual(updated_lines[-11:], orig_lines[-11:])

    def test_rejects_multiline_and_empty_text(self) -> None:
        with self.assertRaises(ValueError):
            self.store.save_verse(4, 10, "line1\nline2")
        with self.assertRaises(ValueError):
            self.store.save_verse(4, 10, "line1\rline2")
        with self.assertRaises(ValueError):
            self.store.save_verse(4, 10, "   ")


@unittest.skipUnless(_has_seeded_pdfs() and _has_seeded_master(), "Run 'python3 scripts/preindex.py --sample' to cache sample data")
class TestFlaskAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="qfw_api_"))
        shutil.copytree(SEED_CACHE / "pdfs", self.tmp / "pdfs")
        shutil.copytree(SEED_CACHE / "index", self.tmp / "index") if (SEED_CACHE / "index").exists() else None
        shutil.copy(SEED_CACHE / "master_dv.divehi.txt", self.tmp / "master_dv.divehi.txt")
        shutil.copy(SEED_CACHE / "scanned_marked_verses.json", self.tmp / "scanned_marked_verses.json")
        self.app = create_app(cache_dir=self.tmp)
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_index_and_api_endpoints(self) -> None:
        r_idx = self.client.get("/")
        self.assertEqual(r_idx.status_code, 200)
        self.assertIn(b"Quran Fix Workbench", r_idx.data)

        r_boot = self.client.get("/api/bootstrap")
        self.assertEqual(r_boot.status_code, 200)
        boot = r_boot.get_json()
        self.assertTrue(boot["ok"])
        self.assertEqual(len(boot["surahs"]), 114)
        self.assertEqual(boot["marked"]["total"], 463)

        r_ayah = self.client.get("/api/ayah/4/10")
        self.assertEqual(r_ayah.status_code, 200)
        ayah_data = r_ayah.get_json()
        self.assertEqual(ayah_data["verse"]["surah"], 4)
        self.assertEqual(ayah_data["verse"]["ayah"], 10)
        self.assertEqual(ayah_data["pdf"]["pages"], [4])

        r_crop = self.client.get("/api/crop/4/10/0?mode=translation&pad=normal&dpi=150")
        self.assertEqual(r_crop.status_code, 200)
        self.assertEqual(r_crop.mimetype, "image/png")
        self.assertTrue(r_crop.data.startswith(b"\x89PNG"))

        r_page = self.client.get("/api/pdf/4/page/4?dpi=120&highlight_ayah=10")
        self.assertEqual(r_page.status_code, 200)
        self.assertEqual(r_page.mimetype, "image/png")

        r_layout = self.client.get("/api/pdf/4/page/4/layout")
        self.assertEqual(r_layout.status_code, 200)
        layout = r_layout.get_json()
        self.assertGreaterEqual(len(layout["ayah_blocks"]), 2)

        r_save = self.client.put(
            "/api/verse/4/10",
            data=json.dumps({"text": "ޓެސްޓް އާޔަތް"}),
            content_type="application/json",
        )
        self.assertEqual(r_save.status_code, 200)
        self.assertTrue(r_save.get_json()["ok"])

        r_rev = self.client.post(
            "/api/review/4/10",
            data=json.dumps({"status": "false_report", "note": "matches PDF"}),
            content_type="application/json",
        )
        self.assertEqual(r_rev.status_code, 200)
        self.assertEqual(r_rev.get_json()["verse"]["status"], "false_report")

        r_pr = self.client.get("/api/export/pr-summary?scope=branch")
        self.assertEqual(r_pr.status_code, 200)
        self.assertIn("inshal.dev Issue Fix Progress", r_pr.get_json()["markdown"])

        r_search = self.client.get("/api/search?q=4:10")
        self.assertEqual(r_search.status_code, 200)
        self.assertEqual(len(r_search.get_json()["results"]), 1)

        r_chk = self.client.post(
            "/api/diff-check/4/10",
            data=json.dumps({"text": "ޓެސްޓް"}),
            content_type="application/json",
        )
        self.assertEqual(r_chk.status_code, 200)
        self.assertTrue(r_chk.get_json()["diff_assist"]["has_differences"])

        r_commit_prev = self.client.get("/api/git/commit-preview?surah=4&preset=inshal")
        self.assertEqual(r_commit_prev.status_code, 200)
        self.assertIn("fix(surah-4)", r_commit_prev.get_json()["commit_message"])


@unittest.skipUnless(_has_seeded_master(), "Run 'python3 scripts/preindex.py --sample' to cache master_dv.divehi.txt")
class TestSplitPRTrackingAndReview(unittest.TestCase):
    def setUp(self) -> None:
        import subprocess

        self.tmp = Path(tempfile.mkdtemp(prefix="qfw_git_"))
        self.repo_dir = self.tmp / "repo"
        self.repo_dir.mkdir()
        self.cache_dir = self.tmp / "cache"
        self.cache_dir.mkdir()
        shutil.copy(SEED_CACHE / "scanned_marked_verses.json", self.cache_dir / "scanned_marked_verses.json")
        shutil.copy(SEED_CACHE / "master_dv.divehi.txt", self.repo_dir / "master_dv.divehi.txt")

        def git(*args: str) -> str:
            return subprocess.check_output(
                ["git", *args], cwd=self.repo_dir, text=True
            ).strip()

        git("init", "-b", "dev")
        git("config", "user.name", "Test User")
        git("config", "user.email", "test@example.com")
        git("add", "master_dv.divehi.txt")
        git("commit", "-m", "chore: baseline before inshal fixes")
        self.baseline_sha = git("rev-parse", "HEAD")

        # Simulate earlier merged PR fixing 1:5 and noting False-Report: 3:191
        store = RepoStore(self.cache_dir, repo_path=self.repo_dir)
        store.save_verse(1, 5, "އަޅަމެން އަޅުކަންކުރަނީ، ހަމައެކަނި އިބަރަސްކަލާނގެއަށެވެ. (ޓެސްޓް)")
        git("add", "master_dv.divehi.txt")
        git(
            "commit",
            "-m",
            "fix(surah-1): update translation for Al-Fatihah\n\nFalse-Report: 3:191 (verified correct against PDF)",
        )

        # Create a new split-PR branch off dev and fix 4:10
        git("checkout", "-b", "fix/surah-4")
        self.store = RepoStore(self.cache_dir, repo_path=self.repo_dir)
        self.store.set_repo_path(str(self.repo_dir), baseline_sha=self.baseline_sha)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_three_way_baseline_tracking_and_commit_helper(self) -> None:
        self.store.save_verse(4, 10, "ހަމަކަށަވަރުން، އަނިޔާވެރިވުމުގެގޮތުން يتيم ންގެ މުދާ ކައިއުޅޭ މީހުން (ދަންނާށެވެ!)")
        prog = self.store.build_progress_payload()
        self.assertTrue(prog["baseline_available"])
        self.assertEqual(prog["merged_fixed"], 1)   # 1:5 merged into dev
        self.assertEqual(prog["branch_fixed"], 1)   # 4:10 in this split PR
        self.assertEqual(prog["false_report"], 1)   # 3:191 parsed from merged commit trailer

        # Check individual verse statuses
        self.assertEqual(self.store.get_verse_details(1, 5)["status"], "merged")
        self.assertEqual(self.store.get_verse_details(4, 10)["status"], "fixed")
        self.assertEqual(self.store.get_verse_details(3, 191)["status"], "false_report")

        # Per-surah commit preview & direct commit
        preview = self.store.build_surah_commit_preview(surah=4, preset="inshal")
        self.assertTrue(preview["can_commit_directly"])
        self.assertIn("fix(surah-4): update translation for An-Nisa'", preview["commit_message"])
        self.assertIn("Fixed verses (inshal.dev): 4:10", preview["commit_message"])

        commit_res = self.store.git_commit_master(preview["commit_message"])
        self.assertTrue(commit_res["sha"])

        # Scoped Split-PR markdown covers Surah 4 while keeping overall campaign counts
        pr_branch = self.store.build_pr_markdown(scope="branch")
        self.assertIn("fix(surah-4)", pr_branch["pr_title"])
        self.assertIn("Surahs covered in this PR", pr_branch["markdown"])
        self.assertIn("**1** previously merged + **1** in this PR", pr_branch["markdown"])

    def test_pr_review_local_diff_and_inline_suggestion_export(self) -> None:
        self.store.save_verse(4, 10, "ޓެސްޓް ޕީއާރު ބަދަލު")
        mgr = PRReviewManager(self.cache_dir, self.store)
        pr_data = mgr.load_local_branch_review()
        self.assertEqual(pr_data["counts"]["total"], 1)
        item = pr_data["items"][0]
        self.assertEqual((item["surah"], item["ayah"]), (4, 10))
        self.assertTrue(item["in_inshal_preset"])

        mgr.save_verse_verdict(
            review_key=pr_data["review_key"],
            surah=4,
            ayah=10,
            verdict="changes_requested",
            comment="Missing final clause from PDF",
            suggestion="ރަނގަޅުކުރެވުނު ތަރުޖަމާ",
        )
        reloaded = mgr.load_local_branch_review()
        self.assertEqual(reloaded["counts"]["changes_requested"], 1)
        export = mgr.build_review_export(reloaded, summary_note="Checked Surah 4")
        self.assertIn("```suggestion\n4|10|ރަނގަޅުކުރެވުނު ތަރުޖަމާ\n```", export["markdown"])
        self.assertEqual(export["inline_comments_count"], 1)
        self.assertEqual(export["gh_payload"]["comments"][0]["path"], "master_dv.divehi.txt")
        self.assertEqual(export["gh_payload"]["comments"][0]["line"], item["line_number"])

    def test_pr_ref_and_trailer_parsers(self) -> None:
        self.assertEqual(parse_pr_reference("#61"), ("kudanai/Quran-Translation", 61))
        self.assertEqual(
            parse_pr_reference("https://github.com/kudanai/Quran-Translation/pull/62"),
            ("kudanai/Quran-Translation", 62),
        )
        fr = parse_false_reports_from_log("False-Report: 3:191 (verified ok)\nFalse-Reports: 4:90, 5:12")
        self.assertEqual(sorted(fr.keys()), ["3:191", "4:90", "5:12"])


if __name__ == "__main__":
    unittest.main()
