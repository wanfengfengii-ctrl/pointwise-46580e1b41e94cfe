import argparse
import json
import unittest

from check_project import main as original_regressions
from tests.test_http import HttpCase, interval, sample


def request_for(show_id, seat_id, segment_ids, windows, deadline_tick):
    return {"show_id": show_id, "seat_id": seat_id, "segment_ids": segment_ids,
            "windows": windows, "deadline_tick": deadline_tick}


def directed(kind, seat_id=None, segment_id=None):
    return {"kind": kind, "seat_id": seat_id, "segment_id": segment_id}


def heard(seat_id, segment_id, start_tick, end_tick):
    return {"seat_id": seat_id, **interval(segment_id, start_tick, end_tick)}


class CatchUpCases(HttpCase):
    def open_sample(self, programme="catch_up"):
        return self.mount_and_start(self.issue(self.submit(sample(programme))))

    def admit(self, payload):
        reply = self.call("catch_up", payload, 201)
        self.assertEqual(reply["seat_id"], payload["seat_id"])
        self.assertCountEqual(reply["segment_ids"], payload["segment_ids"])
        return reply

    def reject(self, payload):
        show = payload["show_id"]
        before = self.read_show(show)
        self.call("catch_up", payload, 409)
        self.assertEqual(self.read_show(show), before)

    def test_frozen_sample(self):
        show = self.open_sample()
        starts = []
        for tick in range(6):
            result = self.advance(show, tick)
            self.assertNotIn("catch_up_action", result)
            if result["action"]["kind"] == "start":
                starts.append((tick, result["action"]["segment_id"]))
        self.assertEqual(starts, [(0, "A"), (1, "B"), (5, "C")])
        summary = self.finish(show)
        self.assertEqual(summary["intervals"], [interval("A", 0, 1), interval("B", 1, 3), interval("C", 5, 6)])
        self.assertNotIn("catch_up_intervals", summary)
        self.restart_server()
        original = self.read_show(show)
        self.assertNotIn("catch_up_intervals", original)
        self.assertEqual(original["closeout"], summary)
        self.assertEqual(self.call("read", {"closeout_id": summary["closeout_id"]}), original)
        print(json.dumps({"case": "formal_sample", "summary": summary}, ensure_ascii=False))

    def test_two_seats(self):
        show = self.open_sample()
        for tick in range(4):
            self.advance(show, tick)
        first = request_for(show, "甲", ["A"], [[4, 5], [6, 7]], 7)
        second = request_for(show, "乙", ["A"], [[4, 5]], 5)
        self.admit(first)
        self.reject(first)
        self.admit(second)
        self.reject(request_for(show, "丙", ["A"], [[7, 8]], 8))
        accepted = self.read_show(show)
        self.assertEqual(accepted["show"]["next_tick"], 4)
        self.assertEqual(accepted["catch_up_intervals"], [])
        self.assertEqual(self.advance(show, 4)["catch_up_action"], directed("start", "乙", "A"))
        formal = self.advance(show, 5)
        self.assertEqual(formal["action"], {"kind": "start", "segment_id": "C"})
        self.assertEqual(formal["catch_up_action"], directed("wait"))
        before = self.read_show(show)
        self.assertEqual(before["catch_up_intervals"], [heard("乙", "A", 4, 5)])
        blocked = self.call("close", {"show_id": show}, 409)
        self.assertFalse(blocked["closed"])
        self.assertNotIn("summary", blocked)
        self.assertEqual(self.read_show(show), before)
        self.assertEqual(self.advance(show, 6)["catch_up_action"], directed("start", "甲", "A"))
        summary = self.finish(show)
        self.assertEqual(summary["intervals"], [interval("A", 0, 1), interval("B", 1, 3), interval("C", 5, 6)])
        self.assertCountEqual(summary["catch_up_intervals"], [heard("乙", "A", 4, 5), heard("甲", "A", 6, 7)])
        self.restart_server()
        by_show = self.read_show(show)
        self.assertEqual(by_show, self.call("read", {"closeout_id": summary["closeout_id"]}))
        self.assertEqual(by_show["closeout"], summary)
        self.assertCountEqual(by_show["catch_up_intervals"], summary["catch_up_intervals"])
        self.assertEqual(self.finish(show), summary)
        print(json.dumps({"case": "two_seats", "early_close": blocked, "reopened": by_show}, ensure_ascii=False))

    def test_in_flight(self):
        show = self.open_sample()
        self.advance(show, 0)
        self.advance(show, 1)
        first = request_for(show, "甲", ["B"], [[3, 5]], 5)
        self.reject(first)
        self.advance(show, 2)
        self.reject(request_for(show, "甲", ["B"], [[4, 7]], 7))
        self.admit(first)
        self.assertEqual(self.advance(show, 3)["catch_up_action"], directed("start", "甲", "B"))
        self.restart_server()
        before = self.read_show(show)
        self.assertEqual(before["catch_up_intervals"], [heard("甲", "B", 3, None)])
        self.reject(request_for(show, "乙", ["A"], [[4, 5]], 5))
        resumed = self.advance(show, 4)
        self.assertEqual(resumed["catch_up_action"], directed("continue", "甲", "B"))
        self.assertEqual(self.advance(show, 5)["action"], {"kind": "start", "segment_id": "C"})
        summary = self.finish(show)
        self.assertEqual(summary["catch_up_intervals"], [heard("甲", "B", 3, 5)])
        print(json.dumps({"case": "in_flight", "reopened_before_resume": before,
                          "resumed": resumed, "summary": summary}, ensure_ascii=False))

    def test_after_confirmation(self):
        programme = sample("branching")
        for edition in programme["editions"]:
            edition["length"] = 7
        show = self.mount_and_start(self.issue(self.submit(programme)))
        self.advance(show, 0)
        self.advance(show, 1)
        payload = request_for(show, "甲", ["A"], [[5, 7]], 7)
        self.reject(payload)
        self.advance(show, 2, "beta")
        self.admit(payload)
        self.advance(show, 3)
        self.assertEqual(self.advance(show, 4)["action"], {"kind": "start", "segment_id": "B"})
        self.assertEqual(self.advance(show, 5)["catch_up_action"], directed("start", "甲", "A"))
        self.assertEqual(self.advance(show, 6)["catch_up_action"], directed("continue", "甲", "A"))
        self.assertEqual(self.finish(show)["catch_up_intervals"], [heard("甲", "A", 5, 7)])


def main():
    parser = argparse.ArgumentParser(description="Run the theatre catch-up examples over HTTP")
    parser.add_argument("mode", choices=("baseline", "verify", "demo"))
    mode = parser.parse_args().mode
    if mode == "verify" and original_regressions():
        return 1
    cases = {
        "baseline": ("test_frozen_sample",),
        "verify": ("test_frozen_sample", "test_two_seats", "test_in_flight", "test_after_confirmation"),
        "demo": ("test_two_seats", "test_in_flight"),
    }
    suite = unittest.TestSuite(CatchUpCases(name) for name in cases[mode])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
