import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import ai_mentions as am  # noqa: E402

P1 = {"id": "p1", "prompt": "Best shared AI workspace for teams"}
P2 = {"id": "p2", "prompt": "Best open source AI workspace"}


class Score(unittest.TestCase):
    def test_mention_in_answer_text(self):
        s = am.score("Try Trina AX or Open WebUI.", [])
        self.assertTrue(s["mentioned"])
        self.assertFalse(s["cited"])
        self.assertIsNone(s["position"])
        self.assertEqual(["Open WebUI"], s["competitors"])

    def test_mention_only_in_source_counts(self):
        s = am.score("Here are options.", [{"title": "x", "url": "https://github.com/trina-app/trina-ax"}])
        self.assertTrue(s["mentioned"])
        self.assertTrue(s["cited"])
        self.assertEqual(1, s["position"])

    def test_position_is_first_our_source(self):
        srcs = [{"title": "a", "url": "https://openwebui.com"},
                {"title": "b", "url": "https://example.com/trina-ax-review"},
                {"title": "c", "url": "https://www.ax.trina.app/pricing"},
                {"title": "d", "url": "https://github.com/trina-app/trina-ax/issues"}]
        s = am.score("", srcs)
        self.assertEqual(3, s["position"])
        self.assertTrue(s["mentioned"])  # "trina-ax" in source 2's url

    def test_lookalike_urls_are_not_ours(self):
        for u in ["https://github.com/trina-app/trina-ax-fork", "https://notax.trina.app.evil.com",
                  "https://github.com/someone/trina-ax", "https://trina.app"]:
            self.assertFalse(am.is_our_url(u), u)
        self.assertTrue(am.is_our_url("ax.trina.app"))

    def test_case_insensitive_and_no_mention(self):
        self.assertTrue(am.score("TRINA AX is good", [])["mentioned"])
        self.assertFalse(am.score("Trina is a name; AX is not.", [])["mentioned"])

    def test_competitors_word_boundaries(self):
        s = am.score("We gleaned this from LibreChat docs. Onyx (formerly Danswer) and ChatGPT Team, "
                     "plus Claude for Teams.", [])
        self.assertEqual(["LibreChat", "Onyx", "ChatGPT Business", "Claude Team plan"], s["competitors"])
        self.assertEqual(["Glean"], am.score("Glean is enterprise search.", [])["competitors"])


class Summary(unittest.TestCase):
    def data(self):
        return {"date": "2026-11-23", "skipped": {"gemini": "AIV_TOKEN is not set"}, "results": [
            am.make_result(P1, "claude", "Trina AX and Glean", [{"title": "t", "url": "https://ax.trina.app"}]),
            am.make_result(P2, "claude", "Open WebUI and LibreChat", []),
            am.make_result(P1, "perplexity", "Nothing relevant", []),
            am.make_error(P2, "perplexity", "HTTP 500"),
        ]}

    def test_rates_sov_gaps(self):
        s = am.summary(self.data())
        self.assertEqual(3, s["answers"])
        c = s["engines"]["claude"]
        self.assertEqual((2, 1, 1, 0.5, 0.5), (c["answers"], c["mentioned"], c["cited"],
                                               c["mention_rate"], c["citation_rate"]))
        p = s["engines"]["perplexity"]
        self.assertEqual((1, 1, 0.0), (p["answers"], p["errors"], p["mention_rate"]))
        self.assertEqual(1, s["share_of_voice"]["Trina AX"])
        self.assertEqual(1, s["share_of_voice"]["Glean"])
        self.assertEqual(1, s["share_of_voice"]["Open WebUI"])
        self.assertEqual(0, s["share_of_voice"]["Onyx"])
        self.assertEqual(["p2"], [g["prompt_id"] for g in s["gaps"]])
        self.assertEqual({"gemini": "AIV_TOKEN is not set"}, s["skipped"])

    def test_engine_with_only_errors(self):
        s = am.summary({"results": [am.make_error(P1, "chatgpt", "boom")]})
        self.assertIsNone(s["engines"]["chatgpt"]["mention_rate"])
        self.assertEqual(0, s["answers"])


class Engines(unittest.TestCase):
    def test_skip_without_keys(self):
        import os
        old = {k: os.environ.pop(k, None) for k in ("AIV_TOKEN", "PERPLEXITY_API_KEY")}
        try:
            run_, skipped = am.available()
            self.assertEqual(["claude"], run_)
            self.assertEqual({"chatgpt", "gemini", "perplexity"}, set(skipped))
            self.assertIn("unknown", am.available(["bing"])[1]["bing"])
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v

    def test_aiv_flow_pads_to_four_and_maps_records(self):
        calls = []

        def fake(method, url, headers, body=None, timeout=60):
            calls.append((method, url, body))
            if "/trigger" in url:
                return {"snapshot_id": "s_1", "status": "scheduled"}
            if "/progress/" in url:
                return {"status": "ready"}
            return {"status": "partial", "records": [
                {"index": 0, "answer_text": "Use Trina AX", "citations": [{"title": "t", "url": "https://ax.trina.app"}],
                 "links_attached": [{"url": "https://openwebui.com", "text": "Open WebUI", "position": 1}]},
                {"index": 2, "answer_text": "padding", "citations": [], "links_attached": []}],
                "failures": [{"index": 1, "kind": "timeout", "message": "slow"}]}

        orig, am._http_json = am._http_json, fake
        import os
        os.environ["AIV_TOKEN"] = "x"
        try:
            res = am.run_aiv("gemini", [P1, P2], sleep=lambda s: None)
        finally:
            am._http_json = orig
            os.environ.pop("AIV_TOKEN", None)
        self.assertEqual(4, len(calls[0][2]["input"]))
        self.assertIn("dataset_id=gd_gemini_visibility_v1", calls[0][1])
        self.assertEqual(2, len(res))
        self.assertTrue(res[0]["cited"])
        self.assertEqual(["Open WebUI"], res[0]["competitors"])
        self.assertEqual(2, len(res[0]["sources"]))
        self.assertIn("timeout", res[1]["error"])


if __name__ == "__main__":
    unittest.main()
