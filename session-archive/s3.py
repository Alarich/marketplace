"""Small stdlib S3-compatible client for session-archive."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import http.client
import os
import random
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator


MAX_SINGLE_PART = 5 * 1024 * 1024 * 1024
THROTTLE_STATUSES = {429, 503}
THROTTLE_RETRIES = 4
MAX_THROTTLE_WAIT = 30.0
DEFAULT_ENV_NAMES = {
    "endpoint_url": "AI_ARCHIVE_S3_ENDPOINT_URL",
    "bucket": "AI_ARCHIVE_S3_BUCKET",
    "access_key": "AI_ARCHIVE_S3_ACCESS_KEY_ID",
    "secret_key": "AI_ARCHIVE_S3_SECRET_ACCESS_KEY",
    "region": "AI_ARCHIVE_S3_REGION",
}


class S3Error(Exception):
    """S3 operation failed."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class EnvError:
    """S3 env is unusable; S3 legs are skipped (never the local mirror)."""

    def message(self) -> str:  # pragma: no cover - overridden
        raise NotImplementedError


@dataclass(frozen=True)
class MissingEnvError(EnvError):
    missing: list[str]

    def message(self) -> str:
        return f"missing S3 env vars: {', '.join(self.missing)}"


@dataclass(frozen=True)
class InvalidEnvError(EnvError):
    """An env var is set but unusable. Names the variable, never its value."""

    name: str
    reason: str

    def message(self) -> str:
        return f"invalid S3 env var {self.name}: {self.reason}"


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class S3Client:
    endpoint_url: str
    bucket: str
    access_key: str
    secret_key: str
    region: str = "us-east-1"
    # Methods that ran out of retries, so an outage costs one round of waiting
    # instead of one per object. The next success allows waiting again.
    _exhausted: set[str] = field(
        default_factory=set, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        endpoint = self.endpoint_url.strip()
        if "://" not in endpoint:
            endpoint = f"https://{endpoint}"
        parsed = urllib.parse.urlsplit(endpoint)
        endpoint = endpoint.rstrip("/")
        if parsed.scheme != "https":
            raise S3Error("S3 endpoint_url must use https")
        if not parsed.hostname:
            raise S3Error("S3 endpoint_url has no host")
        try:
            parsed.port
        except ValueError as exc:
            raise S3Error("S3 endpoint_url has an invalid port") from exc
        object.__setattr__(self, "endpoint_url", endpoint)

    def head_object(self, bucket: str, key: str) -> dict[str, str] | None:
        try:
            body, headers = self._request("HEAD", bucket, key)
            body.close()
        except S3Error as exc:
            if exc.status == 404:
                return None
            raise
        return headers

    def put_object(
        self, bucket: str, key: str, body_path: Path, metadata: dict[str, str]
    ) -> None:
        size = body_path.stat().st_size
        if size > MAX_SINGLE_PART:
            raise S3Error(f"PUT {key}: file exceeds 5 GiB single-part ceiling")
        body_sha256 = _sha256_file(body_path)
        headers = {"Content-Length": str(size), "x-amz-content-sha256": body_sha256}
        for name, value in metadata.items():
            headers[f"x-amz-meta-{name.lower()}"] = str(value)
        with body_path.open("rb") as body:
            response, _headers = self._request(
                "PUT", bucket, key, headers=headers, body=body, body_sha256=body_sha256
            )
            response.close()

    def get_object(self, bucket: str, key: str, dest_path: Path) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{dest_path.name}.tmp.", dir=dest_path.parent
        )
        tmp_path = Path(tmp_name)
        try:
            body, headers = self._request("GET", bucket, key)
            with body, os.fdopen(fd, "wb") as out:
                fd = -1
                for chunk in _response_chunks(body, f"GET {key}"):
                    out.write(chunk)
                if "content-length" in headers:
                    try:
                        expected_length = int(headers["content-length"])
                    except ValueError as exc:
                        raise S3Error(f"GET {key}: invalid Content-Length") from exc
                    if out.tell() != expected_length:
                        raise S3Error(f"GET {key}: incomplete response body")
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp_path, dest_path)
        except Exception:
            if fd >= 0:
                os.close(fd)
            tmp_path.unlink(missing_ok=True)
            raise

    def list_objects_v2(self, bucket: str, prefix: str) -> Iterator[dict[str, str]]:
        token: str | None = None
        marker: str | None = None  # V1 fallback for providers that ignore list-type=2
        seen_tokens: set[str] = set()
        seen_markers: set[str] = set()
        while True:
            query: dict[str, str] = {"list-type": "2", "prefix": prefix}
            if token:
                query["continuation-token"] = token
            elif marker:
                # Don't send list-type=2 when forced into V1 fallback — some
                # providers reject the combination.
                query = {"prefix": prefix, "marker": marker}
            body, _headers = self._request("GET", bucket, "", query=query)
            with body:
                data = b"".join(_response_chunks(body, "LIST"))
            try:
                root = ET.fromstring(data)
            except ET.ParseError as exc:
                raise S3Error("LIST response was not valid XML") from exc
            ns = _xml_namespace(root.tag)
            if root.tag != f"{ns}ListBucketResult":
                raise S3Error("LIST response did not contain a bucket listing")
            last_key: str | None = None
            for item in root.findall(f"{ns}Contents"):
                key = item.findtext(f"{ns}Key") or ""
                size = item.findtext(f"{ns}Size") or "0"
                last_key = key
                yield {
                    "key": key,
                    "size": size,
                    "etag": item.findtext(f"{ns}ETag") or "",
                    "last_modified": item.findtext(f"{ns}LastModified") or "",
                }
            truncated = (root.findtext(f"{ns}IsTruncated") or "false").lower() == "true"
            if not truncated:
                return
            token = root.findtext(f"{ns}NextContinuationToken")
            if token:
                if token in seen_tokens:
                    raise S3Error(
                        "LIST pagination stalled: repeated continuation token"
                    )
                seen_tokens.add(token)
                continue
            # V1-only providers: read NextMarker, or fall back to last key.
            next_marker = root.findtext(f"{ns}NextMarker") or last_key
            if not next_marker:
                raise S3Error(
                    "LIST truncated with no continuation token, no NextMarker, and no keys"
                )
            if next_marker in seen_markers:
                raise S3Error(
                    f"LIST pagination stalled: marker {marker!r} did not advance"
                )
            seen_markers.add(next_marker)
            marker = next_marker

    def wait_for_retry(self, method: str, exc: S3Error, attempt: int) -> bool:
        """Back off after a throttled request; False when it is time to give up."""
        if exc.status not in THROTTLE_STATUSES or method in self._exhausted:
            return False
        if attempt >= THROTTLE_RETRIES or (exc.retry_after or 0) > MAX_THROTTLE_WAIT:
            self._exhausted.add(method)
            return False
        delay = random.uniform(0.5, 1.0) * 2**attempt
        time.sleep(max(delay, exc.retry_after or 0))
        return True

    def _request(self, method: str, bucket: str, key: str, **kwargs):
        attempt = 0
        while True:
            try:
                response = self._send(method, bucket, key, **kwargs)
            except S3Error as exc:
                # A PUT is unconditional, so only the caller, which can check
                # the object again first, may repeat it.
                if method == "PUT" or not self.wait_for_retry(method, exc, attempt):
                    raise
                attempt += 1
            else:
                self._exhausted.discard(method)
                return response

    def _send(
        self,
        method: str,
        bucket: str,
        key: str,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body=None,
        body_sha256: str | None = None,
    ):
        path = f"/{_quote_path_part(bucket)}"
        if key:
            path += f"/{_quote_key(key)}"
        query_string = _canonical_query(query or {})
        parsed = urllib.parse.urlsplit(self.endpoint_url)
        host = parsed.netloc
        base_path = parsed.path.rstrip("/")
        request_path = f"{base_path}{path}" if base_path else path
        url = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, request_path, query_string, "")
        )

        signed_headers = dict(headers or {})
        signed_headers.setdefault("Host", host)
        signed_headers.setdefault(
            "x-amz-content-sha256", body_sha256 or hashlib.sha256(b"").hexdigest()
        )
        auth_headers = _sign(
            method=method,
            path=request_path,
            query=query_string,
            headers=signed_headers,
            body_sha256=signed_headers["x-amz-content-sha256"],
            region=self.region,
            access_key=self.access_key,
            secret_key=self.secret_key,
        )
        signed_headers.update(auth_headers)
        request = urllib.request.Request(
            url, data=body, headers=signed_headers, method=method
        )
        try:
            opener = urllib.request.build_opener(_RejectRedirects())
            response = opener.open(request, timeout=60)
        except urllib.error.HTTPError as exc:
            raise S3Error(
                f"{method} {key or bucket}: HTTP {exc.code} {exc.reason}",
                exc.code,
                _retry_after(exc.headers),
            ) from exc
        except http.client.HTTPException as exc:
            raise S3Error(f"{method} {key or bucket}: invalid HTTP response") from exc
        except OSError as exc:  # URLError, or a bare timeout or reset
            reason = getattr(exc, "reason", exc)
            raise S3Error(f"{method} {key or bucket}: {reason}") from exc
        return response, {k.lower(): v for k, v in response.headers.items()}


def _response_chunks(body, label: str) -> Iterator[bytes]:
    """Read a response, so that network errors differ from local disk errors."""
    while True:
        try:
            chunk = body.read(1024 * 1024)
        except (OSError, http.client.HTTPException) as exc:
            raise S3Error(f"{label}: incomplete response body: {exc}") from exc
        if not chunk:
            return
        yield chunk


def _retry_after(headers) -> float | None:
    raw = (headers.get("Retry-After") or "").strip() if headers else ""
    return float(raw) if raw.isascii() and raw.isdigit() else None


def _sign(
    method: str,
    path: str,
    query: str,
    headers: dict[str, str],
    body_sha256: str,
    region: str,
    access_key: str,
    secret_key: str,
    service: str = "s3",
) -> dict[str, str]:
    now = dt.datetime.now(dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    headers = {k.lower(): " ".join(str(v).strip().split()) for k, v in headers.items()}
    headers["x-amz-date"] = amz_date
    signed_header_names = sorted(headers)
    canonical_headers = "".join(
        f"{name}:{headers[name]}\n" for name in signed_header_names
    )
    signed_headers = ";".join(signed_header_names)
    canonical_request = "\n".join(
        [method, path, query, canonical_headers, signed_headers, body_sha256]
    )
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )
    signing_key = _signature_key(secret_key, date_stamp, region, service)
    signature = hmac.new(
        signing_key, string_to_sign.encode(), hashlib.sha256
    ).hexdigest()
    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return {"Authorization": authorization, "x-amz-date": amz_date}


def client_from_env(
    env_names: dict[str, str] | None = None,
) -> S3Client | EnvError:
    names = env_names or DEFAULT_ENV_NAMES
    required = ["endpoint_url", "bucket", "access_key", "secret_key"]
    # A file with Windows line endings leaves a carriage return on each value.
    values = {
        key: os.environ.get(names.get(key, default), "").strip()
        for key, default in DEFAULT_ENV_NAMES.items()
    }
    missing = [names[key] for key in required if not values[key]]
    if missing:
        return MissingEnvError(missing)
    for key in ("access_key", "region"):  # sent in a request header
        if not (values[key].isascii() and values[key].isprintable()):
            name = names.get(key, DEFAULT_ENV_NAMES[key])
            return InvalidEnvError(name, "contains invalid characters")
    try:
        return S3Client(
            endpoint_url=values["endpoint_url"],
            bucket=values["bucket"],
            access_key=values["access_key"],
            secret_key=values["secret_key"],
            region=values["region"] or "us-east-1",
        )
    except (S3Error, ValueError) as exc:
        return InvalidEnvError(names["endpoint_url"], _endpoint_reason(exc))


def _endpoint_reason(exc: Exception) -> str:
    # urlparse ValueErrors can echo the URL; keep only S3Client's own wording.
    if isinstance(exc, S3Error):
        return str(exc)
    return "S3 endpoint_url is not a valid URL"


def _signature_key(
    secret_key: str, date_stamp: str, region: str, service: str
) -> bytes:
    key = f"AWS4{secret_key}".encode()
    key = hmac.new(key, date_stamp.encode(), hashlib.sha256).digest()
    key = hmac.new(key, region.encode(), hashlib.sha256).digest()
    key = hmac.new(key, service.encode(), hashlib.sha256).digest()
    return hmac.new(key, b"aws4_request", hashlib.sha256).digest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_query(query: dict[str, str]) -> str:
    return "&".join(
        f"{urllib.parse.quote(str(k), safe='-_.~')}={urllib.parse.quote(str(v), safe='-_.~')}"
        for k, v in sorted(query.items())
    )


def _quote_path_part(value: str) -> str:
    return urllib.parse.quote(value, safe="-_.~")


def _quote_key(key: str) -> str:
    return "/".join(_quote_path_part(part) for part in key.split("/"))


def _xml_namespace(tag: str) -> str:
    if tag.startswith("{"):
        return tag[: tag.index("}") + 1]
    return ""
