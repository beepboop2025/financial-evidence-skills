"""Offline tests for the optional credit-backed integrations. No keys, no network."""

import copy
import hashlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from unittest import mock
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from financial_evidence import integrations  # noqa: E402
from financial_evidence.e2b import jobs, runner  # noqa: E402
from financial_evidence.integrations import __main__ as cli  # noqa: E402
from financial_evidence.integrations import archive, databricks_export, search_index, telemetry  # noqa: E402
from financial_evidence.integrations.common import (  # noqa: E402
    Disabled, IntegrationError, NotConfigured, canonical_json, load_envelope, read_env)

AWS_KEY_ID = "AKIAIOSFODNN7EXAMPLE"  # AWS documentation example credentials, not a real key
AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
AWS_DATE = datetime(2013, 5, 24, tzinfo=timezone.utc)
SOURCE = "https://api.liquilens.in/api/experimental/v1/banking/institutions"


def envelope(**overrides):
    job = jobs.build("bank_review", slugs=["cosmos-ucb", "au-sfb"])
    rows = [
        {"slug": "cosmos-ucb", "url": f"{SOURCE}/cosmos-ucb", "name": "Example Co-operative Bank",
         "sector": "ucb", "period_end": "2026-03-31",
         "metrics": {"gnpa_pct": 4.1, "nnpa_pct": None, "crar_pct": 13.2, "casa_pct": None},
         "bases": {"gnpa_pct": "gross", "nnpa_pct": None, "crar_pct": "basel3"},
         "deposit_insurance": "insured", "status": "ok",
         "receipt": {"url": f"{SOURCE}/cosmos-ucb", "sha256": "b" * 64, "bytes": 10,
                     "retrieved_utc": "2026-12-12T10:15:02+00:00"}},
        {"slug": "au-sfb", "url": f"{SOURCE}/au-sfb", "status": "unavailable", "error": "HTTPError"},
    ]
    value = runner._envelope(job, {"rows": rows}, "e2b-sandbox", "2026-12-12T10:15:00.123456+00:00", "sbx-test")
    value["finished_utc"] = "2026-12-12T10:15:04.623456+00:00"
    value.update(overrides)
    return value


class FakeArchive:
    def __init__(self):
        self.objects = {}
        self.puts = []

    def exists(self, key):
        return key in self.objects

    def put(self, key, body, content_type, metadata):
        self.objects[key] = body
        self.puts.append((key, content_type, dict(metadata)))


class FakeResponse:
    def __init__(self, status=200, body=b""):
        self.status = status
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def no_network(*args, **kwargs):
    raise AssertionError("tests must not touch the network")


class CommonTests(unittest.TestCase):
    def test_read_env_is_off_when_nothing_is_set_and_errors_when_partly_set(self):
        self.assertIsNone(read_env("x", ("A", "B"), environ={}))
        with self.assertRaises(NotConfigured) as caught:
            read_env("x", ("A", "B"), environ={"A": "1"})
        self.assertEqual(caught.exception.missing, ("B",))
        self.assertEqual(read_env("x", ("A",), ("C",), environ={"A": " 1 ", "C": "2"}), {"A": "1", "C": "2"})

    def test_load_envelope_refuses_other_files(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "run.json"
            path.write_text(json.dumps(envelope()), encoding="utf-8")
            self.assertEqual(load_envelope(path)["job"], "bank_review")
            for bad in ({"schema": "other"}, dict(envelope(), code_sha256="nope"), [1]):
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(IntegrationError):
                    load_envelope(path)
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(IntegrationError):
                load_envelope(path)

    def test_package_imports_no_optional_sdk(self):
        for name in ("boto3", "botocore", "posthog", "algoliasearch", "pyarrow"):
            self.assertNotIn(name, sys.modules)


class SigV4Tests(unittest.TestCase):
    """Known test vectors from the AWS S3 Signature Version 4 documentation."""

    def test_get_object_vector(self):
        signed = archive.sign_v4("GET", "https://examplebucket.s3.amazonaws.com/test.txt", {"Range": "bytes=0-9"},
                                 archive.EMPTY_SHA256, key_id=AWS_KEY_ID, secret=AWS_SECRET, region="us-east-1",
                                 when=AWS_DATE)
        self.assertEqual(hashlib.sha256(signed.canonical_request.encode()).hexdigest(),
                         "7344ae5b7ee6c3e7e6b0fe0640412a37625d1fbfff95c48bbb2dc43964946972")
        self.assertEqual(signed.signature, "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")
        self.assertEqual(signed.headers["authorization"],
                         "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
                         "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
                         "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")

    def test_put_object_vector_encodes_the_path_once(self):
        payload = hashlib.sha256(b"Welcome to Amazon S3.").hexdigest()
        signed = archive.sign_v4("PUT", "https://examplebucket.s3.amazonaws.com/test$file.text",
                                 {"Date": "Fri, 24 May 2013 00:00:00 GMT", "x-amz-storage-class": "REDUCED_REDUNDANCY"},
                                 payload, key_id=AWS_KEY_ID, secret=AWS_SECRET, region="us-east-1", when=AWS_DATE)
        self.assertIn("\n/test%24file.text\n", signed.canonical_request)
        self.assertEqual(signed.string_to_sign.splitlines()[-1],
                         "9e0e90d9c76de8fa5b200d8c849cd5b8dc7a3be3951ddb7f6a76b4158342019d")
        self.assertEqual(signed.signature, "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd")

    def test_signed_headers_never_carry_the_secret(self):
        signed = archive.sign_v4("HEAD", "https://s3.us-west-004.backblazeb2.com/b/k", {}, archive.EMPTY_SHA256,
                                 key_id="id", secret=AWS_SECRET, region="us-west-004")
        self.assertNotIn(AWS_SECRET, json.dumps(signed.headers))
        self.assertRegex(signed.headers["authorization"],
                         r"^AWS4-HMAC-SHA256 Credential=id/\d{8}/us-west-004/s3/aws4_request, "
                         r"SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=[0-9a-f]{64}$")


class ArchiveConfigTests(unittest.TestCase):
    ENV = {"ARCHIVE_S3_ENDPOINT": "https://s3.us-west-004.backblazeb2.com", "ARCHIVE_S3_BUCKET": "liquilens-runs",
           "ARCHIVE_S3_KEY_ID": "key-id", "ARCHIVE_S3_SECRET": "s3cr3t-value"}

    def test_off_partial_and_regions(self):
        self.assertIsNone(archive.config_from_env({}))
        self.assertFalse(archive.enabled({}))
        with self.assertRaises(NotConfigured):
            archive.config_from_env({"ARCHIVE_S3_BUCKET": "b"})
        config = archive.config_from_env(self.ENV)
        self.assertEqual(config.region, "us-west-004")
        self.assertNotIn("s3cr3t-value", repr(config))
        r2 = archive.config_from_env(dict(self.ENV, ARCHIVE_S3_ENDPOINT="https://abc123.r2.cloudflarestorage.com"))
        self.assertEqual(r2.region, "auto")
        explicit = archive.config_from_env(dict(self.ENV, ARCHIVE_S3_REGION="eu-central-003"))
        self.assertEqual(explicit.region, "eu-central-003")

    def test_bad_settings_give_clear_errors(self):
        for name, value in (("ARCHIVE_S3_ENDPOINT", "http://insecure.example"),
                            ("ARCHIVE_S3_ENDPOINT", "https://host.example/path"),
                            ("ARCHIVE_S3_BUCKET", "Bad_Bucket"),
                            ("ARCHIVE_S3_REGION", "us east")):
            with self.assertRaises(IntegrationError, msg=name):
                archive.config_from_env(dict(self.ENV, **{name: value}))

    def test_client_from_env_when_off(self):
        with self.assertRaises(Disabled):
            archive.client_from_env({})

    def test_stdlib_client_when_boto3_is_absent(self):
        with mock.patch.dict(sys.modules, {"boto3": None}):
            self.assertIsInstance(archive.make_client(archive.config_from_env(self.ENV)), archive.SigV4Client)


class ArchiveTests(unittest.TestCase):
    def test_envelope_is_content_addressed_and_uploaded_once(self):
        store = FakeArchive()
        first = archive.archive_envelope(envelope(), client=store)
        digest = hashlib.sha256(canonical_json(envelope())).hexdigest()
        self.assertEqual(first.key, f"envelopes/{digest}.json")
        self.assertTrue(first.uploaded)
        # A pretty-printed copy of the same envelope is the same object.
        again = archive.archive_envelope(json.loads(json.dumps(envelope(), indent=2)), client=store)
        self.assertFalse(again.uploaded)
        self.assertEqual(again.status, "already present, skipped")
        self.assertEqual(len(store.puts), 1)
        key, content_type, metadata = store.puts[0]
        self.assertEqual(content_type, "application/json")
        self.assertEqual(set(metadata), {"schema", "job", "code-sha256"})
        self.assertNotIn("cosmos-ucb", json.dumps(metadata))

    def test_documents_keep_exact_bytes(self):
        store = FakeArchive()
        result = archive.archive_document(b"%PDF-1.7 filing", client=store)
        self.assertEqual(result.key, "documents/" + hashlib.sha256(b"%PDF-1.7 filing").hexdigest())
        self.assertEqual(store.objects[result.key], b"%PDF-1.7 filing")
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "filing.pdf"
            path.write_bytes(b"%PDF-1.7 filing")
            self.assertFalse(archive.archive_document(path, client=store).uploaded)
            other = pathlib.Path(folder) / "note.pdf"
            other.write_bytes(b"%PDF-1.7 other")
            archive.archive_document(other, client=store)
        self.assertEqual(store.puts[-1][1], "application/pdf")
        with self.assertRaises(IntegrationError):
            archive.archive_document("/no/such/file.pdf", client=store)

    def test_sigv4_client_heads_then_puts_path_style(self):
        config = archive.config_from_env(ArchiveConfigTests.ENV)
        sent = []

        def opener(request, timeout=None):
            sent.append(request)
            if request.get_method() == "HEAD":
                raise HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b""))
            return FakeResponse(200)

        client = archive.SigV4Client(config, opener=opener, clock=lambda: AWS_DATE)
        result = archive.archive_document(b"body bytes", client=client)
        self.assertTrue(result.uploaded)
        head, put = sent
        self.assertEqual(head.full_url, f"https://s3.us-west-004.backblazeb2.com/liquilens-runs/{result.key}")
        self.assertEqual(put.get_method(), "PUT")
        self.assertEqual(put.data, b"body bytes")
        headers = {name.lower(): value for name, value in put.header_items()}
        self.assertEqual(headers["x-amz-content-sha256"], hashlib.sha256(b"body bytes").hexdigest())
        self.assertEqual(headers["x-amz-meta-sha256"], result.sha256)
        self.assertIn("Credential=key-id/20130524/us-west-004/s3/aws4_request", headers["authorization"])
        self.assertNotIn("s3cr3t-value", json.dumps(headers))

    def test_sigv4_client_skips_existing_and_explains_refusals(self):
        config = archive.config_from_env(ArchiveConfigTests.ENV)
        calls = []

        def present(request, timeout=None):
            calls.append(request.get_method())
            return FakeResponse(200)

        self.assertFalse(archive.archive_document(b"x", client=archive.SigV4Client(config, opener=present)).uploaded)
        self.assertEqual(calls, ["HEAD"])

        def refused(request, timeout=None):
            raise HTTPError(request.full_url, 403, "Forbidden", {},
                            io.BytesIO(b"<Error><Code>AccessDenied</Code></Error>"))

        with self.assertRaises(IntegrationError) as caught:
            archive.archive_document(b"x", client=archive.SigV4Client(config, opener=refused))
        self.assertIn("HTTP 403 AccessDenied", str(caught.exception))
        self.assertIn("ARCHIVE_S3_SECRET", str(caught.exception))
        self.assertNotIn("s3cr3t-value", str(caught.exception))

        def down(request, timeout=None):
            raise URLError("no route")

        with self.assertRaises(IntegrationError):
            archive.archive_document(b"x", client=archive.SigV4Client(config, opener=down))

    def test_boto3_client_through_a_fake_s3(self):
        class Missing(Exception):
            response = {"Error": {"Code": "404"}}

        class FakeS3:
            def __init__(self):
                self.put = None

            def head_object(self, Bucket, Key):
                raise Missing()

            def put_object(self, **kwargs):
                self.put = kwargs

        s3 = FakeS3()
        result = archive.archive_envelope(envelope(), client=archive.Boto3Client(s3, "liquilens-runs"))
        self.assertTrue(result.uploaded)
        self.assertEqual(s3.put["Bucket"], "liquilens-runs")
        self.assertEqual(s3.put["Key"], result.key)
        self.assertEqual(s3.put["Metadata"]["job"], "bank_review")


class TelemetryTests(unittest.TestCase):
    ENV = {"POSTHOG_API_KEY": "phc_testprojectkey"}

    def test_allow_list_drops_everything_else(self):
        kept, dropped = telemetry.clean_properties({
            "job": "bank_review", "executed_in": "e2b-sandbox", "duration_ms": 1200, "status": "ok", "count": 2,
            "params": {"slugs": ["cosmos-ucb"]}, "slug": "cosmos-ucb", "url": f"{SOURCE}/cosmos-ucb",
            "result": {"rows": []}, "$ip": "10.0.0.1", "email": "someone@example.com",
        })
        self.assertEqual(kept, {"job": "bank_review", "executed_in": "e2b-sandbox", "duration_ms": 1200,
                                "status": "ok", "count": 2})
        self.assertEqual(dropped, sorted(["params", "slug", "url", "result", "$ip", "email"]))

    def test_allowed_names_with_unsafe_values_are_dropped(self):
        kept, dropped = telemetry.clean_properties({
            "job": "cosmos-ucb", "status": f"{SOURCE}/x", "count": -1, "duration_ms": True, "executed_in": "laptop"})
        self.assertEqual(kept, {})
        self.assertEqual(dropped, ["count", "duration_ms", "executed_in", "job", "status"])

    def test_capture_sends_only_clean_fields(self):
        sent = []
        result = telemetry.capture("sandbox_run", {"job": "bank_review", "count": 2, "slug": "cosmos-ucb",
                                                   "url": f"{SOURCE}/cosmos-ucb"},
                                   environ=self.ENV, transport=lambda url, body, headers: sent.append((url, body)) or 200)
        self.assertTrue(result.sent)
        self.assertEqual(result.dropped, ["slug", "url"])
        url, body = sent[0]
        self.assertEqual(url, "https://us.i.posthog.com/i/v0/e/")
        payload = json.loads(body)
        self.assertEqual(set(payload), {"api_key", "event", "distinct_id", "properties", "timestamp"})
        self.assertEqual(payload["properties"], {"job": "bank_review", "count": 2,
                                                 "$process_person_profile": False, "$geoip_disable": True})
        self.assertEqual(payload["distinct_id"], telemetry.anonymous_id())
        self.assertNotIn("cosmos-ucb", body.decode())
        self.assertNotIn("liquilens.in", body.decode())

    def test_unknown_events_and_off_states_send_nothing(self):
        transport = mock.Mock(return_value=200)
        self.assertFalse(telemetry.capture("page_view", {"job": "bank_review"}, environ=self.ENV,
                                           transport=transport).sent)
        self.assertEqual(telemetry.capture("demo_view", environ={}, transport=transport).reason, "off")
        self.assertEqual(telemetry.capture("demo_view", environ=dict(self.ENV, DO_NOT_TRACK="1"),
                                           transport=transport).reason, "off")
        transport.assert_not_called()

    def test_settings_and_failures(self):
        self.assertEqual(telemetry.config_from_env(dict(self.ENV, POSTHOG_HOST="https://eu.i.posthog.com")).capture_url,
                         "https://eu.i.posthog.com/i/v0/e/")
        self.assertNotIn("phc_testprojectkey", repr(telemetry.config_from_env(self.ENV)))
        with self.assertRaises(IntegrationError):
            telemetry.config_from_env(dict(self.ENV, POSTHOG_HOST="http://eu.i.posthog.com"))
        with self.assertRaises(IntegrationError):
            telemetry.config_from_env({"POSTHOG_API_KEY": "phx_personal"})
        with self.assertRaises(IntegrationError):
            telemetry.build_payload("demo_view", {}, api_key="phc_x", distinct_id="someone@example.com")

        def broken(url, body, headers):
            raise OSError("down")

        result = telemetry.capture("packet_built", {"count": 1}, environ=self.ENV, transport=broken)
        self.assertFalse(result.sent)
        self.assertEqual(result.reason, "not sent: OSError")

    def test_event_from_envelope(self):
        event, properties = telemetry.event_from_envelope(envelope())
        self.assertEqual(event, "sandbox_run")
        self.assertEqual(properties, {"job": "bank_review", "executed_in": "e2b-sandbox", "duration_ms": 4500,
                                      "status": "partial", "count": 2})


class SearchIndexTests(unittest.TestCase):
    ENV = {"ALGOLIA_APP_ID": "TESTAPP123", "ALGOLIA_ADMIN_KEY": "admin-key-value", "ALGOLIA_INDEX": "disclosures"}

    def test_records_hold_metadata_and_gaps(self):
        records = search_index.records_from_envelope(envelope())
        metric = [r for r in records if r["record_type"] == "disclosure_metric"]
        coverage = {r["issuer_slug"]: r for r in records if r["record_type"] == "coverage"}
        self.assertEqual(len(metric), 4)
        self.assertEqual(set(coverage), {"cosmos-ucb", "au-sfb"})
        gnpa = next(r for r in metric if r["metric"] == "gnpa_pct")
        self.assertEqual(gnpa["issuer_name"], "Example Co-operative Bank")
        self.assertEqual(gnpa["reporting_period"], "2026-03-31")
        self.assertEqual(gnpa["source_url"], f"{SOURCE}/cosmos-ucb")
        self.assertIsNone(gnpa["publication_date"])
        self.assertEqual(gnpa["publication_date_status"], "needs_source")
        self.assertNotIn("value", gnpa)
        nnpa = next(r for r in metric if r["metric"] == "nnpa_pct")
        self.assertEqual(nnpa["metric_status"], "not_observed")
        self.assertIn("metric_not_observed", nnpa["gaps"])
        self.assertEqual(coverage["au-sfb"]["coverage_status"], "unavailable")
        self.assertEqual(coverage["au-sfb"]["gaps"], ["record_unavailable"])
        self.assertEqual(coverage["cosmos-ucb"]["metrics_missing"], ["nnpa_pct", "casa_pct"])

    def test_object_ids_are_stable(self):
        first = {r["objectID"] for r in search_index.records_from_envelope(envelope())}
        rerun = envelope(started_utc="2026-12-13T09:00:00+00:00", finished_utc="2026-12-13T09:00:05+00:00",
                         code_sha256="c" * 64, sandbox_id="sbx-other")
        rerun["result"]["rows"].reverse()
        rerun["result"]["rows"][1] = dict(reversed(list(rerun["result"]["rows"][1].items())))
        self.assertEqual({r["objectID"] for r in search_index.records_from_envelope(rerun)}, first)
        self.assertEqual(search_index.object_id("metric", "bank_review", "cosmos-ucb", "2026-03-31", "gnpa_pct"),
                         "a154b2a1644da056c179a5234cfea407a7f7242a")
        later = copy.deepcopy(envelope())
        later["result"]["rows"][0]["period_end"] = "2026-06-30"
        changed = {r["objectID"] for r in search_index.records_from_envelope(later) if r["record_type"] != "coverage"}
        self.assertFalse(changed & first)

    def test_raw_text_is_never_indexed(self):
        value = envelope()
        value["result"]["rows"][0].update({"text": "FULL DOCUMENT TEXT " * 5000, "document_text": "secret body",
                                           "name": "N" * 5000})
        records = search_index.records_from_envelope(value)
        blob = json.dumps(records)
        self.assertNotIn("FULL DOCUMENT TEXT", blob)
        self.assertNotIn("secret body", blob)
        self.assertTrue(all(len(r["issuer_name"]) <= search_index.MAX_TEXT for r in records if r["issuer_name"]))
        self.assertEqual(search_index.records_from_envelope(envelope(job="demo")), [])

    def test_index_records_batches_with_fallback_hosts(self):
        config = search_index.config_from_env(self.ENV)
        self.assertNotIn("admin-key-value", repr(config))
        calls = []

        def transport(url, body, headers):
            calls.append((url, json.loads(body), dict(headers)))
            if url.startswith("https://TESTAPP123.algolia.net"):
                raise URLError("down")
            return 200, json.dumps({"taskID": len(calls)}).encode()

        records = [{"objectID": f"id-{n}", "record_type": "coverage"} for n in range(2500)]
        result = search_index.index_records(records, config=config, transport=transport)
        self.assertEqual(result.count, 2500)
        self.assertEqual(len(result.task_ids), 3)
        self.assertEqual(calls[1][0], "https://TESTAPP123-1.algolianet.com/1/indexes/disclosures/batch")
        self.assertEqual(calls[1][2]["X-Algolia-Application-Id"], "TESTAPP123")
        self.assertEqual({r["action"] for r in calls[1][1]["requests"]}, {"updateObject"})
        self.assertEqual(len(calls[1][1]["requests"]), 1000)

    def test_index_errors_are_clear(self):
        with self.assertRaises(Disabled):
            search_index.index_records([], environ={})
        with self.assertRaises(NotConfigured):
            search_index.config_from_env({"ALGOLIA_APP_ID": "TESTAPP123"})
        with self.assertRaises(IntegrationError):
            search_index.config_from_env(dict(self.ENV, ALGOLIA_APP_ID="evil.example/"))
        with self.assertRaises(IntegrationError) as caught:
            search_index.index_envelope(envelope(), environ=self.ENV, transport=lambda u, b, h: (403, b"{}"))
        self.assertIn("ALGOLIA_ADMIN_KEY", str(caught.exception))
        self.assertNotIn("admin-key-value", str(caught.exception))


class DatabricksExportTests(unittest.TestCase):
    def test_folder_layout(self):
        value = envelope()
        self.assertEqual(databricks_export.relative_path(value).as_posix(),
                         f"bank_review/date=2026-12-12/{value['code_sha256']}-20261212T101500123456Z.jsonl")
        india = envelope(started_utc="2026-12-12T02:00:00+05:30")
        self.assertEqual(databricks_export.relative_path(india).parts[1], "date=2026-12-11")
        self.assertTrue(databricks_export.relative_path(india).name.endswith("-20261211T203000000000Z.jsonl"))
        with self.assertRaises(IntegrationError):
            databricks_export.relative_path(envelope(started_utc="2026-12-12T10:15:00"))

    def test_writes_jsonl_once_and_refuses_conflicts(self):
        with tempfile.TemporaryDirectory() as folder:
            first = databricks_export.export_envelope(envelope(), folder, parquet_writer=False)
            self.assertTrue(first.written)
            lines = [json.loads(line) for line in first.path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([line["record_type"] for line in lines], ["run", "row", "row"])
            self.assertNotIn("result", lines[0]["run"])
            self.assertEqual(lines[0]["run"]["row_count"], 2)
            self.assertEqual(lines[1]["row"]["slug"], "cosmos-ucb")
            self.assertTrue(all(line["code_sha256"] == envelope()["code_sha256"] for line in lines))
            self.assertFalse(databricks_export.export_envelope(envelope(), folder, parquet_writer=False).written)
            with self.assertRaises(IntegrationError):
                databricks_export.export_envelope(envelope(limitations="changed"), folder, parquet_writer=False)
            leftovers = [p.name for p in pathlib.Path(folder).rglob("*") if p.name.startswith(".")]
            self.assertEqual(leftovers, [])

    def test_result_without_rows_and_env_switch(self):
        value = envelope(job="demo", result={"answer": 42})
        with tempfile.TemporaryDirectory() as folder:
            result = databricks_export.export_envelope(value, environ={"DATABRICKS_EXPORT_DIR": folder},
                                                       parquet_writer=False)
            lines = [json.loads(line) for line in result.path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([line["record_type"] for line in lines], ["run", "result"])
            self.assertEqual(lines[1]["result"], {"answer": 42})
            self.assertTrue(str(result.path).startswith(folder))
        with self.assertRaises(Disabled):
            databricks_export.export_envelope(value, environ={})

    def test_parquet_copy_is_flat_and_optional(self):
        seen = {}

        def writer(rows, path):
            seen["rows"] = rows
            pathlib.Path(path).write_bytes(b"PAR1")

        with tempfile.TemporaryDirectory() as folder:
            result = databricks_export.export_envelope(envelope(), folder, parquet_writer=writer)
            self.assertEqual(result.parquet_path, result.path.with_suffix(".parquet"))
            self.assertTrue(result.parquet_path.exists())
            self.assertTrue(all(set(row) == set(databricks_export.FLAT_COLUMNS) for row in seen["rows"]))
            self.assertEqual(json.loads(seen["rows"][1]["payload_json"])["slug"], "cosmos-ucb")

        def failing(rows, path):
            raise ValueError("bad type")

        with tempfile.TemporaryDirectory() as folder:
            result = databricks_export.export_envelope(envelope(), folder, parquet_writer=failing)
            self.assertTrue(result.path.exists())
            self.assertIsNone(result.parquet_path)
            self.assertEqual(result.note, "parquet skipped (ValueError)")
            self.assertEqual([p.name for p in pathlib.Path(folder).rglob(".*")], [])


class CliTests(unittest.TestCase):
    def run_cli(self, argv, environ):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("urllib.request.urlopen", no_network):
            code = cli.main(argv, environ=environ)
        return code, out.getvalue(), err.getvalue()

    def write_envelope(self, folder, value=None):
        path = pathlib.Path(folder) / "run.json"
        path.write_text(json.dumps(value or envelope(), indent=2), encoding="utf-8")
        return str(path)

    def test_status_never_prints_values(self):
        code, out, _ = self.run_cli(["status"], {})
        self.assertEqual(code, 0)
        self.assertIn("archive: off (set ARCHIVE_S3_ENDPOINT", out)
        env = dict(ArchiveConfigTests.ENV, POSTHOG_API_KEY="phc_hidden", DO_NOT_TRACK="1", **SearchIndexTests.ENV)
        code, out, _ = self.run_cli(["status"], env)
        self.assertIn("archive: on", out)
        self.assertIn("search_index: on", out)
        self.assertIn("telemetry: off (DO_NOT_TRACK is set)", out)
        for secret in ("s3cr3t-value", "phc_hidden", "admin-key-value", "key-id"):
            self.assertNotIn(secret, out)
        code, out, _ = self.run_cli(["status"], {"ARCHIVE_S3_BUCKET": "b"})
        self.assertIn("archive: misconfigured: archive is partly configured", out)

    def test_dry_run_needs_no_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_envelope(folder)
            doc = pathlib.Path(folder) / "filing.pdf"
            doc.write_bytes(b"pdf")
            code, out, _ = self.run_cli(["publish", path, "--all", "--dry-run", "--document", str(doc)], {})
        self.assertEqual(code, 0)
        self.assertIn("archive (dry run): would store envelopes/", out)
        self.assertIn("not referenced by this run", out)
        self.assertIn("index (dry run): would send 6 records (4 metric, 2 coverage)", out)
        self.assertIn("telemetry (dry run): would send sandbox_run", out)
        self.assertIn("export (dry run): would write <root>/bank_review/date=2026-12-12/", out)

    def test_publish_skips_what_is_off_and_runs_what_is_on(self):
        store = FakeArchive()
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_envelope(folder)
            code, out, _ = self.run_cli(["publish", path, "--all"], {})
            self.assertEqual(code, 0)
            for name in ("archive", "index", "telemetry", "export"):
                self.assertIn(f"{name}: skipped, off", out)
            with mock.patch.object(archive, "make_client", return_value=store):
                code, out, _ = self.run_cli(["publish", path, "--archive", "--export", folder],
                                            ArchiveConfigTests.ENV)
            self.assertEqual(code, 0)
            self.assertIn("archive: uploaded envelopes/", out)
            self.assertIn("export: wrote ", out)
            self.assertEqual(len(list(pathlib.Path(folder).rglob("*.jsonl"))), 1)
            with mock.patch.object(archive, "make_client", return_value=store):
                code, out, _ = self.run_cli(["publish", path, "--archive"], ArchiveConfigTests.ENV)
            self.assertIn("archive: already present, skipped", out)
            self.assertEqual(len(store.puts), 1)

    def test_errors_exit_two(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_envelope(folder)
            self.assertEqual(self.run_cli(["publish", path], {})[0], 2)
            code, out, _ = self.run_cli(["publish", path, "--archive"], {"ARCHIVE_S3_BUCKET": "b"})
            self.assertEqual(code, 2)
            self.assertIn("archive: failed: archive is partly configured", out)
            bad = pathlib.Path(folder) / "bad.json"
            bad.write_text("{}", encoding="utf-8")
            code, _, err = self.run_cli(["publish", str(bad), "--all"], {})
            self.assertEqual(code, 2)
            self.assertIn("not a run envelope", err)
            self.assertEqual(self.run_cli(["publish", path, "--document", "/no/such.pdf"], {})[0], 2)

    def test_package_status_helper(self):
        self.assertEqual(set(integrations.status({})),
                         {"archive", "search_index", "telemetry", "databricks_export"})


if __name__ == "__main__":
    unittest.main()
