"""Offline tests for the doubleread job. Fake engine outputs only; no network, no keys.

The peer statistics below for Apna Sahakari Bank (n=22, p25 14.38, median
15.565) and its 3.54 CRAR and 42.79 CASA readings are the figures the job was
written to review. Floors used here are illustrative test inputs, not
regulatory figures.
"""

import io
import json
import os
import pathlib
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from financial_evidence import e2b  # noqa: E402
from financial_evidence.e2b import __main__ as cli  # noqa: E402
from financial_evidence.e2b import doubleread as dr  # noqa: E402
from financial_evidence.e2b import jobs  # noqa: E402

try:
    from PIL import Image
except ImportError:  # pragma: no cover - Pillow is optional
    Image = None

APNA_PEERS = {"n": 22, "p25": 14.38, "median": 15.565}
APNA_PRIOR_CRAR = [
    {"engine": "tesseract", "engine_version": "5.5.2", "config": "psm 6, 300 dpi crop", "text": "3.54%"},
    {"engine": "tesseract", "engine_version": "5.5.2", "config": "psm 7, 300 dpi crop", "text": "3.54 %"},
]
IMAGE_URL = "https://images.example.org/disclosures/apna-sahakari/basel-page.png"
AZURE_HOST = "unit-test.cognitiveservices.azure.com"


def tesseract(text, **extra):
    return dict({"engine": "tesseract", "text": text}, **extra)


def azure(text, **extra):
    return dict({"engine": "azure_docintel", "text": text}, **extra)


class NormaliseTests(unittest.TestCase):
    def test_common_forms(self):
        cases = {
            "3.54 %": 3.54, "3.54%": 3.54, "3,54": 3.54, "3,54 %": 3.54, "15.56%": 15.56,
            "15.565": 15.565, " 42.79 ": 42.79, "CRAR 3.54%": 3.54, "3.54 per cent": 3.54,
            "3.54 o/o": 3.54, "0.5": 0.5, "12": 12.0, "1,234.50": 1234.5, "1,23,456.78": 123456.78,
            "-2.1": -2.1, "\u22122.1": -2.1, "(2.10)": -2.1, "3.54.": 3.54, "3.54\u00a0%": 3.54,
            3.54: 3.54, 7: 7.0,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertAlmostEqual(dr.normalise_reading(text), expected)

    def test_ocr_letters_only_inside_a_number(self):
        self.assertAlmostEqual(dr.normalise_reading("3.5O"), 3.5)
        self.assertAlmostEqual(dr.normalise_reading("O.54"), 0.54)
        self.assertAlmostEqual(dr.normalise_reading("1O.2"), 10.2)
        self.assertAlmostEqual(dr.normalise_reading("l5.56%"), 15.56)
        self.assertIsNone(dr.normalise_reading("O"))  # no real digit: not a number
        self.assertIsNone(dr.normalise_reading("OO.OO"))
        self.assertIsNone(dr.normalise_reading("3.5B"))  # B is not a safe substitute

    def test_ambiguous_or_empty_is_none(self):
        for text in (None, "", "   ", "abc", "%", "3.54 15.56", "1,234", "15,565", "3.5.4", ".54", "3.",
                     "1.234,56", "CRAR3.54", True, False, float("nan"), float("inf"), ["3.54"], "9" * 201):
            with self.subTest(text=text):
                self.assertIsNone(dr.normalise_reading(text))


class CompareTests(unittest.TestCase):
    def test_statuses(self):
        self.assertEqual(dr.compare_readings(3.54, "3.54 %")["status"], "agree")
        self.assertEqual(dr.compare_readings("15.56", "15.565")["status"], "agree")
        self.assertEqual(dr.compare_readings(3.54, 13.54)["status"], "disagree")
        single = dr.compare_readings(3.54, None)
        self.assertEqual(single["status"], "single_source")
        self.assertEqual((single["primary"], single["secondary"]), (3.54, None))
        self.assertEqual(dr.compare_readings(None, "garbled")["status"], "no_reading")

    def test_tolerance(self):
        self.assertEqual(dr.compare_readings(3.54, 3.59)["status"], "agree")  # boundary is inclusive
        self.assertEqual(dr.compare_readings(3.54, 3.60)["status"], "disagree")
        self.assertEqual(dr.compare_readings(3.54, 3.55, tolerance_abs=0)["status"], "disagree")
        self.assertEqual(dr.compare_readings(3.54, 3.55)["difference"], 0.01)
        with self.assertRaises(ValueError):
            dr.compare_readings(1, 1, tolerance_abs=-0.1)


class PlausibilityTests(unittest.TestCase):
    def test_apna_sahakari_crar_is_implausible_against_peers(self):
        self.assertEqual(dr.plausibility("crar_pct", 3.54, APNA_PEERS), ["implausible_vs_peers"])

    def test_supervisory_action_silences_the_peer_flag_only(self):
        self.assertEqual(dr.plausibility("crar_pct", 3.54, APNA_PEERS, supervisory_action=True), [])
        # 10.0 is an illustrative test floor, not a regulatory figure.
        self.assertEqual(dr.plausibility("crar_pct", 3.54, APNA_PEERS, floor=10.0, supervisory_action=True),
                         ["below_regulatory_floor"])

    def test_half_iqr_rule_when_p75_is_known(self):
        peers = {"p25": 14.38, "median": 15.565, "p75": 16.0}  # threshold 14.38 - 0.81 = 13.57
        self.assertEqual(dr.plausibility("crar_pct", 13.9, peers), [])
        self.assertEqual(dr.plausibility("crar_pct", 13.0, peers), ["implausible_vs_peers"])
        self.assertEqual(dr.plausibility("crar_pct", 14.0, {"p25": 14.38}), ["implausible_vs_peers"])
        self.assertEqual(dr.plausibility("crar_pct", 15.0, APNA_PEERS), [])

    def test_floor_is_only_what_the_caller_passes(self):
        self.assertEqual(dr.plausibility("crar_pct", 3.54), [])
        self.assertEqual(dr.plausibility("crar_pct", 3.54, floor={"value": 10.0, "source": "test"}),
                         ["below_regulatory_floor"])
        self.assertIsNone(dr.DEFAULT_FLOORS["crar"]["value"])
        self.assertEqual(dr.DEFAULT_FLOORS["crar"]["status"], "needs_source")
        self.assertTrue(dr.DEFAULT_FLOORS["crar"]["reviewer_must_confirm"])
        self.assertEqual(set(dr.DEFAULT_FLOORS), {"crar"})

    def test_out_of_range_for_share_of_whole_percentages(self):
        self.assertEqual(dr.plausibility("casa_pct", -1), ["out_of_range"])
        self.assertEqual(dr.plausibility("gnpa_pct", 101), ["out_of_range"])
        self.assertEqual(dr.plausibility("lcr_pct", 130), [])  # LCR can exceed 100
        self.assertEqual(dr.plausibility("lcr_pct", 130, is_percent=True), ["out_of_range"])
        self.assertEqual(dr.plausibility("crar_pct", None, APNA_PEERS), [])


class DecideTests(unittest.TestCase):
    def test_apna_sahakari_crar_is_held(self):
        flags = dr.plausibility("crar_pct", 3.54, APNA_PEERS)
        verdict = dr.decide(APNA_PRIOR_CRAR, flags)
        self.assertEqual(verdict["decision"], "hold_for_review")
        self.assertEqual(verdict["independent_sources"], 1)  # two tesseract runs are one source
        self.assertEqual(verdict["comparison"]["status"], "single_source")
        self.assertIn("single_source", verdict["reasons"])
        self.assertIn("flag:implausible_vs_peers", verdict["reasons"])
        self.assertIsNone(verdict["value"])
        self.assertEqual(verdict["candidate_value"], 3.54)
        self.assertEqual(verdict["sources"]["tesseract"]["runs"], 2)

    def test_apna_sahakari_casa_single_source_is_held(self):
        verdict = dr.decide([tesseract("42.79")], dr.plausibility("casa_pct", 42.79))
        self.assertEqual(verdict["decision"], "hold_for_review")
        self.assertEqual(verdict["reasons"], ["single_source"])

    def test_two_independent_engines_that_agree_publish(self):
        verdict = dr.decide([tesseract("15.56%"), azure("15.56 %")], [])
        self.assertEqual(verdict["decision"], "publish")
        self.assertEqual(verdict["value"], 15.56)
        self.assertEqual(verdict["independent_sources"], 2)
        self.assertEqual(verdict["comparison"]["status"], "agree")
        self.assertEqual(verdict["reasons"], [])

    def test_disagreement_holds(self):
        verdict = dr.decide([tesseract("3.54"), azure("13.54")], [])
        self.assertEqual(verdict["decision"], "hold_for_review")
        self.assertIn("engines_disagree", verdict["reasons"])
        self.assertEqual(verdict["comparison"]["status"], "disagree")

    def test_same_engine_with_any_settings_is_one_source(self):
        readings = [tesseract("3.54", config="psm 6"), tesseract("3.54", config="psm 7"),
                    {"engine": "Tesseract 5.5.2", "text": "3.54", "config": "otsu x3"}]
        verdict = dr.decide(readings, [])
        self.assertEqual(verdict["independent_sources"], 1)
        self.assertEqual(verdict["decision"], "hold_for_review")
        self.assertEqual(dr.engine_family("tesseract-5.5.2"), "tesseract")
        self.assertEqual(dr.engine_family("Azure Document Intelligence"), "azure_docintel")

    def test_disagreement_inside_one_engine_holds(self):
        verdict = dr.decide([tesseract("3.54"), tesseract("8.54"), azure("3.54")], [])
        self.assertEqual(verdict["decision"], "hold_for_review")
        self.assertIn("same_engine_disagreement:tesseract", verdict["reasons"])

    def test_agreement_with_an_open_flag_holds(self):
        verdict = dr.decide([tesseract("3.54"), azure("3.54")], ["implausible_vs_peers"])
        self.assertEqual(verdict["decision"], "hold_for_review")
        self.assertEqual(verdict["reasons"], ["flag:implausible_vs_peers"])

    def test_a_named_reviewer_can_clear_a_flag(self):
        readings = [tesseract("3.54"), azure("3.54")]
        unnamed = dr.decide(readings, ["implausible_vs_peers"], cleared_flags={"implausible_vs_peers": {"note": "ok"}})
        self.assertEqual(unnamed["decision"], "hold_for_review")
        named = dr.decide(readings, ["implausible_vs_peers"],
                          cleared_flags={"implausible_vs_peers": {"reviewer": "R. Reviewer", "note": "checked"}})
        self.assertEqual(named["decision"], "publish")
        self.assertEqual(named["cleared_flags"]["implausible_vs_peers"]["reviewer"], "R. Reviewer")

    def test_a_named_person_counts_as_an_independent_reader(self):
        verdict = dr.decide([tesseract("42.79"), {"engine": "human", "text": "42.79", "reviewer": "R. Reviewer"}], [])
        self.assertEqual(verdict["decision"], "publish")
        anonymous = dr.decide([tesseract("42.79"), {"engine": "human", "text": "42.79"}], [])
        self.assertIn("human_reading_without_reviewer", anonymous["reasons"])
        self.assertEqual(anonymous["decision"], "hold_for_review")

    def test_unrecognised_engine_holds(self):
        verdict = dr.decide([tesseract("3.54"), {"engine": "mystery_ocr", "text": "3.54"}], [])
        self.assertIn("unrecognised_engine:mystery_ocr", verdict["reasons"])
        self.assertEqual(verdict["decision"], "hold_for_review")

    def test_no_reading(self):
        verdict = dr.decide([tesseract("garbled")], [])
        self.assertEqual(verdict["reasons"], ["no_reading"])
        self.assertIn("no_number_from:tesseract", verdict["notes"])


class FakeCompleted:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, "", returncode


def png(width=40, height=20, colour=255, box=None):
    picture = Image.new("RGB", (width, height), (colour, colour, colour))
    if box:
        for x in range(box[0], box[2]):
            for y in range(box[1], box[3]):
                picture.putpixel((x, y), (10, 10, 10))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


class TesseractAdapterTests(unittest.TestCase):
    def test_missing_binary_is_reported_not_raised(self):
        with mock.patch.object(dr.shutil, "which", return_value=None):
            reading = dr.tesseract_read(b"not used")
        self.assertEqual(reading["status"], "unavailable")
        self.assertIsNone(reading["value"])

    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_preprocessing_and_command(self):
        seen = {}

        def run(command, **kwargs):
            if command[1] == "--version":
                return FakeCompleted("tesseract 5.5.2\n leptonica-1.84.1\n")
            seen["command"] = command
            seen["image"] = Image.open(command[1]).copy()
            return FakeCompleted("3.54%\n")

        reading = dr.tesseract_read(png(box=(5, 5, 15, 15)), [0, 0, 20, 10], binary="/fake/tesseract", run=run)
        self.assertEqual(reading["status"], "ok")
        self.assertEqual(reading["value"], 3.54)
        self.assertEqual(reading["engine_version"], "5.5.2")
        self.assertIn("--psm", seen["command"])
        self.assertIn("tessedit_char_whitelist=" + dr.TESSERACT_WHITELIST, seen["command"])
        prepared = seen["image"]
        self.assertEqual(prepared.size, (60, 30))  # crop 20x10, upscaled x3
        self.assertEqual(prepared.mode, "L")
        self.assertLessEqual(set(prepared.tobytes()), {0, 255})  # thresholded to black and white
        self.assertIn("threshold otsu", reading["config"])

    def test_failure_and_no_number(self):
        image = png() if Image is not None else b"raw"
        failing = dr.tesseract_read(image, binary="/fake/tesseract",
                                    run=lambda command, **kw: FakeCompleted("", returncode=1))
        self.assertEqual(failing["status"], "error")
        garbled = dr.tesseract_read(image, binary="/fake/tesseract",
                                    run=lambda command, **kw: FakeCompleted("~~"))
        self.assertEqual(garbled["status"], "no_number")

        def timeout(command, **kwargs):
            if command[1] == "--version":
                return FakeCompleted("tesseract 5.5.2")
            raise subprocess.TimeoutExpired(command, 1)
        self.assertEqual(dr.tesseract_read(image, binary="/fake/tesseract", run=timeout)["status"], "error")

    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_unreadable_image_and_bad_crop_are_errors(self):
        run = lambda command, **kw: FakeCompleted("3.54")  # noqa: E731
        self.assertEqual(dr.tesseract_read(b"not an image", binary="/fake/tesseract", run=run)["status"], "error")
        outside = dr.tesseract_read(png(), [0, 0, 400, 400], binary="/fake/tesseract", run=run)
        self.assertEqual(outside["status"], "error")
        self.assertIn("outside", outside["detail"])

    def test_crop_without_pillow_is_unavailable(self):
        with mock.patch.dict(sys.modules, {"PIL": None}):
            reading = dr.tesseract_read(b"raw", [0, 0, 5, 5], binary="/fake/tesseract",
                                        run=lambda command, **kw: FakeCompleted("3.54"))
            uncropped = dr.tesseract_read(b"raw", binary="/fake/tesseract",
                                          run=lambda command, **kw: FakeCompleted("3.54"))
        self.assertEqual(reading["status"], "unavailable")
        self.assertEqual(uncropped["status"], "ok")
        self.assertIn("Pillow not installed", uncropped["config"])

    def test_otsu_splits_a_bimodal_histogram(self):
        histogram = [0] * 256
        histogram[30], histogram[220] = 500, 500
        cut = dr.otsu_threshold(histogram)
        self.assertTrue(30 <= cut < 220)
        self.assertEqual(dr.otsu_threshold([0] * 256), 127)


class FakeResponse:
    def __init__(self, status=200, headers=None, body=None):
        self.status = status
        self.headers = headers or {}
        self._body = json.dumps(body or {}).encode("utf-8")
        self.closed = False

    def read(self):
        return self._body

    def close(self):
        self.closed = True


class AzureAdapterTests(unittest.TestCase):
    KEY = "unit-test-placeholder-not-a-key"
    ENDPOINT = f"https://{AZURE_HOST}/"

    def opener(self, operation_host=AZURE_HOST, content="3.54%"):
        calls = []
        polls = iter([{"status": "running"}, {"status": "succeeded", "analyzeResult": {
            "modelId": "prebuilt-read", "apiVersion": "2024-11-30", "content": content,
            "pages": [{"words": [{"content": content, "confidence": 0.91}]}]}}])

        def open_(request, timeout=None):
            calls.append(request)
            if request.get_method() == "POST":
                return FakeResponse(202, {"Operation-Location": f"https://{operation_host}/op/1?api-version=2024-11-30"})
            return FakeResponse(200, body=next(polls))
        return open_, calls

    def test_off_without_configuration(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            reading = dr.azure_docintel_read(b"image")
        self.assertEqual(reading["status"], "not_configured")

    def test_reads_through_the_rest_api_and_keeps_the_key_out(self):
        opener, calls = self.opener()
        env = {dr.AZURE_ENDPOINT_ENV: self.ENDPOINT, dr.AZURE_KEY_ENV: self.KEY}
        with mock.patch.dict(os.environ, env, clear=True):
            reading = dr.azure_docintel_read(b"image", allowed_hosts={AZURE_HOST}, opener=opener,
                                             sleep=lambda s: None)
        self.assertEqual(reading["status"], "ok")
        self.assertEqual(reading["value"], 3.54)
        self.assertEqual(reading["min_word_confidence"], 0.91)
        self.assertIn("/documentintelligence/documentModels/prebuilt-read:analyze", calls[0].full_url)
        self.assertEqual(calls[0].get_header("Ocp-apim-subscription-key"), self.KEY)
        self.assertEqual(len(calls), 3)
        self.assertNotIn(self.KEY, json.dumps(reading))

    def test_refuses_undeclared_hosts_and_foreign_operation_urls(self):
        opener, calls = self.opener()
        reading = dr.azure_docintel_read(b"image", endpoint=self.ENDPOINT, key=self.KEY,
                                         allowed_hosts={"other.example.org"}, opener=opener)
        self.assertEqual(reading["status"], "host_not_declared")
        self.assertEqual(calls, [])
        opener, calls = self.opener(operation_host="elsewhere.example.org")
        reading = dr.azure_docintel_read(b"image", endpoint=self.ENDPOINT, key=self.KEY, opener=opener)
        self.assertEqual(reading["status"], "error")
        self.assertEqual(len(calls), 1)  # the key never went to the other host
        self.assertNotIn(self.KEY, json.dumps(reading))
        plain = dr.azure_docintel_read(b"image", endpoint=f"http://{AZURE_HOST}", key=self.KEY, opener=opener)
        self.assertEqual(plain["status"], "error")


def fake_fetch_for(images):
    def fetch(url, accept="*/*", timeout=30, max_bytes=50_000_000):
        if url not in images:
            raise PermissionError("not in the fake")
        body = images[url]
        return body, {"url": url, "sha256": "fake", "bytes": len(body), "retrieved_utc": "2026-12-12T00:00:00+00:00"}
    return fetch


def apna_items():
    return [
        {"bank": "Apna Sahakari Bank", "metric": "crar_pct", "image_url": IMAGE_URL, "crop": [0, 0, 20, 10],
         "prior_readings": APNA_PRIOR_CRAR, "peers": APNA_PEERS,
         "note": "Only enforcement record on file is a 2021 penalty; no supervisory action recorded."},
        {"bank": "Apna Sahakari Bank", "metric": "casa_pct", "image_url": IMAGE_URL, "crop": [0, 10, 20, 20],
         "prior_readings": [{"engine": "tesseract", "engine_version": "5.5.2", "text": "42.79"}]},
    ]


class RunItemsTests(unittest.TestCase):
    def test_apna_sahakari_with_tesseract_only_stays_held(self):
        engines = {"tesseract": lambda image, crop: dict(tesseract("3.54" if crop[1] == 0 else "42.79"),
                                                         status="ok")}
        job = e2b.build("doubleread", items=apna_items())
        result = dr.run_items(job.params, fake_fetch_for({IMAGE_URL: b"png"}), engines=engines)
        crar, casa = result["figures"]
        self.assertEqual(crar["decision"], "hold_for_review")
        self.assertIn("single_source", crar["reasons"])
        self.assertIn("flag:implausible_vs_peers", crar["reasons"])
        self.assertIsNone(crar["value"])
        self.assertEqual(crar["candidate_value"], 3.54)
        self.assertEqual(crar["peers"]["basis"], "caller_supplied")
        self.assertEqual(crar["image"]["url"], IMAGE_URL)
        self.assertEqual(casa["decision"], "hold_for_review")
        self.assertEqual(casa["reasons"], ["single_source"])
        self.assertEqual(result["summary"], {"publish": 0, "hold_for_review": 2})

    def test_second_engine_agreeing_and_failing_image(self):
        items = [{"bank": "Example UCB", "metric": "crar_pct", "image_url": IMAGE_URL,
                  "prior_readings": [{"engine": "tesseract", "text": "15.56"}]},
                 {"bank": "Example UCB", "metric": "casa_pct", "image_url": "https://images.example.org/missing.png",
                  "prior_readings": [{"engine": "tesseract", "text": "40.1"}]}]
        job = e2b.build("doubleread", items=items, engines=["azure_docintel"], azure_endpoint_host=AZURE_HOST)
        engines = {"azure_docintel": lambda image, crop: dict(azure("15.56%"), status="ok")}
        result = dr.run_items(job.params, fake_fetch_for({IMAGE_URL: b"png"}), engines=engines)
        published, missing = result["figures"]
        self.assertEqual(published["decision"], "publish")
        self.assertEqual(published["value"], 15.56)
        self.assertEqual(missing["decision"], "hold_for_review")
        self.assertEqual(missing["reasons"][0], "image_unavailable")

    def test_engine_not_configured_is_a_note_and_still_held(self):
        job = e2b.build("doubleread", image_url=IMAGE_URL, bank="Example UCB", metric="CRAR pct",
                        prior_readings=[{"engine": "tesseract", "text": "15.56"}],
                        engines="tesseract,azure_docintel", azure_endpoint_host=AZURE_HOST)
        engines = {"tesseract": lambda image, crop: dict(tesseract("15.56"), status="ok"),
                   "azure_docintel": lambda image, crop: dict(azure(None), status="not_configured")}
        figure = dr.run_items(job.params, fake_fetch_for({IMAGE_URL: b"png"}), engines=engines)["figures"][0]
        self.assertEqual(figure["metric"], "crar_pct")
        self.assertEqual(figure["decision"], "hold_for_review")
        self.assertIn("engine_not_run:azure_docintel:not_configured", figure["notes"])


class JobBuildTests(unittest.TestCase):
    def test_registered_builds_and_compiles(self):
        self.assertIn("doubleread", [item["name"] for item in e2b.list_jobs()])
        job = jobs.build("doubleread", items=apna_items(), peers={"crar_pct": APNA_PEERS})
        self.assertEqual(job.name, "doubleread")
        self.assertEqual(job.hosts, ("images.example.org",))
        self.assertEqual(job.packages, ())
        compile(job.code, "<doubleread>", "exec")
        self.assertTrue(job.code.rstrip().endswith("emit(run_items(PARAMS, fetch, allowed_hosts=_HOSTS))"))
        self.assertEqual(job.params["engines"], ["tesseract"])

    def test_hosts_come_from_params(self):
        job = jobs.build("doubleread", items=apna_items(), engines=["tesseract", "azure_docintel"],
                         azure_endpoint_host=AZURE_HOST)
        self.assertEqual(job.hosts, tuple(sorted(("images.example.org", AZURE_HOST))))
        self.assertEqual(job.egress, sorted(("images.example.org", AZURE_HOST)))

    def test_azure_key_never_reaches_the_code_or_params(self):
        env = {dr.AZURE_KEY_ENV: "unit-test-placeholder-not-a-key", dr.AZURE_ENDPOINT_ENV: f"https://{AZURE_HOST}/"}
        with mock.patch.dict(os.environ, env):
            job = jobs.build("doubleread", items=apna_items(), engines=["azure_docintel"],
                             azure_endpoint_host=AZURE_HOST)
        self.assertNotIn("unit-test-placeholder-not-a-key", job.code)
        self.assertNotIn(f"https://{AZURE_HOST}/", json.dumps(job.params))

    def test_sandbox_code_is_self_contained_and_runs_with_fakes(self):
        core = dr.sandbox_core_source()
        self.assertNotIn("financial_evidence", core)
        self.assertNotIn("from .", core)
        job = jobs.build("doubleread", items=apna_items())
        head, _, _ = job.code.rpartition("emit(run_items(")
        namespace = {"__name__": "doubleread_sandbox_check"}
        exec(compile(head, "<doubleread-sandbox>", "exec"), namespace)  # PRELUDE + core, as the sandbox runs it
        engines = {"tesseract": lambda image, crop: dict(namespace["_blank_reading"]("tesseract"), status="unavailable")}
        result = namespace["run_items"](namespace["PARAMS"], fake_fetch_for({IMAGE_URL: b"png"}),
                                        allowed_hosts=namespace["_HOSTS"], engines=engines)
        crar = result["figures"][0]
        self.assertEqual(crar["decision"], "hold_for_review")
        self.assertIn("flag:implausible_vs_peers", crar["reasons"])
        self.assertIn("engine_not_run:tesseract:unavailable", crar["notes"])
        self.assertEqual(namespace["_HOSTS"], frozenset({"images.example.org"}))

    def test_bad_parameters_never_become_code(self):
        good = apna_items()[0]
        bad_items = [
            dict(good, image_url="http://images.example.org/a.png"),
            dict(good, image_url="https://user:pw@images.example.org/a.png"),
            dict(good, image_url="https://images.example.org:8443/a.png"),
            dict(good, image_url="https://10.0.0.1/a.png"),
            dict(good, crop=[10, 0, 5, 5]),
            dict(good, crop=[0, 0, 5]),
            dict(good, peers={"p25": 16.0, "median": 15.0}),
            dict(good, floor={"value": 9.0}),  # a floor needs its source
            dict(good, cleared_flags={"implausible_vs_peers": {"note": "no reviewer"}}),
            dict(good, prior_readings=[{"engine": "tesseract"}]),
            dict(good, metric="CRAR; drop"),
            dict(good, unexpected=1),
        ]
        for item in bad_items:
            with self.subTest(item=item), self.assertRaises(ValueError):
                jobs.build("doubleread", items=[item])
        for kwargs in (dict(items=[]), dict(items=[good] * 51), dict(items=[good], engines=["easyocr"]),
                       dict(items=[good], engines=["azure_docintel"]),
                       dict(items=[good], azure_endpoint_host=AZURE_HOST),
                       dict(items=[good], tolerance_abs=5), dict(items=[good], image_url=IMAGE_URL),
                       dict(items=[good], azure_model="prebuilt-invoice"), dict()):
            with self.subTest(kwargs=sorted(kwargs)), self.assertRaises(ValueError):
                jobs.build("doubleread", **kwargs)

    def test_floor_with_source_travels_to_the_figure(self):
        floor = {"value": 10.0, "source": "illustrative test floor, not a regulatory figure", "confirmed_by": "test"}
        job = jobs.build("doubleread", items=apna_items()[:1], floors={"crar_pct": floor})
        self.assertEqual(job.params["items"][0]["floor"]["source"], floor["source"])
        engines = {"tesseract": lambda image, crop: dict(tesseract("3.54"), status="ok")}
        figure = dr.run_items(job.params, fake_fetch_for({IMAGE_URL: b"png"}), engines=engines)["figures"][0]
        self.assertIn("flag:below_regulatory_floor", figure["reasons"])
        self.assertEqual(figure["floor"]["basis"], "caller_supplied")

    def test_cli_show(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["show", "doubleread", "--param", "items=" + json.dumps(apna_items()[:1])])
        self.assertEqual(code, 0)
        self.assertIn(jobs.build("doubleread", items=apna_items()[:1]).code_sha256, out.getvalue())


if __name__ == "__main__":
    unittest.main()
