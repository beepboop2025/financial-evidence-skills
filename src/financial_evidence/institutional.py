"""Forward-only public evidence packets and private, consented usage counters."""

import argparse
import copy
import fcntl
import hashlib
import hmac
import json
import os
import random
import re
import sqlite3
import stat
import sys
import uuid
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from threading import Lock
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from . import funding_archive
from .original_publishers import build as build_original_review
from .reliability import (
    RELEASE,
    SOURCE,
    encoded,
    expected_identity,
    fetch,
    now,
    sample,
    strict_json,
    summarize_releases,
    timestamp,
)

CAPTURE = re.compile(r"\d{8}T\d{6}\.\d{6}Z-[0-9a-f]{32}")
TOKEN = re.compile(r"[0-9a-f]{32}")
SITE = "https://beepboop2025.github.io"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read_json(path):
    if path.is_symlink() or path.stat().st_size > 262144:
        raise ValueError("invalid stored artifact")
    return strict_json(path.read_bytes())


def write_new(path, value):
    with path.open("xb") as stream:
        stream.write(encoded(value))
        stream.flush()
        os.fsync(stream.fileno())


def replace(path, value):
    temporary = path.with_name("." + path.name + "-" + uuid.uuid4().hex)
    write_new(temporary, value)
    os.replace(temporary, path)


def write_new_atomic(path, value):
    """Create ``path`` holding ``value`` completely, or leave nothing behind.

    write_new() fills the final name in place, so full disks left zero-byte
    attempt receipts (77 on fsn1 between 2026-10-29 and 2026-10-31) that broke
    every later capture and the public history and reliability reads. Write a hidden
    sibling first, then link it into place; like write_new, an existing name
    is never replaced.
    """
    temporary = path.with_name("." + path.name + "-" + uuid.uuid4().hex)
    try:
        write_new(temporary, value)
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_attempts(root):
    """Return the archive's attempt receipts and the count of empty ones.

    A zero-byte receipt was created but never written (for example on a full
    disk) and holds no acquisition record, so it is counted and reported,
    never parsed or reconstructed. Any other unreadable receipt still raises.
    """
    attempts, empty = [], 0
    for path in sorted((Path(root) / "attempts").glob("*.json")):
        if not path.is_symlink() and path.is_file() and path.stat().st_size == 0:
            empty += 1
            continue
        attempts.append(read_json(path))
    return attempts, empty


def verify_pair(review, csv_raw, *, expected_source=None):
    """A CSV from a different capture must never be attached to this review."""
    source = SOURCE if expected_source is None else expected_source
    if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{40}", source):
        raise ValueError("invalid expected review source")
    capture_id = review.get("capture_id", "")
    if not CAPTURE.fullmatch(capture_id) or review.get("schema") not in (
        "liquidity-lab.funding-review.v1",
        "financial-evidence.original-publisher-review.v1",
    ):
        raise ValueError("unsupported review")
    if (
        review.get("observed_release", {}).get("source_commit") != source
        or review.get("runtime_release", {}).get("source_commit") != source
    ):
        raise ValueError("review release mismatch")
    if (
        review.get("release_identity") != "matched"
        or review.get("runtime_release_identity") != "matched"
    ):
        raise ValueError("unverified release")
    if review.get("available") is not True or review.get("stale") is not False:
        raise ValueError("review unavailable or stale")
    scope = funding_archive._scope(review)
    report = dict(
        review, status=review["data_readiness"], evaluated_at=review["captured_at"]
    )
    rows = funding_archive._rows(csv_raw, review["captured_at"], report, scope)
    for row in rows:
        expected_unit = "%" if row["metric_id"] in funding_archive.METRICS[:4] else "$B"
        if row["unit"] != expected_unit:
            raise ValueError("unexpected metric unit")
    public = review.get("results")
    if not isinstance(public, list) or len(public) != len(rows):
        raise ValueError("review row count mismatch")
    for expected, actual in zip(rows, public):
        if any(actual.get(key) != value for key, value in expected.items()):
            raise ValueError("CSV and review disagree")
    return rows


def archive_once(
    root,
    *,
    trigger="schedule",
    fetcher=fetch,
    builder=build_original_review,
    perspective="hetzner_same_host",
    private_reference_dir=None,
):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for child in ("packets", "attempts", "publisher-blobs"):
        (root / child).mkdir(exist_ok=True)
    with (root / ".archive.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identifier = uuid.uuid4().hex
        probe, docs = sample(
            perspective=perspective,
            trigger=trigger,
            run_id=identifier,
            fetcher=fetcher,
        )
        attempt = {
            "schema": "financial-evidence.packet-attempt.v1",
            "attempt_id": identifier,
            "probe": probe,
            "packet_id": None,
            "error": None,
        }
        reference_ready = False
        publisher_review_ready = False
        try:
            if not probe["available"] or not probe["release_matches"]:
                raise ValueError("service_or_release_unavailable")
            reference_ready = probe["ready"]
            private_root = private_reference_dir or os.environ.get(
                "FINANCIAL_EVIDENCE_PRIVATE_FUNDING_ARCHIVE"
            )
            if private_root:
                review, csv_raw = funding_archive.read_operator_reference(
                    private_root, docs["release"]
                )
                if csv_raw is None:
                    raise ValueError("private funding reference unavailable")
                public = docs["review"]
                if any(public.get(key) != review.get(key) for key in (
                    "capture_id", "captured_at", "manifest_sha256",
                    "observed_release", "runtime_release",
                )):
                    raise ValueError("public and private capture identities differ")
                projected, _ = funding_archive.public_funding_projection(
                    review, csv_raw, digest(csv_raw)
                )
                if projected["results"] != public.get("results") or (
                    projected.get("publication_projection", {}).get("source_artifact_sha256")
                    != public.get("publication_projection", {}).get("source_artifact_sha256")
                ):
                    raise ValueError("public projection does not bind private reference")
                reference_ready = bool(
                    review.get("ready") is True
                    and review.get("data_readiness") == "checks_passed"
                    and review.get("runtime_release_identity") == "matched"
                    and not review.get("issues")
                )
                attempt["private_reference"] = {
                    "scope": "local_verified_capture_for_independent_publisher_crosscheck",
                    "capture_id": review["capture_id"],
                    "csv_sha256": digest(csv_raw),
                    "public_projection_verified": True,
                }
                attempt["csv_request"] = {
                    "transport": "local_readonly_archive", "error": None,
                    "body_sha256": digest(csv_raw), "bytes": len(csv_raw),
                }
            else:
                receipt, csv_raw = fetcher("/api/v1/funding-review.csv")
                attempt["csv_request"] = receipt
                if receipt["http_status"] != 200 or receipt["error"]:
                    raise ValueError("CSV unavailable")
                review = docs["review"]
            verify_pair(review, csv_raw)
            restricted_targets = [
                row["metric_id"] for row in review["results"]
                if row.get("value_state") == "restricted"
            ]
            if restricted_targets:
                review, csv_raw, publisher_sources = builder(
                    review, allow_restricted_reference=True
                )
                attempt["reference_comparison"] = {
                    "mode": "dated_targets_for_withheld_values",
                    "not_performed": restricted_targets,
                }
            else:
                review, csv_raw, publisher_sources = builder(review)
            verify_pair(review, csv_raw)
            publisher_review_ready = bool(
                review.get("ready") is True and not restricted_targets
            )
            for _, raw, receipt in publisher_sources:
                blob = root / "publisher-blobs" / receipt["sha256"]
                if blob.exists():
                    if (
                        blob.is_symlink()
                        or digest(blob.read_bytes()) != receipt["sha256"]
                    ):
                        raise ValueError("publisher blob changed")
                else:
                    with blob.open("xb") as stream:
                        stream.write(raw)
                        stream.flush()
                        os.fsync(stream.fileno())
            capture_id = review["capture_id"]
            folder = root / "packets" / capture_id
            if folder.exists():
                old, prior_raw, _ = packet(root, capture_id)
                if old["source_manifest_sha256"] != review["manifest_sha256"]:
                    raise ValueError("capture identity changed")
                if strict_json(prior_raw)["results"] != review["results"]:
                    raise ValueError(
                        "publisher observation changed within reference capture"
                    )
            else:
                staging = root / "packets" / (".staging-" + identifier)
                staging.mkdir()
                review_raw = encoded(review)
                for name, raw in (
                    ("review.json", review_raw),
                    ("observations.csv", csv_raw),
                ):
                    with (staging / name).open("xb") as stream:
                        stream.write(raw)
                        stream.flush()
                        os.fsync(stream.fileno())
                manifest = {
                    "schema": "financial-evidence.public-packet.v1",
                    "packet_id": capture_id,
                    "archived_at": now(),
                    "source_captured_at": review["captured_at"],
                    "source_manifest_sha256": review["manifest_sha256"],
                    "source_response_sha256": probe["requests"]["review"][
                        "body_sha256"
                    ],
                    "knowledge_time_basis": "first_verified_in_this_forward_archive",
                    "source_release": RELEASE,
                    "source_commit": SOURCE,
                    "producer_source_commit": os.environ.get(
                        "FINANCIAL_EVIDENCE_SOURCE_COMMIT", "unknown"
                    ),
                    "producer_modules_sha256": {
                        name: digest(Path(__file__).with_name(name).read_bytes())
                        for name in (
                            "institutional.py",
                            "original_publishers.py",
                            "reliability.py",
                            "funding_archive.py",
                        )
                    },
                    "method_version": review.get(
                        "method_version", "synthetic_test_fixture"
                    ),
                    "review_asof": review.get("review_asof"),
                    "review_scope": review.get("review_scope"),
                    "latest_per_instrument": False,
                    "ready_at_capture": review["ready"],
                    "artifacts": {
                        "review.json": digest(review_raw),
                        "observations.csv": digest(csv_raw),
                    },
                    "publisher_receipts": {
                        name: receipt for name, _, receipt in publisher_sources
                    },
                    "value_basis": review.get("value_basis", "synthetic_test_fixture"),
                }
                write_new(staging / "manifest.json", manifest)
                os.rename(staging, folder)
            attempt["packet_id"] = capture_id
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            ParseError,
            BadZipFile,
        ) as error:
            attempt["error"] = type(error).__name__ + ": " + str(error)[:140]
        attempt["recorded_at"] = now()
        probe["workspace_ready"] = probe["ready"]
        probe["ready"] = bool(
            reference_ready
            and publisher_review_ready
            and attempt["error"] is None
            and attempt["packet_id"] is not None
        )
        probe["includes_original_publisher_checks"] = True
        write_new_atomic(root / "attempts" / (identifier + ".json"), attempt)
        replace(
            root / "latest.json",
            {"attempt_id": identifier, "sha256": digest(encoded(attempt))},
        )
        observations = [item["probe"] for item in read_attempts(root)[0]]
        replace(root / "reliability.json", summarize_releases(observations))
        replace(root / "coverage.json", history(root))
        return attempt


def packet(root, identifier):
    if not CAPTURE.fullmatch(identifier):
        raise ValueError("invalid packet id")
    folder = Path(root) / "packets" / identifier
    if folder.is_symlink():
        raise ValueError("invalid packet folder")
    manifest = read_json(folder / "manifest.json")
    if (
        manifest.get("schema") != "financial-evidence.public-packet.v1"
        or manifest.get("packet_id") != identifier
    ):
        raise ValueError("invalid packet manifest")
    values = []
    for name in ("review.json", "observations.csv"):
        path = folder / name
        if path.is_symlink() or path.stat().st_size > 131072:
            raise ValueError("invalid packet artifact")
        raw = path.read_bytes()
        if digest(raw) != manifest["artifacts"][name]:
            raise ValueError("packet hash mismatch")
        values.append(raw)
    release, source = manifest.get("source_release"), manifest.get("source_commit")
    if not isinstance(release, str) or not isinstance(source, str) or not release or not source:
        raise ValueError("missing packet release identity")
    expected_identity({
        "FINANCIAL_EVIDENCE_EXPECTED_RELEASE": release,
        "FINANCIAL_EVIDENCE_EXPECTED_SOURCE": source,
    })
    verify_pair(strict_json(values[0]), values[1], expected_source=source)
    return manifest, *values


def public_packet(root, identifier):
    """Project only after original immutable bytes and release identity verify."""
    manifest, raw, csv_raw = packet(root, identifier)
    review, public_csv = funding_archive.public_funding_projection(
        strict_json(raw), csv_raw, digest(csv_raw)
    )
    if "publication_projection" not in review:
        return manifest, raw, csv_raw
    public_raw = encoded(review)
    projected = copy.deepcopy(manifest)
    projected.update(
        schema="financial-evidence.public-packet-projection.v1",
        publication_ready=False,
        publication_status="redistribution_restricted",
        original_public_manifest_sha256=digest(encoded(manifest)),
        original_artifacts=copy.deepcopy(manifest["artifacts"]),
        artifacts={"review.json": digest(public_raw),
                   "observations.csv": digest(public_csv)},
        publication_projection=review["publication_projection"],
    )
    return projected, public_raw, public_csv


def public_latest(root):
    value = latest(root)
    if value["packet"] is not None:
        manifest, raw, _ = public_packet(root, value["packet"]["packet_id"])
        review = strict_json(raw)
        value["packet"] = manifest
        value["ready"] = bool(value["ready"] and review["ready"])
        if "publication_projection" in review:
            value["publication_status"] = "redistribution_restricted"
            value["operational_attempt_scope"] = "capture_time_before_public_projection"
    return value


_MANIFEST_FIELDS = (
    "packet_id", "archived_at", "source_captured_at", "review_asof",
    "ready_at_capture", "source_manifest_sha256",
)
_ATTEMPT_FIELDS = ("recorded_at", "packet_id", "error")


def _revision(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class _ChangedDuringRead(OSError):
    pass


class _HistoryCache:
    def __init__(self, capacity):
        self.capacity = capacity
        self.entries = {}
        self.keys = []
        self.lock = Lock()

    def get(self, key, revision):
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None and entry[0] == revision:
                return entry[1]
        return None

    def put(self, key, revision, entry):
        with self.lock:
            if key not in self.entries:
                if len(self.keys) < self.capacity:
                    self.keys.append(key)
                else:
                    # Sequential full scans would evict every entry in an LRU
                    # as soon as the archive exceeded its capacity by one.
                    slot = random.randrange(self.capacity)
                    del self.entries[self.keys[slot]]
                    self.keys[slot] = key
            self.entries[key] = (revision, entry)


_HISTORY_CACHE = _HistoryCache(32768)


def _read_history_projection(path, revision, fields):
    # The archive may replace a receipt between enumeration and opening it.
    # Only cache bytes read from the same file revision that keyed this lookup.
    with path.open("rb") as stream:
        raw = stream.read(revision[2] + 1)
        if _revision(os.fstat(stream.fileno())) != revision:
            raise _ChangedDuringRead("archive file changed while reading history")
    value = strict_json(raw)
    clock = "archived_at" if fields == _MANIFEST_FIELDS else "recorded_at"
    # Older files outside the cutoff only need a clock. Require display fields
    # when the original history reader would have included their record.
    return timestamp(value[clock]), {key: value[key] for key in fields if key in value}


def _history_projection(path, revision, fields):
    name = str(path)
    if sys.getsizeof(name) > 1024:
        return _read_history_projection(path, revision, fields)
    key = (name, fields)
    cached = _HISTORY_CACHE.get(key, revision)
    if cached is not None:
        return cached
    entry = _read_history_projection(path, revision, fields)
    public = entry[1]
    # Legacy JSON accepts nested values and large strings. Return them intact
    # while limiting retained public fields, including Unicode, to 1 KiB.
    if (
        all(not isinstance(value, (dict, list)) for value in public.values())
        and sys.getsizeof(public) + sum(map(sys.getsizeof, public.values())) <= 1024
    ):
        _HISTORY_CACHE.put(key, revision, entry)
    return entry


def _history_entry(path, fields):
    for _ in range(2):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_size > 262144:
            raise ValueError("invalid stored artifact")
        if fields == _ATTEMPT_FIELDS and stat.S_ISREG(info.st_mode) and info.st_size == 0:
            return None
        try:
            return _history_projection(path, _revision(info), fields)
        except _ChangedDuringRead:
            continue
    raise _ChangedDuringRead("archive file changed while reading history")


def history(root, *, as_of=None, limit=96):
    cutoff = timestamp(as_of or now())
    if cutoff > timestamp(now()):
        raise ValueError("future as-of is unsupported")
    rows = []
    root = Path(root).absolute()
    for folder in (root / "packets").iterdir():
        if CAPTURE.fullmatch(folder.name):
            archived, manifest = _history_entry(folder / "manifest.json", _MANIFEST_FIELDS)
            if archived <= cutoff:
                rows.append((archived, {key: manifest[key] for key in _MANIFEST_FIELDS}))
    rows.sort(key=lambda item: (item[0], item[1]["packet_id"]))
    last = last_clock = None
    empty_attempts = 0
    for path in sorted((root / "attempts").glob("*.json")):
        entry = _history_entry(path, _ATTEMPT_FIELDS)
        if entry is None:
            empty_attempts += 1
            continue
        recorded, attempt = entry
        if recorded <= cutoff and (last_clock is None or recorded > last_clock):
            last_clock, last = recorded, attempt
    return {
        "schema": "financial-evidence.forward-coverage.v1",
        "as_of": cutoff.isoformat(),
        "knowledge_time_basis": "first_verified_in_this_forward_archive",
        "scope": "observed_packets_only_not_complete_publisher_vintages",
        "first_archived_at": rows[0][1]["archived_at"] if rows else None,
        "last_archived_at": rows[-1][1]["archived_at"] if rows else None,
        "packet_count": len(rows),
        "packets": [copy.deepcopy(row) for _, row in rows[-limit:]],
        "truncated": len(rows) > limit,
        "latest_attempt": {k: copy.deepcopy(last[k]) for k in _ATTEMPT_FIELDS}
        if last
        else None,
        # Receipts created but never written hold no acquisition record.
        "empty_attempt_receipts": empty_attempts,
    }


def latest(root):
    reference = read_json(Path(root) / "latest.json")
    if not TOKEN.fullmatch(reference["attempt_id"]):
        raise ValueError("invalid attempt id")
    attempt = read_json(Path(root) / "attempts" / (reference["attempt_id"] + ".json"))
    if digest(encoded(attempt)) != reference["sha256"]:
        raise ValueError("attempt integrity mismatch")
    age = (
        timestamp(now()) - timestamp(attempt["probe"]["observed_at"])
    ).total_seconds()
    source_age = attempt["probe"].get("capture_age_seconds")
    source_current = (
        isinstance(source_age, (int, float))
        and not isinstance(source_age, bool)
        and 0 <= source_age + age <= 1200
    )
    usable = (
        attempt["packet_id"] is not None
        and attempt["error"] is None
        and attempt["probe"].get("expected_source") == SOURCE
        and attempt["probe"].get("expected_release") == RELEASE
        and attempt["probe"].get("release_matches") is True
        and 0 <= age <= 1200
        and source_current
    )
    manifest = packet(root, attempt["packet_id"])[0] if usable else None
    if manifest and (
        manifest["source_commit"] != SOURCE or manifest["source_release"] != RELEASE
    ):
        raise ValueError("latest packet release mismatch")
    return {
        "available": usable,
        "ready": usable and attempt["probe"]["ready"],
        "age_seconds": age,
        "attempt": attempt,
        "packet": manifest,
    }


def compare(root, left, right):
    a, ar, _ = public_packet(root, left)
    b, br, _ = public_packet(root, right)
    if timestamp(a["archived_at"]) > timestamp(b["archived_at"]):
        raise ValueError("comparison must run forward")
    before, after = strict_json(ar)["results"], strict_json(br)["results"]
    changes = []
    keys = ("value", "unit", "observation_date", "value_state", "source")
    for old, new in zip(before, after):
        if old["metric_id"] != new["metric_id"]:
            raise ValueError("different metric sets")
        if any(old[k] != new[k] for k in keys):
            changes.append(
                {
                    "metric_id": old["metric_id"],
                    "kind": "new_observation_date"
                    if old["observation_date"] != new["observation_date"]
                    else "same_date_observation_changed",
                    "before": {k: old[k] for k in keys},
                    "after": {k: new[k] for k in keys},
                }
            )
    return {
        "before": left,
        "after": right,
        "changes": changes,
        "scope": "captured_differences_not_confirmed_publisher_revision_events",
    }


def connect_events(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = root / "visitor.key"
    if not key.exists():
        temporary = root / (".key-" + uuid.uuid4().hex)
        try:
            with temporary.open("xb") as stream:
                stream.write(os.urandom(32))
                stream.flush()
                os.fsync(stream.fileno())
            temporary.chmod(0o600)
            os.link(temporary, key)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
    if key.is_symlink() or key.stat().st_size != 32:
        raise ValueError("invalid private usage key")
    db = sqlite3.connect(root / "usage.sqlite", timeout=5)
    db.execute(
        "CREATE TABLE IF NOT EXISTS events (visitor TEXT NOT NULL, day TEXT NOT NULL, packet TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(visitor, day, packet, kind))"
    )
    cutoff = (timestamp(now()) - timedelta(days=29)).date().isoformat()
    db.execute("DELETE FROM events WHERE day < ?", (cutoff,))
    db.commit()
    return db, key.read_bytes()


def usage_event(root, archive, body, *, forget=False):
    expected = (
        {"visitor", "consent"}
        if forget
        else {"visitor", "consent", "packet_id", "kind", "traffic_class"}
    )
    if (
        not isinstance(body, dict)
        or set(body) != expected
        or body.get("consent") is not True
        or not TOKEN.fullmatch(str(body.get("visitor", "")))
    ):
        raise ValueError("explicit consent and a random visitor id are required")
    if not forget and body["traffic_class"] == "operator":
        return {"recorded": False, "reason": "operator_excluded"}
    if not forget:
        if body["kind"] != "packet_download" or body["traffic_class"] != "browser":
            raise ValueError("unsupported event")
        packet(archive, body["packet_id"])
    db, key = connect_events(root)
    with closing(db), db:
        visitor = hmac.new(key, body["visitor"].encode(), hashlib.sha256).hexdigest()
        if forget:
            db.execute("DELETE FROM events WHERE visitor = ?", (visitor,))
            result = {"deleted": True}
        else:
            day = timestamp(now()).date().isoformat()
            if (
                db.execute(
                    "SELECT count(*) FROM events WHERE day = ?", (day,)
                ).fetchone()[0]
                >= 5000
                or db.execute(
                    "SELECT count(*) FROM events WHERE day = ? AND visitor = ?",
                    (day, visitor),
                ).fetchone()[0]
                >= 50
            ):
                raise ValueError("daily event allowance reached")
            cursor = db.execute(
                "INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?)",
                (visitor, day, body["packet_id"], body["kind"]),
            )
            result = {
                "recorded": bool(cursor.rowcount),
                "scope": "unverified_consented_browser_event",
            }
    return result


def usage_report(root):
    db, _ = connect_events(root)
    cutoff = (timestamp(now()) - timedelta(days=13)).date().isoformat()
    rows = db.execute(
        "SELECT visitor, count(DISTINCT day) FROM events WHERE day >= ? GROUP BY visitor",
        (cutoff,),
    ).fetchall()
    total = db.execute("SELECT count(*) FROM events").fetchone()[0]
    db.close()
    return {
        "evaluated_at": now(),
        "retention_days": 30,
        "consented_download_events": total,
        "anonymous_visitors_14d": len(rows),
        "visitors_on_3_days_in_14d": sum(days >= 3 for _, days in rows),
        "verified_fund_organizations": None,
        "verified_fund_basis": "organization_verification_is_not_inferred_from_anonymous_events",
        "scope": "client_reported_usage_not_fund_adoption_or_analyst_time_saved",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("archive", "history", "usage"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--as-of")
    parser.add_argument("--trigger", choices=("manual", "schedule"), default="schedule")
    args = parser.parse_args()
    if args.command == "archive":
        value = archive_once(args.directory, trigger=args.trigger)
    elif args.command == "history":
        value = history(args.directory, as_of=args.as_of)
    else:
        value = usage_report(args.directory)
        from .application_usage import report as application_report

        value["applications"] = application_report(args.directory)
    print(json.dumps(value, indent=2))
    return 1 if args.command == "archive" and value["error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
