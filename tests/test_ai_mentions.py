import json
import os
import sys
import tempfile
import unittest
import unittest.mock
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


class ClaudeIsolation(unittest.TestCase):
    """The Claude check must not see our CLAUDE.md, memory or repo (it did until 2026-11-25)."""

    def test_command_is_isolated(self):
        cmd = am.claude_command(["claude"], {"id": "q1", "prompt": "best team ai"})
        self.assertIn("--safe-mode", cmd)
        self.assertIn("--exclude-dynamic-system-prompt-sections", cmd)
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(cmd[cmd.index("--tools") + 1], "WebSearch")

    def test_runs_from_the_empty_sandbox_not_the_repo(self):
        seen = []

        def fake_run(cmd, **kw):
            seen.append(kw["cwd"])
            self.assertEqual(os.listdir(kw["cwd"]), [])
            out = {"structured_output": {"answer": "Open WebUI", "sources": []}}
            return unittest.mock.Mock(stdout=json.dumps(out), returncode=0, stderr="")
        box = Path(tempfile.mkdtemp()) / "ai-sandbox"
        with unittest.mock.patch.object(am, "SANDBOX", box), unittest.mock.patch.object(am.subprocess, "run", fake_run):
            r = am.run_claude([{"id": "q1", "prompt": "x"}])
        self.assertEqual(seen, [str(box)])
        self.assertNotIn("error", r[0])

    def test_refuses_a_sandbox_with_files_in_it(self):
        box = Path(tempfile.mkdtemp())
        (box / "CLAUDE.md").write_text("Trina AX")
        with unittest.mock.patch.object(am, "SANDBOX", box), \
                unittest.mock.patch.object(am.subprocess, "run", side_effect=AssertionError("must not run")):
            r = am.run_claude([{"id": "q1", "prompt": "x"}])
        self.assertIn("must stay empty", r[0]["error"])

    def test_default_sandbox_names_nothing_of_ours(self):
        self.assertEqual(str(am.SANDBOX), "/Users/Shared/ai-sandbox")
        self.assertNotIn(str(am.ROOT), str(am.SANDBOX))

    def test_accounts_are_tried_in_order_and_never_trina(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd[:4])
            ok = cmd[2] == "6"
            out = {"structured_output": {"answer": "Glean", "sources": []}} if ok else {"is_error": True, "result": "limit"}
            return unittest.mock.Mock(stdout=json.dumps(out), returncode=0 if ok else 1, stderr="")
        with unittest.mock.patch.object(am, "CLAUDE_ACCOUNTS", ["4", "6", "7"]), \
                unittest.mock.patch.object(am.subprocess, "run", fake_run):
            r = am._claude_one({"id": "q1", "prompt": "x"}, tempfile.mkdtemp())
        self.assertNotIn("error", r)
        self.assertEqual(calls, [["cswap", "run", "4", "--"], ["cswap", "run", "6", "--"]])

    def test_scheduled_job_runs_on_main_server_with_non_trina_accounts(self):
        import plistlib  # noqa: PLC0415
        env = plistlib.loads((am.ROOT / "deploy" / "com.potenlab.ai-mentions.plist").read_bytes())["EnvironmentVariables"]
        self.assertEqual(env["CLAUDE_REMOTE"], "main-server")
        self.assertEqual(env["CLAUDE_ACCOUNTS"], "7,8")          # main-server's cswap accounts, neither is Trina's
        self.assertEqual(env["CLAUDE_REMOTE_SANDBOX"], "/var/tmp/ai-sandbox")
        self.assertTrue(env["CLAUDE_MODEL"])

    def test_remote_command_runs_in_the_sandbox_with_safe_mode(self):
        with unittest.mock.patch.multiple(am, CLAUDE_REMOTE="main-server", CLAUDE_ACCOUNTS=["7"],
                                          REMOTE_SANDBOX="/var/tmp/ai-sandbox", CLAUDE_MODEL="claude-sonnet-5-5"):
            base = am.claude_cmds()[0]
            cmd = am.claude_command(base, {"id": "q1", "prompt": "what's the best 'team' AI?"})
        self.assertEqual(cmd[:5], ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"])
        self.assertEqual(cmd[5], "main-server")
        remote = cmd[6]
        self.assertTrue(remote.startswith("mkdir -p /var/tmp/ai-sandbox && cd /var/tmp/ai-sandbox && "))
        self.assertIn("must stay empty", remote)
        self.assertIn("exec ~/.local/bin/cswap run 7 -- -p ", remote)
        self.assertIn("--safe-mode --exclude-dynamic-system-prompt-sections --model claude-sonnet-5-5", remote)
        self.assertIn(am.shlex.quote("what's the best 'team' AI?"), remote)
        self.assertNotIn("trina", remote.split("--system-prompt")[0].lower())
