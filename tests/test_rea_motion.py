import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from rea_workflow.direct import build_plan
from rea_workflow.motion import ROUTE, load_motion
from rea_workflow.packet import compile_packets
from test_rea_direct import fixture


class MotionTests(unittest.TestCase):
    def test_motion_tag_propagates_and_blocks_text(self):
        r, c = fixture()
        r["shots"][0]["motion_required"] = True
        p = build_plan(r,c)
        self.assertTrue(p["takes"][0]["motion_required"])
        for provider in ("flow", "gemini", ROUTE):
            with self.assertRaisesRegex(ValueError, "depth"):
                compile_packets(p, provider)

    def test_motion_is_cut_separately_and_never_splits_dialogue(self):
        r, c = fixture()
        r["shots"][0]["motion_required"] = True
        p = build_plan(r,c)
        self.assertEqual(p["takes"][0]["source_end_ms"], 7000)
        r["transcript"][0].update(start_ms=6800,end_ms=7400)
        with self.assertRaisesRegex(ValueError, "splits dialogue"):
            build_plan(r,c)

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "missing ffmpeg")
    def test_verified_depth_pair_and_frame_or_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            def media(name, color, shape="64x64"):
                path = base / name
                subprocess.run(["ffmpeg","-y","-v","error","-f","lavfi","-i",
                    f"color={color}:s={shape}:r=24:d=3", "-c:v","libx264",str(path)], check=True)
                return {"file": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            take = dict(take_id="unit-1", source_start_ms=14000,source_end_ms=17000)
            plan = {"video_id":"AAAAAAAAAAA","takes":[take]}
            row = {**take,"source_rgb":media("rgb.mp4","blue"),"depth":media("depth.mp4","gray"),
                   "depth_model":"synthetic fixture only"}
            manifest = {"version":1,"video_id":plan["video_id"],"route":ROUTE,"takes":[row]}
            path = base / "motion.json"
            path.write_text(json.dumps(manifest))
            self.assertEqual(load_motion(path,plan)["unit-1"]["frames"],72)
            row["depth"]=media("wrong.mp4","gray","80x64")
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError,"do not match"): load_motion(path,plan)
            row["depth"]["sha256"]="0"*64
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError,"SHA"): load_motion(path,plan)
