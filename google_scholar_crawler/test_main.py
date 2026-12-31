import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import main


def profile(ids=("a", "b"), start=1, more=False):
    rows = "".join(f"""
      <tr class="gsc_a_tr">
        <td><a class="gsc_a_at" href="?citation_for_view=owner:{paper}">Paper</a></td>
        <td><a class="gsc_a_ac">{'5' if paper == 'a' else ''}</a></td>
      </tr>""" for paper in ids)
    return f"""
      <link rel="canonical" href="https://scholar.google.com/citations?user=owner">
      <table id="gsc_rsb_st"><tbody><tr><td>Citations</td>
        <td class="gsc_rsb_std">1,234</td><td class="gsc_rsb_std">987</td>
      </tr></tbody></table>
      <table><tbody id="gsc_a_b">{rows}</tbody></table>
      <span id="gsc_a_nn">Articles {start}–{start + len(ids) - 1}</span>
      <button id="gsc_bpf_more" {'' if more else 'disabled'}>Show more</button>"""


class ScholarTests(unittest.TestCase):
    @patch.object(main, "PAGE_SIZE", 2)
    def test_all_pages_and_all_time_citations(self):
        pages = [profile(more=True), profile(("c",), start=3)]
        with patch.object(main, "fetch_page", side_effect=pages) as fetch:
            stats = main.collect("owner")
        fetch.assert_called_with("owner", 2)
        self.assertEqual(stats["publication_count"], 3)
        self.assertEqual(stats["citedby"], 1234)
        self.assertEqual(stats["publications"]["owner:c"]["num_citations"], 0)

    def test_rejects_untrusted_or_truncated_results(self):
        for html in (
            "Verify you are human",
            profile().replace("user=owner", "user=other"),
            profile().replace("owner:a", "other:a"),
            profile().replace("1,234", "N/A"),
            profile().replace("1–2", "1–20"),
            profile(("a", "a")),
            profile(more=True),
            profile(()),
        ):
            with self.subTest(html=html), patch.object(main, "fetch_page", return_value=html):
                with self.assertRaises(ValueError):
                    main.collect("owner")

    def test_legacy_and_wrong_profile_cache_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gs_data.json"
            main.save(path, {"publication_count": 41, "citedby": 1250, "publications": {}})
            self.assertIsNone(main.load_snapshot(path, "owner"))
            with patch.object(main, "fetch_page", return_value=profile()):
                main.save(path, main.collect("owner"))
            self.assertIsNone(main.load_snapshot(path, "other"))

    @patch.object(main.time, "sleep")
    @patch.object(main, "profile_id", return_value="owner")
    def test_daily_reuses_success_and_retries_after_a_refusal(self, _author, sleep):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory) / "scholar.json"
            branch = Path(directory) / "results"
            with patch.object(main, "SITE_DATA", site), patch.object(main, "RESULTS", branch):
                with patch.object(main, "fetch_page", return_value=profile()) as fetch:
                    self.assertTrue(main.main(daily=True))
                    self.assertFalse(main.main(daily=True))
                    fetch.assert_called_once()
                yesterday = json.loads(site.read_text())
                yesterday["updated"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
                main.save(branch / "gs_data.json", yesterday)
                badge = (branch / "gs_data_shieldsio.json").read_bytes()
                main.save(site, {})
                blocked = HTTPError("https://scholar.google.com", 403, "Forbidden", {}, None)
                with patch.object(main, "fetch_page", side_effect=[blocked, profile()]) as fetch:
                    self.assertFalse(main.main(daily=True))
                    sleep.assert_not_called()
                    self.assertEqual(json.loads(site.read_text()), yesterday)
                    self.assertEqual(json.loads((branch / "gs_data.json").read_text()), yesterday)
                    self.assertEqual((branch / "gs_data_shieldsio.json").read_bytes(), badge)
                    self.assertTrue(main.main(daily=True))
                    self.assertEqual(fetch.call_count, 2)
                    self.assertNotEqual(json.loads(site.read_text())["updated"], yesterday["updated"])

    @patch.object(main.time, "sleep")
    @patch.object(main, "profile_id", return_value="owner")
    def test_daily_falls_back_to_verified_site_data_only(self, _author, sleep):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory) / "scholar.json"
            branch = Path(directory) / "results"
            with patch.object(main, "SITE_DATA", site), patch.object(main, "RESULTS", branch):
                with patch.object(main, "fetch_page", return_value=profile()):
                    main.save(site, main.collect("owner"))
                original = site.read_bytes()
                with patch.object(main, "fetch_page", return_value="Verify you are human") as fetch:
                    self.assertFalse(main.main(daily=True))
                    self.assertEqual(fetch.call_count, 3)
                    self.assertEqual(sleep.call_count, 2)
                self.assertEqual(site.read_bytes(), original)
                self.assertFalse(branch.exists())
                with patch.object(main, "collect", side_effect=RuntimeError("unexpected bug")):
                    with self.assertRaises(RuntimeError):
                        main.main(daily=True)
                main.save(site, {})
                with patch.object(main, "fetch_page", side_effect=TimeoutError()):
                    with self.assertRaises(TimeoutError):
                        main.main(daily=True)

    @patch.object(main.time, "sleep")
    @patch.object(main, "profile_id", return_value="owner")
    def test_outage_preserves_last_verified_snapshot(self, _author, _sleep):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory) / "scholar.json"
            branch = Path(directory) / "results"
            with patch.object(main, "SITE_DATA", site), patch.object(main, "RESULTS", branch):
                with patch.object(main, "fetch_page", side_effect=[TimeoutError(), profile()]):
                    main.main()
                saved = (branch / "gs_data.json").read_bytes()
                self.assertEqual(json.loads(saved)["citedby"], 1234)
                main.save(site, {})
                with patch.object(main, "fetch_page", side_effect=TimeoutError()):
                    with self.assertRaises(TimeoutError):
                        main.main()
                self.assertEqual(site.read_bytes(), saved)
                self.assertEqual((branch / "gs_data.json").read_bytes(), saved)
