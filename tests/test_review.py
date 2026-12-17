import unittest

from scripts.daily_review import (ROOT, canonical, load, reconcile, validate_history_rows,
                                  validate_review, WEIGHTS)
from scripts.track_labs import matching_labs, registry


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.record = load(ROOT / "discovery/2026-12-17.json")
        self.issue = load(ROOT / "editions/2026-12-17.json")
        for item in self.issue["items"]:
            rating = item["rating"]
            rating["total"] = sum(rating[k] * w for k,w in WEIGHTS.items())

    def test_replay(self):
        validate_review(self.record, self.issue)
        pool = reconcile({"first": ROOT, "second": ROOT}, "2026-12-17", "2026-12-17")
        self.assertEqual(len(pool), len(self.issue["items"]))
        self.assertTrue(all(len(r["sources"]) == 2 for r in pool.values()))

    def test_renamed_card_is_not_a_new_paper(self):
        first = dict(id="article", work_id="arxiv:2612.20381", version="v1", published="2026-12-15")
        second = dict(first, id="new-name", work_id="https://arxiv.org/html/2612.20381v1#S6.F4")
        issues = [dict(date="2026-12-16", items=[first]), dict(date="2026-12-17", items=[second])]
        with self.assertRaisesRegex(ValueError, "Repeat"):
            validate_history_rows(issues)
        second["version"] = "v2"
        with self.assertRaisesRegex(ValueError, "Repeat"):
            validate_history_rows(issues)
        second["update"] = dict(date="2026-12-17", summary=dict(en="New test", zh="新增测试"))
        validate_history_rows(issues)
        self.assertEqual(canonical("https://github.com/Org/Repo.git"), "github:org/repo")

    def test_unrated_candidate(self):
        row = next(c for c in self.record["candidates"] if "rating" in c)
        del row["rating"]
        with self.assertRaisesRegex(ValueError, "shortlist"):
            validate_review(self.record, self.issue)

    def test_scoring(self):
        row = next(c for c in self.record["candidates"] if "rating" in c)
        row["rating"]["total"] += 1
        with self.assertRaisesRegex(ValueError, "score"):
            validate_review(self.record, self.issue)

    def test_missed_lab(self):
        self.record["review"]["labs"].pop("mit")
        with self.assertRaisesRegex(ValueError, "lab coverage"):
            validate_review(self.record, self.issue)
        self.assertIn("mit", matching_labs([dict(en="MIT")], registry()))
        self.assertFalse(matching_labs([dict(en="Summit Lab")], registry()))

    def test_unresolved_hit(self):
        self.record["date"] = "2026-12-18"
        sources = load(ROOT / "scan_sources.json")
        scans = self.record["review"]["scans"] = {}
        self.record["coverage"] = [r for r in self.record["coverage"] if r["id"] == "lab-watch"]
        for source in sources:
            urls = ["https://example.org/"]
            scans[source] = {w:dict(urls=urls, ids=[], total=0, flagged=[]) for w in ("daily","rolling")}
            self.record["coverage"].append(dict(id=source, urls=urls, status="checked"))
        validate_review(self.record, self.issue)
        scan = scans[sources[0]]["rolling"]
        scan.update(ids=["test"], total=2)
        with self.assertRaisesRegex(ValueError, "Incomplete scan"):
            validate_review(self.record, self.issue)
        scan.update(total=1, flagged=["test"])
        with self.assertRaisesRegex(ValueError, "flagged decision"):
            validate_review(self.record, self.issue)
