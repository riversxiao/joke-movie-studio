import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rea_workflow import sources


def video(index=1, views=150000, **extra):
    return {"video_id": f"test{index:07d}", "title": "Original sketch", "views": views,
            "duration_ms": 9000, "published_at": "2026-06-17T09:30:00Z", **extra}


def feed(*groups):
    return {"channels": [{"channel_id": key, "videos": items} for key, items in groups]}


def evidence():
    return {
        "video_id": video()["video_id"],
        "duration_ms": 9100,
        "shots": [
            {"start_ms": 0, "end_ms": 4500, "positions": {"A": "left", "B": "right"},
             "action": "A holds a mug.", "camera": "two-shot", "evidence": "frame:001"},
            {"start_ms": 4500, "end_ms": 9100, "positions": {"A": "off-screen", "B": "center"},
             "action": "B raises an empty jar.", "evidence": "frame:120"}],
        "transcript": [
            {"start_ms": 500, "end_ms": 2900, "text": "Coffee?", "zh": "喝咖啡吗？",
             "speaker": "A", "evidence": "audio:00:00.50"},
            {"start_ms": 5200, "end_ms": 7010, "text": "We ran out.",
             "speaker": "B", "evidence": "audio:00:05.20"}],
    }


class DiscoveryTests(unittest.TestCase):
    def test_multiple_channels_cold_start_lift_and_seen(self):
        rows = sources.load_feed(feed(
            ("a", [video(1, 100000), video(2, 110000), video(3, 150000),
                   video(4, 900000), video(4, 950000), video(5, 9999999, duration_ms=200000)]),
            ("b", [video(6, 123456), video(7, 12345)])))
        self.assertEqual(len(rows), 7)
        ranked = sources.select_viral(rows, limit=None)
        self.assertEqual([v.views for v in ranked], [950000, 123456])
        self.assertEqual(sources.select_viral(rows, seen=[video(4)["video_id"]]), ranked[1:])
        self.assertEqual(sources.select_viral(rows, limit=0), [])
        self.assertIn(ranked[0].video_id, ranked[0].url)

    def test_local_file_and_stable_ties(self):
        contents = feed(("a", [video(3), video(2, published_at="2026-06-18T14:30:00+03:00"),
                              video(1)]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "feed.json"
            path.write_text(json.dumps(contents), encoding="utf-8")
            rows = sources.load_feed(path)
        self.assertEqual([v.video_id for v in sources.select_viral(reversed(rows))],
                         [video(n)["video_id"] for n in (2, 1, 3)])

    def test_malformed_or_contradictory_metadata_is_not_ranked(self):
        for fields in (dict(views=True), dict(views=-1), dict(video_id="../x"),
                       dict(published_at="2026-01-01"), dict(duration_ms=0), dict(title=" ")):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                sources.load_feed(feed(("a", [video(**fields)])))
        with self.assertRaises(ValueError):
            sources.load_feed(feed(("a", [video()]), ("b", [video()])))
        for options in ({"min_lift": float("nan")}, {"limit": -1}, {"min_views": True}):
            with self.assertRaises(ValueError):
                sources.select_viral([], **options)

    @patch.dict(os.environ, {}, clear=True)
    def test_no_silent_network_without_api_key(self):
        with self.assertRaisesRegex(ValueError, "YOUTUBE_API_KEY"):
            sources.fetch_youtube_feed("@example")

    @patch("rea_workflow.sources._youtube_get")
    def test_public_metadata_pagination_dedupes_and_filters(self, request):
        cid = "UC" + "a" * 22
        channel = {"items": [{"id": cid, "contentDetails": {"relatedPlaylists": {"uploads": "U"}}}]}

        def page(*numbers):
            return {"items": [{"contentDetails": {"videoId": video(n)["video_id"]}}
                              for n in numbers]}

        def item(n, privacy="public"):
            return {"id": video(n)["video_id"], "snippet": {"title": "Sketch",
                    "channelId": cid, "publishedAt": video()["published_at"]},
                    "contentDetails": {"duration": "PT1M5S"}, "statistics": {"viewCount": "200010"},
                    "status": {"privacyStatus": privacy}}

        request.side_effect = [channel, {**page(1, 2), "nextPageToken": "p2"},
                               {"items": [item(1), item(2, "private")]}, page(1, 3),
                               {"items": [item(3)]}, channel]
        rows = sources.load_feed(sources.fetch_youtube_feed(["@example", cid], pages=2))
        self.assertEqual([r.video_id for r in rows], [video(1)["video_id"], video(3)["video_id"]])
        self.assertEqual(rows[0].duration_ms, 65000)
        self.assertEqual(request.call_args_list[3].kwargs["pageToken"], "p2")
        self.assertEqual(request.call_args_list[4].kwargs["id"], video(3)["video_id"])


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.candidate = sources.load_feed(feed(("host", [video()])))[0]

    def test_validated_evidence_keeps_precision_and_translation(self):
        data = evidence()
        verified = sources.ingest_reference(self.candidate, data)
        self.assertEqual(verified["source"]["video_id"], self.candidate.video_id)
        self.assertEqual(verified["duration_ms"], 9100)
        self.assertEqual(verified["transcript"], data["transcript"])
        self.assertEqual(verified["shots"], data["shots"])

    def test_missing_mismatched_or_out_of_order_evidence_is_blocked(self):
        for changes in ({"video_id": video(2)["video_id"]}, {"duration_ms": 10001},
                        {"transcript": []}, {"shots": []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                sources.ingest_reference(self.candidate, {**evidence(), **changes})
        for kind, updates in (
                ("shots", {"positions": {}}), ("shots", {"action": " "}),
                ("shots", {"start_ms": 4501}), ("shots", {"end_ms": 9000}),
                ("shots", {"evidence": ""}), ("transcript", {"text": ""}),
                ("transcript", {"start_ms": 0}), ("transcript", {"end_ms": 9500}),
                ("transcript", {"speaker": "unobserved"}), ("transcript", {"evidence": None}),
                ("transcript", {"speaker": "A", "start_ms": 2600})):
            with self.subTest(kind=kind, updates=updates), self.assertRaises(ValueError):
                data = evidence()
                data[kind][1].update(updates)
                sources.ingest_reference(self.candidate, data)


if __name__ == "__main__":
    unittest.main()
