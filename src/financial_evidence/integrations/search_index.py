"""Algolia index of disclosure metadata and the coverage list.

Records are built from run envelopes (bank_review rows today). Each record
holds metadata only: issuer, reporting period, metric name and whether it was
observed, the source URL and its SHA-256, the publication date when known and
the explicit gaps. Figures stay in the receipted envelope, and raw document
text is never indexed. Record ids are stable, so re-indexing a run replaces
its records instead of adding copies.

  ALGOLIA_APP_ID     application id
  ALGOLIA_ADMIN_KEY  a key that may add objects to the index (write)
  ALGOLIA_INDEX      index name

Plain HTTPS to Algolia's REST API through the standard library.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import quote, urlsplit

from .common import Disabled, IntegrationError, check_envelope, read_env, result_rows

SERVICE = "search index"
REQUIRED = ("ALGOLIA_APP_ID", "ALGOLIA_ADMIN_KEY", "ALGOLIA_INDEX")
APP_ID = re.compile(r"^[A-Za-z0-9]{4,32}$")
INDEX = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
METRIC = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,99}$")
ERROR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,60}$")
MAX_TEXT = 300
MAX_RECORD_BYTES = 8_000
BATCH = 1000
# Jobs whose rows describe one issuer each, and the metrics each row may carry.
ROW_JOBS = {"bank_review": ("gnpa_pct", "nnpa_pct", "crar_pct", "casa_pct")}


@dataclass(frozen=True)
class SearchConfig:
    app_id: str
    api_key: str = field(repr=False)
    index: str = ""

    def hosts(self) -> list[str]:
        """Algolia's write host first, then its documented fallbacks."""
        return [f"{self.app_id}.algolia.net"] + [f"{self.app_id}-{n}.algolianet.com" for n in (1, 2, 3)]


def config_from_env(environ: Mapping[str, str] | None = None) -> SearchConfig | None:
    values = read_env(SERVICE, REQUIRED, (), environ)
    if values is None:
        return None
    if not APP_ID.match(values["ALGOLIA_APP_ID"]):
        raise IntegrationError("ALGOLIA_APP_ID must be letters and digits only")
    if not INDEX.match(values["ALGOLIA_INDEX"]):
        raise IntegrationError("ALGOLIA_INDEX must be letters, digits, _, . or - (up to 128)")
    return SearchConfig(values["ALGOLIA_APP_ID"], values["ALGOLIA_ADMIN_KEY"], values["ALGOLIA_INDEX"])


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    return config_from_env(environ) is not None


# --- Records ---------------------------------------------------------------------------------


def object_id(*parts: Any) -> str:
    """A stable id from the record's identity, independent of run time and field order."""
    text = "|".join("" if part is None else str(part) for part in parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:40]


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:MAX_TEXT] if value else None


def _https_url(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 500:
        return None
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    return value


def _date(value: Any) -> str | None:
    if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    return None


def _check_size(record: dict) -> dict:
    if len(json.dumps(record, sort_keys=True).encode("utf-8")) > MAX_RECORD_BYTES:
        raise IntegrationError(f"record {record['objectID']} is larger than {MAX_RECORD_BYTES} bytes")
    return record


def records_from_envelope(envelope: Mapping[str, Any]) -> list[dict]:
    """Metric records for each covered row and one coverage record per issuer.

    Only named fields are copied, strings are trimmed, and unknown fields
    (including any raw text a job might carry) are ignored.
    """
    envelope = check_envelope(dict(envelope))
    job = envelope["job"]
    metrics = ROW_JOBS.get(job)
    if metrics is None:
        return []
    run = {"job": job, "code_sha256": envelope["code_sha256"], "run_started_utc": _text(envelope["started_utc"])}
    records: list[dict] = []
    for row in result_rows(envelope):
        slug = row.get("slug")
        if not isinstance(slug, str) or not SLUG.match(slug):
            continue
        receipt = row.get("receipt") if isinstance(row.get("receipt"), dict) else {}
        covered = row.get("status") == "ok"
        name = _text(row.get("name")) if covered else None
        period = _date(row.get("period_end")) if covered else None
        source_url = _https_url(row.get("url"))
        publication_date = _date(row.get("publication_date")) if covered else None
        values = row.get("metrics") if covered and isinstance(row.get("metrics"), dict) else {}
        bases = row.get("bases") if isinstance(row.get("bases"), dict) else {}
        observed = [m for m in metrics if values.get(m) is not None]
        missing = [m for m in metrics if values.get(m) is None]
        issuer = {
            "issuer_slug": slug,
            "issuer_name": name,
            "sector": _text(row.get("sector")) if covered else None,
            "reporting_period": period,
            "source_url": source_url,
            "source_sha256": receipt.get("sha256") if re.match(r"^[0-9a-f]{64}$", str(receipt.get("sha256"))) else None,
            "retrieved_utc": _text(receipt.get("retrieved_utc")),
            "publication_date": publication_date,
            "publication_date_status": "observed" if publication_date else "needs_source",
        }
        issuer_gaps = []
        if covered:
            if name is None:
                issuer_gaps.append("issuer_name_missing")
            if period is None:
                issuer_gaps.append("reporting_period_missing")
            if publication_date is None:
                issuer_gaps.append("publication_date_needs_source")
        else:
            issuer_gaps.append("record_unavailable")
        if source_url is None:
            issuer_gaps.append("source_url_missing")
        error = row.get("error")
        records.append(_check_size({
            "objectID": "c-" + object_id("coverage", job, slug),
            "record_type": "coverage",
            **issuer,
            "coverage_status": "covered" if covered else "unavailable",
            "unavailable_reason": error if not covered and isinstance(error, str) and ERROR_NAME.match(error) else None,
            "metrics_observed": observed,
            "metrics_missing": missing if covered else list(metrics),
            "gaps": issuer_gaps,
            **run,
        }))
        if not covered:
            continue
        for metric in metrics:
            basis = bases.get(metric)
            gaps = list(issuer_gaps)
            if values.get(metric) is None:
                gaps.insert(0, "metric_not_observed")
            records.append(_check_size({
                "objectID": "m-" + object_id("metric", job, slug, period or "unknown", metric),
                "record_type": "disclosure_metric",
                **issuer,
                "metric": metric,
                "metric_status": "observed" if values.get(metric) is not None else "not_observed",
                "basis": _text(basis),
                "gaps": gaps,
                **run,
            }))
    return records


# --- Sending ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexResult:
    index: str
    count: int
    task_ids: list[int]


def _post(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    request = Request(url, data=body, method="POST", headers=dict(headers))
    try:
        with urlopen(request, timeout=30) as response:
            return int(getattr(response, "status", 200)), response.read()
    except HTTPError as exc:
        return exc.code, exc.read()


def index_records(records: Iterable[Mapping[str, Any]], *, config: SearchConfig | None = None,
                  environ: Mapping[str, str] | None = None,
                  transport: Callable[[str, bytes, Mapping[str, str]], tuple[int, bytes]] | None = None) -> IndexResult:
    """Add or replace records by objectID, in batches of 1,000."""
    config = config or config_from_env(environ)
    if config is None:
        raise Disabled(SERVICE, REQUIRED)
    records = [dict(record) for record in records]
    for record in records:
        if not isinstance(record.get("objectID"), str):
            raise IntegrationError("every record needs a string objectID")
    send = transport or _post
    headers = {"X-Algolia-Application-Id": config.app_id, "X-Algolia-API-Key": config.api_key,
               "Content-Type": "application/json"}
    path = f"/1/indexes/{quote(config.index, safe='')}/batch"
    task_ids: list[int] = []
    for start in range(0, len(records), BATCH):
        chunk = records[start:start + BATCH]
        body = json.dumps({"requests": [{"action": "updateObject", "body": record} for record in chunk]},
                          sort_keys=True).encode("utf-8")
        last = ""
        for host in config.hosts():
            try:
                status, reply = send(f"https://{host}{path}", body, headers)
            except OSError as exc:  # unreachable host: try the next one
                last = type(exc).__name__
                continue
            if 500 <= status < 600:
                last = f"HTTP {status}"
                continue
            if status in (401, 403):
                raise IntegrationError(f"Algolia refused the key (HTTP {status}); check ALGOLIA_APP_ID and that "
                                       "ALGOLIA_ADMIN_KEY may add objects to ALGOLIA_INDEX")
            if not 200 <= status < 300:
                raise IntegrationError(f"Algolia batch failed with HTTP {status}")
            try:
                task = json.loads(reply.decode("utf-8") or "{}").get("taskID")
            except (ValueError, AttributeError):
                task = None
            if isinstance(task, int):
                task_ids.append(task)
            break
        else:
            raise IntegrationError(f"Algolia unreachable on every host ({last})")
    return IndexResult(config.index, len(records), task_ids)


def index_envelope(envelope: Mapping[str, Any], **options) -> IndexResult:
    return index_records(records_from_envelope(envelope), **options)
