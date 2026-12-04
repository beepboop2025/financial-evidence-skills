"""Failure-path proofs for research packets, history, sampling and consent."""

import csv
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from financial_evidence import institutional as store
from financial_evidence import reliability


class ExpectedReleaseTests(unittest.TestCase):
    def test_deployment_pin_requires_matching_full_source(self):
        source = "a" * 40
        release = "workspace-1.1.0+" + source[:12]
        config = {"FINANCIAL_EVIDENCE_EXPECTED_RELEASE": release,
                  "FINANCIAL_EVIDENCE_EXPECTED_SOURCE": source}
        self.assertEqual(reliability.expected_identity(config), (release, source))
        for bad in ({**config, "FINANCIAL_EVIDENCE_EXPECTED_SOURCE": "b" * 40},
                    {"FINANCIAL_EVIDENCE_EXPECTED_RELEASE": release},
                    {**config, "FINANCIAL_EVIDENCE_EXPECTED_SOURCE": source[:12]}):
            with self.subTest(config=bad), self.assertRaises(ValueError):
                reliability.expected_identity(bad)
from financial_evidence.funding_archive import FIELDS, METRICS

AT = "2026-09-29T12:00:00+00:00"
PID = "20260929T115900.000000Z-" + "a" * 32


def fixture(identifier=PID):
    rows = []
    for metric in METRICS:
        rows.append(
            dict(
                zip(
                    FIELDS,
                    [
                        metric,
                        0.0,
                        "%" if metric in METRICS[:4] else "$B",
                        "2026-09-25",
                        "Synthetic test publisher",
                        "daily",
                        "fresh",
                        "available",
                        "2026-09-29T11:59:30+00:00",
                        "checks_passed",
                        "2026-09-25",
                        "common_sofr_iorb_horizon",
                        False,
                        None,
                        None,
                    ],
                )
            )
        )
    review = {
        "schema": "liquidity-lab.funding-review.v1",
        "capture_id": identifier,
        "captured_at": "2026-09-29T11:59:30+00:00",
        "ready": True,
        "available": True,
        "stale": False,
        "review_asof": "2026-09-25",
        "review_scope": "common_sofr_iorb_horizon",
        "latest_per_instrument": False,
        "age_seconds": 30,
        "issues": [],
        "data_readiness": "checks_passed",
        "observed_release": {"source_commit": reliability.SOURCE},
        "runtime_release": {"source_commit": reliability.SOURCE},
        "release_identity": "matched",
        "runtime_release_identity": "matched",
        "manifest_sha256": "b" * 64,
        "results": rows,
    }
    return review, csv_bytes(rows)


def csv_bytes(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS)
    writer.writeheader()
    for original in rows:
        row = dict(
            original,
            latest_per_instrument="false",
            canonical_latest_asof=original["canonical_latest_asof"] or "",
            newer_observation_available="unknown"
            if original["newer_observation_available"] is None
            else str(original["newer_observation_available"]).lower(),
        )
        writer.writerow(row)
    return output.getvalue().encode()


def fetcher(review=None, csv_raw=None, fail=None):
    default, default_csv = fixture()
    review = default if review is None else review
    documents = {
        "/healthz": {"status": "ok", "release_id": reliability.RELEASE},
        "/api/v1/release": {
            "release_id": reliability.RELEASE,
            "source_commit": reliability.SOURCE,
        },
        "/api/v1/funding-review": review,
        "/packet-latest": {
            "ready": True,
            "packet": {"source_commit": reliability.SOURCE},
        },
    }

    def get(path):
        raw = (
            csv_raw or default_csv
            if path.endswith(".csv")
            else reliability.encoded(documents[path])
        )
        return {
            "http_status": 502 if path == fail else 200,
            "error": "http_error" if path == fail else None,
            "body_sha256": store.digest(raw),
            "elapsed_seconds": 0.05,
        }, raw

    return get


class ReliabilityTests(unittest.TestCase):
    def probe(self, **kwargs):
        with patch.object(reliability, "now", return_value=AT):
            return reliability.sample(
                perspective="github_external", trigger="schedule", run_id="1", **kwargs
            )[0]

    def test_real_readiness_requires_current_identity_and_age(self):
        self.assertTrue(self.probe(fetcher=fetcher())["ready"])
        for key, value in (
            ("age_seconds", 1201),
            ("age_seconds", -1),
            ("runtime_release_identity", "mismatch"),
            ("ready", False),
        ):
            review, _ = fixture()
            review[key] = value
            self.assertFalse(self.probe(fetcher=fetcher(review=review))["ready"])

    def test_upstream_failure_is_retained(self):
        value = self.probe(fetcher=fetcher(fail="/healthz"))
        self.assertFalse(value["available"])
        self.assertEqual(value["requests"]["health"]["http_status"], 502)

    def test_external_observer_checks_packet_delivery_too(self):
        self.assertTrue(
            self.probe(fetcher=fetcher(), include_packet_service=True)["ready"]
        )
        value = self.probe(
            fetcher=fetcher(fail="/packet-latest"), include_packet_service=True
        )
        self.assertFalse(value["available"])
        self.assertFalse(value["ready"])

    def test_missing_slots_and_manual_probes_are_not_uptime(self):
        one = self.probe(fetcher=fetcher())
        manual = dict(
            one,
            run_id="2",
            trigger="manual",
            observed_at="2026-09-29T12:15:00+00:00",
            finished_at="2026-09-29T12:15:01+00:00",
        )
        report = reliability.summarize(
            [one, manual], evaluated_at="2026-09-29T12:45:00+00:00"
        )["perspectives"]["github_external"]
        self.assertEqual(
            (
                report["expected_slots"],
                report["observed_slots"],
                report["missing_slots"],
            ),
            (3, 1, 2),
        )
        self.assertEqual(report["manual_samples"], 1)
        self.assertFalse(report["thirty_days_elapsed"])

    def test_failure_in_same_slot_is_not_overwritten_by_success(self):
        one = self.probe(fetcher=fetcher())
        two = dict(one, run_id="2", available=False, ready=False)
        report = reliability.summarize(
            [one, two], evaluated_at="2026-09-29T12:15:00+00:00"
        )["perspectives"]["github_external"]
        self.assertEqual(report["sampled_availability_pct"], 0)

    def test_future_and_conflicting_samples_are_rejected(self):
        one = self.probe(fetcher=fetcher())
        with self.assertRaises(ValueError):
            reliability.summarize([one], evaluated_at="2026-09-29T11:00:00+00:00")
        with self.assertRaises(ValueError):
            reliability.summarize([one, dict(one, ready=False)], evaluated_at=AT)

    def test_fault_domains_stay_separate(self):
        one = self.probe(fetcher=fetcher())
        two = dict(one, run_id="2", perspective="hetzner_same_host")
        report = reliability.summarize([one, two], evaluated_at=AT)["perspectives"]
        self.assertTrue(report["github_external"]["independent_host"])
        self.assertFalse(report["hetzner_same_host"]["independent_host"])

    def test_release_histories_retain_failures_without_merging_baselines(self):
        current = self.probe(fetcher=fetcher())
        old = dict(current, expected_source="c" * 40,
                   expected_release="workspace-1.0.0+" + "c" * 12,
                   ready=False, available=False)
        end = "2026-09-29T12:15:00+00:00"
        with self.assertRaises(ValueError):
            reliability.summarize([current, old], evaluated_at=end)
        report = reliability.summarize_releases([current, old], evaluated_at=end)
        self.assertEqual(report["perspectives"]["github_external"]["sampled_readiness_pct"], 100)
        prior = report["prior_releases"][0]
        self.assertEqual(prior["expected_source"], old["expected_source"])
        self.assertEqual(prior["perspectives"]["github_external"]["sampled_readiness_pct"], 0)
        self.assertFalse(prior["perspectives"]["github_external"]["thirty_days_elapsed"])
        for invalid in (dict(old, expected_release="workspace-1.0.0+" + "d" * 12),
                        dict(old, expected_source=None), dict(old, schema="unknown")):
            with self.subTest(sample=invalid), self.assertRaises(ValueError):
                reliability.summarize_releases([current, invalid], evaluated_at=end)

    def test_prior_release_cannot_supply_a_new_release_baseline(self):
        old = self.probe(fetcher=fetcher())
        with (patch.object(reliability, "SOURCE", "c" * 40),
              patch.object(reliability, "RELEASE", "workspace-1.2.0+" + "c" * 12)):
            report = reliability.summarize_releases([old], evaluated_at=AT)
        self.assertEqual(report["perspectives"], {})
        self.assertEqual(len(report["prior_releases"]), 1)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "archive"
        self.events = Path(self.tmp.name) / "events"
        self.clock = patch.object(store, "now", return_value=AT)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.probe_clock = patch.object(reliability, "now", return_value=AT)
        self.probe_clock.start()
        self.addCleanup(self.probe_clock.stop)

    def archive(self, **kwargs):
        return store.archive_once(
            self.root,
            trigger="manual",
            fetcher=fetcher(**kwargs),
            builder=lambda review: (review, csv_bytes(review["results"]), []),
        )

    def test_an_empty_attempt_receipt_no_longer_breaks_capture_or_history(self):
        # fsn1: a full disk left zero-byte attempts/*.json; every later capture
        # then failed with JSONDecodeError and /history and /reliability 503'd.
        self.assertIsNone(self.archive()["error"])
        (self.root / "attempts" / ("0" * 32 + ".json")).write_bytes(b"")
        self.assertIsNone(self.archive()["error"])
        attempts, empty = store.read_attempts(self.root)
        self.assertEqual((len(attempts), empty), (2, 1))
        coverage = store.history(self.root)
        self.assertEqual(coverage["empty_attempt_receipts"], 1)
        self.assertEqual(coverage["packet_count"], 1)
        reliability.summarize_releases([a["probe"] for a in attempts], evaluated_at=AT)

    def test_a_corrupt_nonempty_attempt_receipt_still_fails_closed(self):
        self.archive()
        (self.root / "attempts" / ("1" * 32 + ".json")).write_bytes(b"{truncated")
        with self.assertRaises(ValueError):
            store.history(self.root)
        with self.assertRaises(ValueError):
            store.read_attempts(self.root)

    def test_warm_history_notices_receipt_changes_removals_and_empty_files(self):
        self.archive()
        receipt = next((self.root / "attempts").glob("*.json"))
        value = store.read_json(receipt)
        value["error"] = "one"
        receipt.write_bytes(store.encoded(value))
        first = store.history(self.root)
        self.assertEqual(first["latest_attempt"]["error"], "one")

        # Same size and mtime, different contents.
        previous = receipt.stat()
        value["error"] = "two"
        receipt.write_bytes(store.encoded(value))
        os.utime(receipt, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        self.assertEqual(store.history(self.root)["latest_attempt"]["error"], "two")

        receipt.write_bytes(b"not JSON")
        with self.assertRaises(ValueError):
            store.history(self.root)
        receipt.write_bytes(b"")
        self.assertEqual(store.history(self.root)["empty_attempt_receipts"], 1)
        receipt.unlink()
        restored = store.history(self.root)
        self.assertEqual(restored["empty_attempt_receipts"], 0)
        self.assertIsNone(restored["latest_attempt"])

    def test_history_discovers_new_receipts_and_breaks_clock_ties_by_filename(self):
        self.archive()
        attempts = self.root / "attempts"
        original = next(attempts.glob("*.json"))
        original.rename(attempts / ("f" * 32 + ".json"))
        oldest = store.history(self.root)["latest_attempt"]
        earlier_name = attempts / ("0" * 32 + ".json")
        store.write_new(earlier_name, dict(oldest, error="tied timestamp"))
        self.assertEqual(store.history(self.root)["latest_attempt"]["error"], "tied timestamp")
        earlier_name.unlink()
        self.assertEqual(store.history(self.root)["latest_attempt"], oldest)

    def test_history_checks_cutoff_and_manifest_replacements_on_warm_reads(self):
        self.archive()
        manifest = self.root / "packets" / PID / "manifest.json"
        value = store.read_json(manifest)
        first = store.history(self.root)
        first["packets"][0]["ready_at_capture"] = "caller mutation"
        self.assertEqual(store.history(self.root)["packets"][0]["ready_at_capture"],
                         value["ready_at_capture"])
        value["ready_at_capture"] = False
        store.replace(manifest, value)
        self.assertFalse(store.history(self.root)["packets"][0]["ready_at_capture"])

        # A manifest outside the cutoff needs its clock but cannot supply a packet.
        value.pop("source_manifest_sha256")
        store.replace(manifest, value)
        self.assertEqual(store.history(self.root, as_of="2000-01-01T00:00:00Z")["packets"], [])
        with self.assertRaises(KeyError):
            store.history(self.root)
        manifest.unlink()
        manifest.symlink_to(self.root / "latest.json")
        with self.assertRaisesRegex(ValueError, "invalid stored artifact"):
            store.history(self.root)

    def test_history_retries_if_a_file_is_replaced_between_stat_and_open(self):
        self.archive()
        path = self.root / "packets" / PID / "manifest.json"
        value = store.read_json(path)
        value["ready_at_capture"] = False
        store.replace(path, value)
        original_open = Path.open
        replaced = False

        def open_after_replacement(target, mode="r", *args, **kwargs):
            nonlocal replaced
            if target == path and mode == "rb" and not replaced:
                replaced = True
                store.replace(path, dict(value, ready_at_capture=True))
            return original_open(target, mode, *args, **kwargs)

        with patch.object(Path, "open", open_after_replacement):
            self.assertTrue(store.history(self.root)["packets"][0]["ready_at_capture"])
        self.assertTrue(replaced)

    def test_full_scans_keep_cache_hits_after_the_archive_exceeds_capacity(self):
        (self.root / "packets").mkdir(parents=True)
        attempts = self.root / "attempts"
        attempts.mkdir()
        for number in range(5):
            store.write_new(attempts / f"{number:032x}.json", {
                "recorded_at": AT, "packet_id": None, "error": str(number),
            })
        cache = store._HistoryCache(4)
        with (
            patch.object(store, "_HISTORY_CACHE", cache),
            patch.object(store.random, "randrange", return_value=0),
            patch.object(store, "_read_history_projection", wraps=store._read_history_projection) as read,
        ):
            first = store.history(self.root)
            self.assertEqual(read.call_count, 5)
            for _ in range(2):
                read.reset_mock()
                self.assertEqual(store.history(self.root), first)
                self.assertEqual(read.call_count, 2)
            self.assertEqual(len(cache.entries), 4)

    def test_large_and_nested_legacy_fields_are_returned_without_retention(self):
        self.archive()
        manifest = self.root / "packets" / PID / "manifest.json"
        data = store.read_json(manifest)
        data["ready_at_capture"] = {"rows": [1]}
        store.replace(manifest, data)
        receipt = next((self.root / "attempts").glob("*.json"))
        for error in ("界" * 6000, {"errors": ["legacy"]}):
            with self.subTest(error_type=type(error).__name__):
                data = store.read_json(receipt)
                data["error"] = error
                store.replace(receipt, data)
                cache = store._HistoryCache(4)
                with patch.object(store, "_HISTORY_CACHE", cache):
                    before = store.history(self.root, as_of="2000-01-01T00:00:00Z")
                    self.assertIsNone(before["latest_attempt"])
                    result = store.history(self.root)
                    self.assertEqual(result["latest_attempt"]["error"], error)
                    result["packets"][0]["ready_at_capture"]["rows"].append(2)
                    again = store.history(self.root)
                    self.assertEqual(again["packets"][0]["ready_at_capture"], {"rows": [1]})
                    self.assertEqual(again["latest_attempt"]["error"], error)
                self.assertEqual(len(cache.entries), 0)

    def test_attempt_receipts_are_written_completely_or_not_at_all(self):
        import errno

        folder = self.root / "attempts"
        folder.mkdir(parents=True)

        def full_disk(_descriptor):
            raise OSError(errno.ENOSPC, "No space left on device")

        with patch.object(store.os, "fsync", full_disk), self.assertRaises(OSError):
            store.write_new_atomic(folder / ("2" * 32 + ".json"), {"probe": {}})
        self.assertEqual(list(folder.iterdir()), [])
        store.write_new_atomic(folder / ("3" * 32 + ".json"), {"probe": {}})
        with self.assertRaises(FileExistsError):
            store.write_new_atomic(folder / ("3" * 32 + ".json"), {"probe": {}})
        self.assertEqual([p.name for p in folder.iterdir()], ["3" * 32 + ".json"])

    def test_packet_is_immutable_and_csv_verified(self):
        self.assertIsNone(self.archive()["error"])
        manifest, _review, csv_raw = store.packet(self.root, PID)
        self.assertEqual(
            manifest["artifacts"]["observations.csv"], store.digest(csv_raw)
        )
        original = (self.root / "packets" / PID / "manifest.json").read_bytes()
        self.archive()
        self.assertEqual(
            (self.root / "packets" / PID / "manifest.json").read_bytes(), original
        )
        self.assertEqual(store.history(self.root)["packet_count"], 1)

    def test_packet_binds_its_generator_separately_from_the_reference(self):
        import os

        with patch.dict(os.environ, {"FINANCIAL_EVIDENCE_SOURCE_COMMIT": "e" * 40}):
            self.archive()
        manifest, _, _ = store.packet(self.root, PID)
        self.assertEqual(manifest["producer_source_commit"], "e" * 40)
        self.assertEqual(manifest["source_commit"], reliability.SOURCE)
        for name, value in manifest["producer_modules_sha256"].items():
            self.assertEqual(
                value, store.digest(Path(store.__file__).with_name(name).read_bytes())
            )

    def test_upgrade_preserves_old_packets_and_requires_new_live_identity(self):
        self.archive()
        old_review, old_csv = fixture()
        manifest_path = self.root / "packets" / PID / "manifest.json"
        original = manifest_path.read_bytes()
        source, release = "c" * 40, "workspace-1.2.0+" + "c" * 12
        with (patch.object(store, "SOURCE", source), patch.object(store, "RELEASE", release),
              patch.object(reliability, "SOURCE", source), patch.object(reliability, "RELEASE", release)):
            self.assertFalse(store.latest(self.root)["available"])
            self.assertIsNone(store.latest(self.root)["packet"])
            self.assertEqual(store.packet(self.root, PID)[1], store.encoded(old_review))
            with self.assertRaisesRegex(ValueError, "release mismatch"):
                store.verify_pair(old_review, old_csv)
            new_review, new_csv = fixture("20260929T120000.000000Z-" + "c" * 32)
            result = self.archive(review=new_review, csv_raw=new_csv)
            self.assertIsNone(result["error"])
            self.assertTrue(store.latest(self.root)["ready"])
            report = store.read_json(self.root / "reliability.json")
            self.assertEqual(report["expected_source"], source)
            self.assertEqual(len(report["prior_releases"]), 1)
        self.assertEqual(manifest_path.read_bytes(), original)
        self.assertEqual(store.history(self.root)["packet_count"], 2)

    def test_http_reliability_preserves_release_histories_and_tail_gaps(self):
        try:
            from fastapi.testclient import TestClient
            from financial_evidence.institutional_api import create_app
        except ImportError:
            self.skipTest("optional workspace dependencies")
        self.archive()
        source, release = "c" * 40, "workspace-1.2.0+" + "c" * 12
        with (patch.object(store, "SOURCE", source), patch.object(store, "RELEASE", release),
              patch.object(reliability, "SOURCE", source), patch.object(reliability, "RELEASE", release),
              patch("financial_evidence.institutional_api.now", return_value=AT)):
            review, csv_raw = fixture("20260929T120000.000000Z-" + "c" * 32)
            self.assertIsNone(self.archive(review=review, csv_raw=csv_raw)["error"])
            with TestClient(create_app(self.root, self.events)) as client:
                response = client.get("/reliability")
                self.assertEqual(response.status_code, 200)
                report = response.json()
                self.assertEqual(report["expected_source"], source)
                self.assertEqual(len(report["prior_releases"]), 1)
                self.assertNotEqual(report["prior_releases"][0]["expected_source"], source)
                self.assertEqual(client.get("/packets/" + PID + "/review.json").status_code, 200)
                with patch("financial_evidence.institutional_api.now", return_value="2026-09-29T12:30:00+00:00"):
                    later = client.get("/reliability").json()
                self.assertEqual(later["perspectives"]["hetzner_same_host"]["expected_slots"], 2)

    def test_historical_packet_identity_remains_bound_to_its_manifest(self):
        self.archive()
        path = self.root / "packets" / PID / "manifest.json"
        original = store.read_json(path)
        for fields in ({"source_commit": "d" * 40},
                       {"source_commit": "d" * 40, "source_release": "workspace-1.2.0+" + "d" * 12},
                       {"source_release": ""}):
            path.write_bytes(store.encoded(dict(original, **fields)))
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                store.packet(self.root, PID)

    def test_as_of_does_not_backfill_capture_or_observation_date(self):
        self.archive()
        self.assertEqual(
            store.history(self.root, as_of="2026-09-29T11:59:59+00:00")["packet_count"],
            0,
        )
        self.assertEqual(store.history(self.root, as_of=AT)["packet_count"], 1)
        with self.assertRaises(ValueError):
            store.history(self.root, as_of="2027-01-01T00:00:00Z")

    def test_csv_race_and_outage_do_not_fall_back_to_prior_success(self):
        self.archive()
        review, _ = fixture()
        review["results"][0]["value"] = 999
        failed = self.archive(review=review)
        self.assertIsNotNone(failed["error"])
        self.assertFalse(failed["probe"]["ready"])
        self.assertTrue(failed["probe"]["workspace_ready"])
        self.assertFalse(store.latest(self.root)["available"])
        self.assertIsNone(store.latest(self.root)["packet"])
        self.archive(fail="/api/v1/funding-review")
        self.assertFalse(store.latest(self.root)["available"])
        self.assertEqual(store.history(self.root)["packet_count"], 1)

    def test_corruption_and_path_traversal_are_rejected(self):
        self.archive()
        with self.assertRaises(ValueError):
            store.packet(self.root, "../latest")
        path = self.root / "packets" / PID / "observations.csv"
        path.write_text("tampered")
        with self.assertRaises(ValueError):
            store.packet(self.root, PID)

    def test_changed_publisher_value_cannot_reuse_an_immutable_capture(self):
        self.archive()
        review, _ = fixture()
        review["results"][0]["value"] = 1.0
        result = self.archive(review=review, csv_raw=csv_bytes(review["results"]))
        self.assertIn("changed within reference capture", result["error"])
        self.assertFalse(store.latest(self.root)["available"])
        self.assertEqual(
            store.strict_json(store.packet(self.root, PID)[1])["results"][0]["value"], 0
        )

    def test_stopped_collector_becomes_stale(self):
        self.archive()
        with patch.object(store, "now", return_value="2026-09-29T13:00:00+00:00"):
            self.assertFalse(store.latest(self.root)["available"])

    def test_malformed_publisher_xml_or_zip_records_failed_attempt(self):
        self.archive()
        for error in (store.ParseError("bad XML"), store.BadZipFile("bad ZIP")):

            def fail(_, error=error):
                raise error

            attempt = store.archive_once(
                self.root, trigger="manual", fetcher=fetcher(), builder=fail
            )
            self.assertIsNotNone(attempt["error"])
            self.assertFalse(store.latest(self.root)["available"])

    def test_same_date_change_is_not_a_claim_of_publisher_revision(self):
        self.archive()
        other = "20260929T120000.000000Z-" + "c" * 32
        review, _ = fixture(other)
        review["results"][0]["value"] = 1.5
        self.archive(review=review, csv_raw=csv_bytes(review["results"]))
        diff = store.compare(self.root, PID, other)
        self.assertEqual(diff["changes"][0]["kind"], "same_date_observation_changed")
        self.assertIn("not_confirmed_publisher", diff["scope"])

    def body(self):
        return {
            "visitor": "d" * 32,
            "consent": True,
            "packet_id": PID,
            "kind": "packet_download",
            "traffic_class": "browser",
        }

    def test_consent_operator_exclusion_deduplication_and_erasure(self):
        self.archive()
        body = self.body()
        with self.assertRaises(ValueError):
            store.usage_event(self.events, self.root, dict(body, consent=False))
        self.assertFalse(
            store.usage_event(
                self.events, self.root, dict(body, traffic_class="operator")
            )["recorded"]
        )
        self.assertTrue(store.usage_event(self.events, self.root, body)["recorded"])
        self.assertFalse(store.usage_event(self.events, self.root, body)["recorded"])
        self.assertEqual(
            store.usage_report(self.events)["consented_download_events"], 1
        )
        db, _ = store.connect_events(self.events)
        visitor = db.execute("SELECT visitor FROM events").fetchone()[0]
        db.close()
        self.assertNotEqual(visitor, body["visitor"])
        store.usage_event(
            self.events,
            self.root,
            {"visitor": body["visitor"], "consent": True},
            forget=True,
        )
        self.assertEqual(
            store.usage_report(self.events)["consented_download_events"], 0
        )

    def test_usage_retention_expires_after_thirty_days(self):
        self.archive()
        store.usage_event(self.events, self.root, self.body())
        with patch.object(store, "now", return_value="2026-11-01T00:00:00Z"):
            self.assertEqual(
                store.usage_report(self.events)["consented_download_events"], 0
            )

    def test_api_restart_reads_same_packets_and_rejects_untrusted_events(self):
        try:
            from fastapi.testclient import TestClient

            from financial_evidence.institutional_api import create_app
        except ImportError:
            self.skipTest("optional workspace dependencies")
        self.archive()
        for _ in range(2):
            with TestClient(create_app(self.root, self.events)) as client:
                self.assertEqual(
                    client.get("/latest").json()["packet"]["packet_id"], PID
                )
                self.assertEqual(
                    client.post("/events", json=self.body()).status_code, 403
                )
                self.assertEqual(
                    client.post(
                        "/events", headers={"Origin": store.SITE}, json=self.body()
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    client.post(
                        "/events",
                        headers={
                            "Origin": store.SITE,
                            "Content-Type": "application/json",
                        },
                        content="x" * 1025,
                    ).status_code,
                    413,
                )
                self.assertEqual(
                    client.get("/packets/" + PID + "/review.json").status_code, 200
                )


if __name__ == "__main__":
    unittest.main()
