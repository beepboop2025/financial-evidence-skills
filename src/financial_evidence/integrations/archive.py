"""Content-addressed archive for run envelopes and source documents.

Works with any S3-compatible store, including Backblaze B2 and Cloudflare R2.
Objects are keyed by the SHA-256 of their bytes, so the same envelope or
document is stored once; an upload is skipped when the key already exists.

Turn it on with:
  ARCHIVE_S3_ENDPOINT  https origin, e.g. https://s3.us-west-004.backblazeb2.com
                       or https://<account-id>.r2.cloudflarestorage.com
  ARCHIVE_S3_BUCKET    bucket name
  ARCHIVE_S3_KEY_ID    access key id (B2 application key id, R2 access key id)
  ARCHIVE_S3_SECRET    secret access key
  ARCHIVE_S3_REGION    optional; derived from a B2 endpoint, "auto" for R2,
                       otherwise us-east-1

boto3 is used when installed (``pip install "financial-evidence[archive]"``);
otherwise a minimal stdlib AWS Signature Version 4 client does HEAD and PUT.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import importlib
import mimetypes
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping, NamedTuple, Protocol
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from .common import Disabled, IntegrationError, canonical_json, check_envelope, https_base, read_env, sha256_hex

SERVICE = "archive"
REQUIRED = ("ARCHIVE_S3_ENDPOINT", "ARCHIVE_S3_BUCKET", "ARCHIVE_S3_KEY_ID", "ARCHIVE_S3_SECRET")
OPTIONAL = ("ARCHIVE_S3_REGION",)
BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
REGION = re.compile(r"^[a-z0-9-]{2,40}$")
B2_ENDPOINT = re.compile(r"^s3\.([a-z0-9-]+)\.backblazeb2\.com$")
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
ENVELOPE_PREFIX = "envelopes/"
DOCUMENT_PREFIX = "documents/"


@dataclass(frozen=True)
class ArchiveConfig:
    endpoint: str
    bucket: str
    key_id: str
    secret: str = field(repr=False)
    region: str = "us-east-1"

    @property
    def host(self) -> str:
        return urlsplit(self.endpoint).hostname or ""


def default_region(endpoint: str) -> str:
    host = urlsplit(endpoint).hostname or ""
    match = B2_ENDPOINT.match(host)
    if match:
        return match.group(1)
    if host.endswith(".r2.cloudflarestorage.com"):
        return "auto"
    return "us-east-1"


def config_from_env(environ: Mapping[str, str] | None = None) -> ArchiveConfig | None:
    values = read_env(SERVICE, REQUIRED, OPTIONAL, environ)
    if values is None:
        return None
    endpoint = https_base(values["ARCHIVE_S3_ENDPOINT"], "ARCHIVE_S3_ENDPOINT")
    bucket = values["ARCHIVE_S3_BUCKET"]
    if not BUCKET.match(bucket):
        raise IntegrationError("ARCHIVE_S3_BUCKET must be a plain bucket name (lower-case letters, digits, . or -)")
    region = values.get("ARCHIVE_S3_REGION") or default_region(endpoint)
    if not REGION.match(region):
        raise IntegrationError("ARCHIVE_S3_REGION must look like us-west-004, auto or us-east-1")
    return ArchiveConfig(endpoint, bucket, values["ARCHIVE_S3_KEY_ID"], values["ARCHIVE_S3_SECRET"], region)


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    return config_from_env(environ) is not None


# --- AWS Signature Version 4 (stdlib) -------------------------------------------------------


class Signed(NamedTuple):
    headers: dict[str, str]
    canonical_request: str
    string_to_sign: str
    signature: str


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def sign_v4(method: str, url: str, headers: Mapping[str, str], payload_sha256: str, *, key_id: str,
            secret: str, region: str, service: str = "s3", when: datetime | None = None) -> Signed:
    """Sign one request with AWS Signature Version 4 (header form, S3 rules: no double encoding).

    Returns every header to send, including Host, x-amz-date, x-amz-content-sha256
    and Authorization. The secret never appears in the result.
    """
    when = (when or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date = when.strftime("%Y%m%dT%H%M%SZ")
    parts = urlsplit(url)
    merged = {name.lower(): " ".join(str(value).split()) for name, value in headers.items()}
    merged["host"] = parts.netloc
    merged["x-amz-date"] = amz_date
    merged["x-amz-content-sha256"] = payload_sha256
    signed_names = sorted(merged)
    canonical_uri = quote(unquote(parts.path) or "/", safe="/~")
    query = sorted((quote(k, safe="-_.~"), quote(v, safe="-_.~"))
                   for k, v in parse_qsl(parts.query, keep_blank_values=True))
    canonical_query = "&".join(f"{k}={v}" for k, v in query)
    canonical_headers = "".join(f"{name}:{merged[name]}\n" for name in signed_names)
    signed_headers = ";".join(signed_names)
    canonical_request = "\n".join([method.upper(), canonical_uri, canonical_query, canonical_headers,
                                   signed_headers, payload_sha256])
    scope = f"{amz_date[:8]}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()])
    key = _hmac(("AWS4" + secret).encode("utf-8"), amz_date[:8])
    for part in (region, service, "aws4_request"):
        key = _hmac(key, part)
    signature = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    out = dict(merged)
    out["authorization"] = (f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, "
                            f"SignedHeaders={signed_headers}, Signature={signature}")
    return Signed(out, canonical_request, string_to_sign, signature)


# --- Clients ---------------------------------------------------------------------------------


class ArchiveClient(Protocol):
    def exists(self, key: str) -> bool: ...

    def put(self, key: str, body: bytes, content_type: str, metadata: Mapping[str, str]) -> None: ...


def _s3_error_code(body: bytes) -> str:
    match = re.search(rb"<Code>([A-Za-z0-9.]{1,64})</Code>", body[:4096])
    return match.group(1).decode("ascii") if match else ""


class SigV4Client:
    """HEAD and PUT against an S3-compatible endpoint with path-style URLs. Stdlib only."""

    def __init__(self, config: ArchiveConfig, *, opener: Callable[..., Any] | None = None,
                 clock: Callable[[], datetime] | None = None, timeout: int = 60):
        self.config = config
        self.opener = opener
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.timeout = timeout

    def url(self, key: str) -> str:
        return f"{self.config.endpoint}/{quote(self.config.bucket, safe='')}/{quote(key, safe='/~')}"

    def _send(self, method: str, key: str, body: bytes | None, headers: Mapping[str, str]) -> int:
        from urllib.error import HTTPError, URLError
        from urllib.request import Request, urlopen

        url = self.url(key)
        signed = sign_v4(method, url, headers, hashlib.sha256(body or b"").hexdigest(),
                         key_id=self.config.key_id, secret=self.config.secret, region=self.config.region,
                         when=self.clock())
        request = Request(url, data=body, method=method, headers=signed.headers)
        opener = self.opener or urlopen
        try:
            with opener(request, timeout=self.timeout) as response:
                return int(getattr(response, "status", 200))
        except HTTPError as exc:
            if method == "HEAD" and exc.code == 404:
                return 404
            code = _s3_error_code(exc.read() if hasattr(exc, "read") else b"")
            hint = ""
            if exc.code in (401, 403):
                hint = ("; check ARCHIVE_S3_KEY_ID, ARCHIVE_S3_SECRET, ARCHIVE_S3_REGION and that the key may "
                        "read and write this bucket")
            raise IntegrationError(f"archive {method} failed with HTTP {exc.code}"
                                   f"{' ' + code if code else ''}{hint}") from None
        except URLError as exc:
            raise IntegrationError(f"archive endpoint {self.config.host} unreachable: {exc.reason}") from None

    def exists(self, key: str) -> bool:
        status = self._send("HEAD", key, None, {})
        if status == 404:
            return False
        if 200 <= status < 300:
            return True
        raise IntegrationError(f"archive HEAD returned HTTP {status}")

    def put(self, key: str, body: bytes, content_type: str, metadata: Mapping[str, str]) -> None:
        headers = {"content-type": content_type}
        headers.update({f"x-amz-meta-{name}": value for name, value in metadata.items()})
        status = self._send("PUT", key, body, headers)
        if not 200 <= status < 300:
            raise IntegrationError(f"archive PUT returned HTTP {status}")


class Boto3Client:
    """The same two calls through boto3, imported only when this client is built."""

    def __init__(self, s3: Any, bucket: str):
        self.s3 = s3
        self.bucket = bucket

    @classmethod
    def from_config(cls, config: ArchiveConfig) -> "Boto3Client":
        boto3 = importlib.import_module("boto3")
        botocore_config = importlib.import_module("botocore.config")
        options = {"signature_version": "s3v4", "s3": {"addressing_style": "path"}}
        try:
            # botocore 1.36+ adds checksum headers some S3-compatible stores reject.
            client_config = botocore_config.Config(request_checksum_calculation="when_required",
                                                   response_checksum_validation="when_required", **options)
        except TypeError:
            client_config = botocore_config.Config(**options)
        s3 = boto3.client("s3", endpoint_url=config.endpoint, region_name=config.region,
                          aws_access_key_id=config.key_id, aws_secret_access_key=config.secret,
                          config=client_config)
        return cls(s3, config.bucket)

    def exists(self, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception as exc:  # botocore.exceptions.ClientError, without importing botocore here
            response = getattr(exc, "response", None) or {}
            code = str((response.get("Error") or {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise IntegrationError(f"archive HEAD failed: {code or type(exc).__name__}") from None

    def put(self, key: str, body: bytes, content_type: str, metadata: Mapping[str, str]) -> None:
        try:
            self.s3.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType=content_type,
                               Metadata=dict(metadata))
        except Exception as exc:
            response = getattr(exc, "response", None) or {}
            code = str((response.get("Error") or {}).get("Code", ""))
            raise IntegrationError(f"archive PUT failed: {code or type(exc).__name__}") from None


def make_client(config: ArchiveConfig) -> ArchiveClient:
    try:
        importlib.import_module("boto3")
    except ImportError:
        return SigV4Client(config)
    return Boto3Client.from_config(config)


def client_from_env(environ: Mapping[str, str] | None = None) -> ArchiveClient:
    config = config_from_env(environ)
    if config is None:
        raise Disabled(SERVICE, REQUIRED)
    return make_client(config)


# --- Archiving -------------------------------------------------------------------------------


@dataclass(frozen=True)
class ArchiveResult:
    key: str
    sha256: str
    size: int
    uploaded: bool

    @property
    def status(self) -> str:
        return "uploaded" if self.uploaded else "already present, skipped"


def envelope_key(digest: str) -> str:
    return f"{ENVELOPE_PREFIX}{digest}.json"


def document_key(digest: str) -> str:
    return f"{DOCUMENT_PREFIX}{digest}"


def _store(client: ArchiveClient, key: str, body: bytes, digest: str, content_type: str,
           metadata: Mapping[str, str]) -> ArchiveResult:
    if client.exists(key):
        return ArchiveResult(key, digest, len(body), False)
    client.put(key, body, content_type, metadata)
    return ArchiveResult(key, digest, len(body), True)


def archive_envelope(envelope: Mapping[str, Any], *, client: ArchiveClient | None = None,
                     environ: Mapping[str, str] | None = None) -> ArchiveResult:
    """Store an envelope as canonical JSON under envelopes/<sha256>.json."""
    envelope = check_envelope(dict(envelope))
    body = canonical_json(envelope)
    digest = sha256_hex(body)
    metadata = {"schema": str(envelope["schema"]), "job": envelope["job"], "code-sha256": envelope["code_sha256"]}
    return _store(client or client_from_env(environ), envelope_key(digest), body, digest,
                  "application/json", metadata)


def archive_document(document: bytes | str | os.PathLike, *, content_type: str | None = None,
                     client: ArchiveClient | None = None,
                     environ: Mapping[str, str] | None = None) -> ArchiveResult:
    """Store a source document's exact bytes under documents/<sha256>."""
    if isinstance(document, (bytes, bytearray)):
        body = bytes(document)
    else:
        path = Path(document)
        try:
            body = path.read_bytes()
        except FileNotFoundError:
            raise IntegrationError(f"no such document: {path}") from None
        content_type = content_type or mimetypes.guess_type(path.name)[0]
    digest = sha256_hex(body)
    return _store(client or client_from_env(environ), document_key(digest), body, digest,
                  content_type or "application/octet-stream", {"sha256": digest})
