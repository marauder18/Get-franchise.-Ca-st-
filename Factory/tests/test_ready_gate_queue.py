import unittest

from build_ready_gate_queue import queue_rows


class ReadyGateQueueTests(unittest.TestCase):
    def test_prioritizes_near_ready_profiles_and_does_not_include_ready_rows(self):
        rows = [
            {"brand": "Already Ready", "ready_candidate_checks_passed": 7, "ready_candidate_checks_total": 7, "ready_candidate_gaps": ""},
            {"brand": "One Gap", "category": "food", "ready_candidate_checks_passed": 6, "ready_candidate_checks_total": 7, "ready_candidate_gaps": "5+ source links"},
            {"brand": "Two Gaps", "category": "food", "ready_candidate_checks_passed": 5, "ready_candidate_checks_total": 7, "ready_candidate_gaps": "5+ source links | Official source present"},
        ]
        queue = queue_rows(rows, 55)
        self.assertEqual([item["brand"] for item in queue], ["One Gap", "Two Gaps"])
        self.assertEqual(queue[0]["priority"], 1)
        self.assertIn("human-classify", queue[0]["actions"][0])


if __name__ == "__main__":
    unittest.main()
