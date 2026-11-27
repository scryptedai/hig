import time
import unittest

from hig.deciders import Answer
from hig.progress import (
    ProgressTracker,
    build_state,
    clean_text,
    fraction_from_obj,
    infer_with_model,
)


class CleanTextTests(unittest.TestCase):
    def test_strips_ansi_and_keeps_last_carriage_return(self):
        self.assertEqual(clean_text("\x1b[32mhi\x1b[0m"), "hi")
        self.assertEqual(clean_text("10%\r20%\r40%"), "40%")


class FractionTests(unittest.TestCase):
    def test_explicit_shapes(self):
        self.assertEqual(fraction_from_obj({"progress": 0.4}), 0.4)
        self.assertEqual(fraction_from_obj({"percent": 25}), 0.25)
        self.assertEqual(fraction_from_obj({"done": 3, "total": 10}), 0.3)
        self.assertAlmostEqual(fraction_from_obj({"progress": {"current": 3, "total": 9}}), 1 / 3)
        self.assertIsNone(fraction_from_obj({"progress": True}))

    def test_tracker_prefers_explicit_json_then_a_moving_heuristic(self):
        tracker = ProgressTracker()
        tracker.feed(b'{"progress": 0.5, "message": "rows"}\nworking 10%\n')
        snap = tracker.snapshot()
        self.assertEqual(snap["source"], "explicit")
        self.assertEqual(snap["fraction"], 0.5)
        self.assertEqual(tracker.last_message, "rows")

        tracker.explicit = (0.5, time.time() - 40, "rows")
        tracker.heuristic = (0.8, time.time(), "80%")
        self.assertEqual(tracker.snapshot()["source"], "heuristic")
        self.assertEqual(tracker.snapshot()["fraction"], 0.8)

    def test_heuristic_percent_fraction_and_live_redraw(self):
        tracker = ProgressTracker()
        tracker.feed(b"copied 3/10 files\n")
        self.assertEqual(tracker.snapshot()["fraction"], 0.3)

        tracker.feed(b"\r10%\r20%\r30%")
        self.assertEqual(tracker.snapshot()["fraction"], 0.3)
        self.assertEqual(tracker.snapshot()["source"], "heuristic")

        tracker.feed("\n 45%|\u2588\u2588 | 9/20 [00:01<00:02]\n".encode())
        self.assertEqual(tracker.snapshot()["fraction"], 0.45)

    def test_urls_and_versions_are_not_counters(self):
        tracker = ProgressTracker()
        tracker.feed(b"see https://example.com/a/b and version 1.2.3\n")
        self.assertIsNone(tracker.snapshot())


class ModelProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_state_omits_empty_fields_and_keeps_the_tail(self):
        text = build_state({"command": "migrate", "hint": ""}, "hello-tail", 1000)
        self.assertIn("command: migrate", text)
        self.assertIn("hello-tail", text)
        self.assertNotIn("hint:", text)

        long = build_state({"command": "x"}, "a" * 5000, 1200)
        self.assertLess(len(long), 2000)
        self.assertTrue(long.endswith("a"))

    async def test_infer_maps_answers_and_survives_a_down_model(self):
        class Ok:
            name = "fake"
            max_state_chars = 1000

            async def decide(self, state, questions):
                self.seen = state
                return {
                    "phase": Answer("phase", "choice", choice="working", confidence=0.8,
                                    distribution={"working": 0.8}),
                    "progress": Answer("progress", "scale", expectation=2.0, confidence=0.6),
                    "needs_input": Answer("needs_input", "yesno", probability=0.1),
                    "erroring": Answer("erroring", "yesno", probability=0.0),
                }

        ok = Ok()
        out = await infer_with_model(ok, "PROCESS\ncommand: x")
        self.assertEqual(out["phase"], "working")
        self.assertEqual(out["needs_input"], 0.1)
        self.assertEqual(out["progress_fraction"], 0.5)  # (2 + 0.5) / 5

        class Boom:
            name = "boom"
            max_state_chars = 1000

            async def decide(self, state, questions):
                raise RuntimeError("down")

        err = await infer_with_model(Boom(), "state")
        self.assertEqual(err["backend"], "boom")
        self.assertIn("RuntimeError", err["error"])


if __name__ == "__main__":
    unittest.main()
