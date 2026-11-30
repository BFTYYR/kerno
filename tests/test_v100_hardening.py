"""v1.0.0: scout's JSON extraction and single retry, eye's image sizes and coordinate hygiene, distill candidates, CLI help. Hermetic."""

import base64
import json
import os
import struct
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import project  # noqa: E402
from kerno.instincts import engine  # noqa: E402
from kerno.llm import client, distill, eye, prompts, scout  # noqa: E402
from test_v040_llm_specialists import PNG, LLMEnv  # noqa: E402

GOOD = {"summary": "s", "hits": [{"file": "src/users.py", "line": 1, "why": "entry"}], "risks": [], "start_here": "src/users.py:1"}


def jpeg(width, height, marker=0xC0):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + bytes(9)
    frame = b"\xff" + bytes([marker]) + struct.pack(">HBHHB", 11, 8, height, width, 1) + bytes(3)
    return b"\xff\xd8" + app0 + frame + b"\xff\xd9"


def png(width, height):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height) + bytes(9)


class SequenceMock(LLMEnv):
    def replies(self, *items):
        """Make the mock answer with ``items`` in order (strings are sent verbatim, dicts as JSON)."""
        queue, mock = list(items), self.mock

        class Requests(list):
            def append(inner, body):
                mock.reply = queue.pop(0) if queue else "no more"        # set before the handler builds its answer
                list.append(inner, body)

        mock.requests = Requests()


class JsonExtractionTest(unittest.TestCase):
    def test_thinking_blocks_fences_prose_and_nested_braces(self):
        for text in ('<think>maybe {"a": 0} or {</think>\n```json\n{"a": 1}\n```', 'Use {x} like this: {"a": 1} and {y}', '```\n{"a": 1}\n```\nThanks!'):
            self.assertEqual(client.parse_json_reply(text), {"a": 1}, text)
        self.assertEqual(client.parse_json_reply('{"why": "code says <think> and } here", "n": {"m": 2}}'), {"why": "code says <think> and } here", "n": {"m": 2}})
        for broken in ('{"a": {"b": 1}', '{"a": 1,}', '{ broken {"a": 1} }', "<think>{</think>", ""):
            with self.assertRaises(client.LLMError, msg=broken):
                client.parse_json_reply(broken)


class ScoutRetryTest(SequenceMock):
    def test_first_bad_reply_is_kept_and_retried_once(self):
        self.replies("<think>hm</think> I cannot", GOOD)
        result = scout.run("load_user")
        self.assertEqual((result["attempts"], len(self.mock.requests)), (2, 2))
        first, second = (json.loads(b)["messages"] for b in self.mock.requests)
        self.assertEqual(first[0], second[0])                                            # same static prefix
        self.assertNotIn(scout.RETRY_NOTE, first[1]["content"])
        self.assertTrue(second[1]["content"].endswith(scout.RETRY_NOTE))
        with open(os.path.join(self.home, "last_bad_reply.txt"), encoding="utf-8") as fh:
            kept = fh.read()
        self.assertIn("HTTP 200", kept)
        self.assertIn("I cannot", kept)
        self.assertEqual([r[1] for r in self.rows()], ["bad_reply", "ok"])
        self.assertAlmostEqual(result["usd"], sum(r[2] for r in self.rows()))
        self.assertIn("src/users.py:1", result["dossier"])

    def test_wrong_schema_twice_is_one_clear_error_and_never_a_third_request(self):
        self.replies({"summary": "only"}, "still not json", GOOD)
        with self.assertRaises(client.LLMError) as caught:
            scout.run("load_user")
        message = str(caught.exception)
        self.assertIn("after 2 attempts", message)
        self.assertIn("missing or mistyped", message)
        self.assertIn("last_bad_reply.txt", message)
        self.assertEqual(len(self.mock.requests), 2)

    def test_the_retry_obeys_the_cost_fuse(self):
        self.replies("garbage", GOOD)
        os.environ["KERNO_LLM_DAILY_CAP_USD"] = "0.0001"
        with self.assertRaises(client.Capped):
            scout.run("load_user")
        self.assertEqual(len(self.mock.requests), 1)

    def test_http_errors_are_not_retried(self):
        self.mock.status = 400
        with self.assertRaises(client.LLMError):
            scout.run("load_user")
        self.assertEqual(len(self.mock.requests), 1)


class EyeGeometryTest(LLMEnv):
    def shot(self, name, data):
        return self.write(name, data)

    def test_dimensions_from_png_and_jpeg_headers(self):
        self.assertEqual(eye.read_image_dimensions(self.shot("a.png", png(480, 320))), (480, 320))
        self.assertEqual(eye.read_image_dimensions(self.shot("b.png", PNG)), (1, 1))
        for marker in (0xC0, 0xC1, 0xC2, 0xC3):
            self.assertEqual(eye.read_image_dimensions(self.shot("c.jpg", jpeg(1440, 900, marker))), (1440, 900), marker)
        for data in (b"", b"GIF89a....", png(480, 320)[:18], b"\xff\xd8\xff\xe0\x00", b"\xff\xd8\xff\xd9", jpeg(5, 5)[:24]):
            self.assertIsNone(eye.read_image_dimensions(self.shot("bad.bin", data)), data)
        self.assertIsNone(eye.read_image_dimensions(os.path.join(self.tmp, "missing.png")))

    def test_boxes_are_clipped_or_dropped_and_impossible_pixels_never_reach_the_output(self):
        self.assertEqual(eye.clean_bbox([-5, 10, 600, 50.26]), [0.0, 10.0, 100.0, 50.3])
        for bad in ([10, 10, 10, 20], [120, 0, 130, 10], [1, 2, 3], "0,0,1,1", [True, 0, 5, 5], [float("nan"), 0, 5, 5], [float("inf"), 0, 5, 5], None):
            self.assertIsNone(eye.clean_bbox(bad), bad)
        path = self.shot("s.png", png(480, 320) + base64.b64decode("AAAA"))
        self.mock.reply = {"verdict": "issues", "low_contrast_text": "faint strip at y≈290", "findings": [
            {"image": 9, "severity": "SEVERE", "category": "nonsense", "region": "sidebar", "bbox_pct": [70, 60, 600, 700],
             "element": "bar (x≈376–600, y≈222–268)", "problem": "ends at 600px, at (600, 240), x = 590, x 600", "fix": "keep a 16px margin"}]}
        result = eye.run(path)
        finding = result["report"]["findings"][0]
        self.assertEqual((finding["image"], finding["severity"], finding["category"], finding["region"], finding["bbox_pct"]), (1, "medium", "other", "full-page", [70.0, 60.0, 100.0, 100.0]))
        text = eye.render(result) + json.dumps(result["report"])
        for impossible in ("600", "590", "376", "≈290"):
            self.assertNotIn(impossible, text)
        self.assertIn("16px margin", text)
        self.assertIn("480 x 320 pixels", self.mock.requests[0])
        self.assertIn("480x320", text)
        self.assertIn(eye.WCAG_NOTE, text)

    def test_prompt_asks_for_regions_percent_boxes_and_the_low_contrast_check(self):
        for needle in ('"low_contrast_text"', "faded, dark-on-dark, light-on-light, or red-on-dark", '"bbox_pct"', "NEVER give pixel coordinates"):
            self.assertIn(needle, prompts.EYE)
        self.assertIn("low_contrast_text", prompts.CATEGORIES)
        path = self.shot("s.png", PNG)
        self.mock.reply = {"verdict": "ok", "findings": []}
        self.assertIn("NOT reported by the model", eye.run(path)["report"]["low_contrast_text"])


class DistillIsolationTest(LLMEnv):
    def test_rules_from_isolated_evidence_stay_candidates(self):
        repo_id = project.resolve().repo_id
        for number, why in enumerate(("fail -> pass after adding --timeout", "fail -> pass after forcing UTF-8")):
            engine.add("seed rule %d" % number, why, repo_id, source="kerno_run", fail_run_id=number * 2 + 1, pass_run_id=number * 2 + 2)
        self.mock.reply = {"rules": [{"rule": "Pass --timeout to every network command.", "evidence": "run 1"}, {"rule": "Open files with encoding utf-8.", "evidence": "run 2"}]}
        result = distill.run(apply=True)
        rows = engine.list_rules(repo_id, "all")
        self.assertEqual(len(result["added"]), 2)
        self.assertEqual({r["status"] for r in rows}, {"candidate"})
        self.assertEqual(engine.approved_rules(repo_id), [])
        self.assertEqual([r[:2] for r in self.rows()], [("distill", "ok")])


class CliTest(unittest.TestCase):
    def test_help_exits_zero(self):
        for flag in ("--help", "-h"):
            done = subprocess.run([sys.executable, "-I", "-S", os.path.join(ROOT, "bin", "kerno_cli.py"), flag], capture_output=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(b"kerno doctor", done.stdout)


if __name__ == "__main__":
    unittest.main()
