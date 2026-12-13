import unittest
from copy import deepcopy
from rea_workflow.direct import build_plan


def fixture():
    def shot(start, end):
        return dict(start_ms=start, end_ms=end, positions={"lead": "left"}, action="Turns toward listener.",
                    evidence="frame:pilot-verified", eyeline="right")
    def cue(start, end):
        return dict(start_ms=start, end_ms=end, speaker="lead", text="Please give me a minute to think.")
    ref = dict(source=dict(video_id="AAAAAAAAAAA", duration_ms=22000), transcript=[cue(9400,10600)],
               shots=[shot(0,7000),shot(7000,14000),shot(14000,22000)])
    asset = dict(sha256="a"*64, description="Original wardrobe")
    control = dict(cast={"lead": asset},scene=asset,
                   reuse=dict(mode="licensed-recreation",approved=True,evidence="Synthetic fixture"))
    return ref, control


class DirectionTests(unittest.TestCase):
    def test_dialogue_not_split(self):
        r,c=fixture(); plan=build_plan(r,c)
        self.assertTrue(plan["ready"])
        self.assertEqual(len(plan["takes"]),3)
        self.assertEqual(sum(len(t["dialogue"]) for t in plan["takes"]),1)
        self.assertTrue(all(t["seconds"]<=10 for t in plan["takes"]))
        self.assertTrue(any("eyeline" in shot for t in plan["takes"] for shot in t["blocking"]))

    def test_no_dialogue_without_approval(self):
        r,c=fixture(); c["reuse"]["approved"]=False
        p=build_plan(r,c)
        self.assertFalse(p["ready"])
        self.assertFalse(any(t["dialogue"] for t in p["takes"]))

    def test_adaptation_requires_original(self):
        r,c=fixture(); c["reuse"]["mode"]="original-adaptation"
        with self.assertRaises(ValueError): build_plan(r,c)
        c["original_dialogue"]=deepcopy(r["transcript"])
        with self.assertRaises(ValueError): build_plan(r,c)

    def test_too_long_line_fails(self):
        r,c=fixture(); r["transcript"][0].update(start_ms=5, end_ms=11500)
        with self.assertRaises(ValueError): build_plan(r,c)

    def test_missing_cast_fails(self):
        r,c=fixture(); c["cast"]={}
        with self.assertRaises(ValueError): build_plan(r,c)
