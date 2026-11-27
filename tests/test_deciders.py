import json
import os
import unittest

import httpx

from hig.deciders import SystemOneDecider, build_decider
from hig.progress import QUESTIONS


def _answers(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    assert request.url.path == "/v1/systemone"
    kinds = {qid: spec["type"] for qid, spec in body["questions"].items()}
    assert kinds == {
        "phase": "choice",
        "progress": "score",
        "needs_input": "noul",
        "erroring": "noul",
    }
    return httpx.Response(200, json={"answers": {
        "phase": {"choice": "working", "probabilities": {"working": 0.8}, "confidence": 0.8},
        "progress": {"score": 3, "confidence": 0.5},
        "needs_input": {"noul": 0.2},
        # erroring omitted on purpose
    }})


class DeciderTests(unittest.IsolatedAsyncioTestCase):
    async def test_systemone_maps_choice_scale_and_yesno(self):
        decider = SystemOneDecider(
            "kev", "http://127.0.0.1:8009", "kev-latest",
            transport=httpx.MockTransport(_answers),
        )
        try:
            answers = await decider.decide("tail", QUESTIONS)
        finally:
            await decider._http.aclose()
        self.assertEqual(answers["phase"].choice, "working")
        self.assertEqual(answers["phase"].distribution["working"], 0.8)
        self.assertEqual(answers["progress"].expectation, 3)
        self.assertEqual(answers["needs_input"].probability, 0.2)
        self.assertAlmostEqual(answers["needs_input"].confidence, abs(2 * 0.2 - 1))
        self.assertEqual(answers["erroring"].error, "missing from response")

    async def test_build_decider_validates_backend(self):
        self.assertIsNone(build_decider({"backend": "none"}))
        with self.assertRaises(ValueError):
            build_decider({"backend": "kev", "kev": {"base_url": "http://127.0.0.1:8009"}})
        with self.assertRaises(ValueError):
            build_decider({"backend": "nope"})

        key = os.environ.pop("LEVANTO_API_KEY", None)
        try:
            with self.assertRaises(ValueError):
                build_decider({"backend": "sage"})
        finally:
            if key is not None:
                os.environ["LEVANTO_API_KEY"] = key

        decider = build_decider({
            "backend": "strands",
            "strands": {"base_url": "http://127.0.0.1:8010", "model": "decider"},
        })
        try:
            self.assertEqual(decider.name, "strands")
            self.assertEqual(decider.model, "decider")
        finally:
            await decider._http.aclose()


if __name__ == "__main__":
    unittest.main()
