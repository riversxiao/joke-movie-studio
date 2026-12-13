"""Run from the repository root; no external services."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from rea_workflow import rea_post as post


class PostTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / "episode.json"
        self.output = self.root / "out/test.mp4"
        self.sources = [self.root / "take a';$(not-a-shell).mp4", self.root / "取景 B.mp4"]
        for file in self.sources:
            file.write_bytes(file.name.encode())
        self.data = {
            "version": 1, "episode_id": "test", "cast_sha256": "c"*64,
            "scene_sha256": "d"*64, "output": "out/test.mp4",
            "clips": [
                {"file": self.sources[0].name, "in_ms": 103, "out_ms": 856, "cues": [
                    {"start_ms": 21, "end_ms": 701, "zh": "你说什么？", "en": "Say what?",
                     "word_starts_ms": [21, 302]}]},
                {"file": self.sources[1].name, "in_ms": 205, "out_ms": 990, "cues": [
                    {"start_ms": 50, "end_ms": 650, "zh": "没事。", "en": "Nothing."}]}]}
        self.approve_fixture()

    def save(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")
        return self.manifest

    def approve_fixture(self):
        hashes = post.plan(self.save(), hashes_only=True)
        for clip, info in zip(self.data["clips"], hashes["clips"]):
            clip["media_sha256"] = info["media_sha256"]
            clip["qa"] = dict(status="pass", media_sha256=info["media_sha256"],
                              cue_sha256=info["cue_sha256"],
                              checks={key: True for key in post.CHECKS})
        self.save()

    def test_dry_run_offline_and_bilingual_timeline(self):
        with patch.object(subprocess, "run", side_effect=AssertionError("external process")):
            job = post.plan(self.manifest)
        self.assertFalse(self.output.parent.exists())
        self.assertEqual(job["duration_ms"], 1538)
        ass, srt = post.captions(job["cues"])
        self.assertIn("00:00:00,803 --> 00:00:01,403\n没事。\nNothing.", srt)
        self.assertIn(r"{\k28}Say {\k40}what?", ass)
        self.assertEqual(ass.count("Dialogue: "), 4)

    def test_long_chinese_wraps_only_in_burn(self):
        text = "为什么这家咖啡馆的客人越多，咖啡机就越是安静？"
        ass, srt = post.captions([dict(zh=text, en="Why?", start_ms=0, end_ms=800)])
        self.assertIn(r"越多，\N咖啡机", ass)
        self.assertIn(text, srt)
        self.assertLessEqual(max(map(len, post.wrap_zh(text).split(r"\N"))), 14)

    def test_hashes_do_not_grant_review(self):
        del self.data["clips"][0]["qa"]
        result = post.plan(self.save(), hashes_only=True)
        self.assertNotIn("qa", result["clips"][0])
        with self.assertRaisesRegex(ValueError, "must pass"):
            post.plan(self.manifest)

    def test_every_review_gate_is_required(self):
        checks = self.data["clips"][1]["qa"]["checks"]
        for key in post.CHECKS:
            with self.subTest(key), patch.dict(checks, {key: 1}), self.assertRaises(ValueError):
                post.plan(self.save())

    def test_invalidation(self):
        clip = self.data["clips"][0]
        for obj, change in ((clip, {"in_ms": 99}), (self.data, {"cast_sha256": "f"*64}),
                            (clip, {"scene_sha256": "f"*64}), (clip["cues"][0], {"zh": "谁？"}),
                            (self.data, {"clips": self.data["clips"][::-1]})):
            with self.subTest(change), patch.dict(obj, change), self.assertRaises(ValueError):
                post.plan(self.save())
        self.sources[1].write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "stale"):
            post.render(self.save())

    def test_invalid_captions(self):
        cue = self.data["clips"][0]["cues"][0]
        for change in ({"zh": "English"}, {"zh": ""}, {"en": r"{\pos(42,42)}Test"},
                       {"end_ms": 754}, {"start_ms": True}, {"en": "Hi\nthere"},
                       {"word_starts_ms": [21, 702]}, {"word_starts_ms": [0]}):
            with self.subTest(change), patch.dict(cue, change), self.assertRaises(ValueError):
                post.plan(self.save(), hashes_only=True)
        self.data["clips"][0]["cues"].append(cue)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            post.plan(self.save(), hashes_only=True)

    def test_only_explicit_silent_reaction_can_skip_subtitles(self):
        clip = self.data["clips"][1]
        clip["cues"] = []
        with self.assertRaises(ValueError):
            post.plan(self.save(), hashes_only=True)
        clip["silent"] = True
        self.approve_fixture()
        self.assertEqual(len(post.plan(self.manifest)["cues"]), 1)

    def test_local_only(self):
        (self.root / "link.mp4").symlink_to(self.sources[0])
        for name in ("../take.mp4", "/tmp/take.mp4", "https://x.test/test.mp4", "link.mp4"):
            self.data["clips"][0]["file"] = name
            with self.subTest(name), self.assertRaises(ValueError):
                post.plan(self.save(), hashes_only=True)

    def test_collision_preserves_all_files(self):
        self.output.parent.mkdir()
        self.output.with_suffix(".srt").write_bytes(b"first")
        with self.assertRaisesRegex(ValueError, "overwrite"):
            post.render(self.manifest)
        self.assertEqual(self.output.with_suffix(".srt").read_bytes(), b"first")
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "fc-match")),
                         "requires ffmpeg, ffprobe, fontconfig")
    def test_real_render(self):
        if post.FONT not in post.command(["fc-match", "-f", "%{family}", post.FONT], self.root):
            self.skipTest("install " + post.FONT)
        for file, color, hz in zip(self.sources, ("red", "blue"), (440, 880)):
            post.command(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                          f"color={color}:s=180x320:r=24:d=1", "-f", "lavfi", "-i",
                          f"sine=frequency={hz}:duration=1", "-c:v", "libx264", "-c:a", "aac",
                          str(file)], self.root)
        self.approve_fixture()
        job = post.render(self.manifest)
        saved = json.loads(self.output.with_suffix(".receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, job)
        for name, expected in saved["artifacts"].items():
            self.assertEqual(post.sha256(self.output.parent / name), expected)
        # Decode both cuts: inspect the source colors and the two subtitle bands.
        for time, channel in (("0.4", 0), ("1.1", 2)):
            raw = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", time, "-i",
                                           str(self.output), "-frames:v", "1", "-f", "rawvideo",
                                           "-pix_fmt", "rgb24", "-"])
            self.assertEqual(len(raw), 720*1280*3)
            self.assertGreater(raw[channel], 220)
            for y1, y2 in ((830, 919), (923, 1030)):
                self.assertGreater(max(raw[3*720*y1+1:3*720*y2:3]), 165)


if __name__ == "__main__":
    unittest.main()
