import unittest
from rea_workflow.direct import build_plan
from rea_workflow.packet import compile_packets
from test_rea_direct import fixture


class PacketTests(unittest.TestCase):
    def test_repeatable_and_non_dispatching(self):
        p = build_plan(*fixture())
        flow = compile_packets(p, "flow")
        self.assertEqual(flow, compile_packets(p, "flow"))
        self.assertTrue(all(x["state"] == "planned_not_submitted" for x in flow))
        self.assertTrue(all(0 < x["planned_flow_credits"] <= 30 for x in flow))
        self.assertTrue(all(x["planned_flow_credits"] is None and x["gemini_usage_units"] is None
                            for x in compile_packets(p, "gemini")))

    def test_unapproved_not_serialized(self):
        r, c = fixture(); c["reuse"]["approved"] = False
        with self.assertRaises(ValueError):
            compile_packets(build_plan(r,c), "flow")
