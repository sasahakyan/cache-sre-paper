"""Read and write text/bytes at a local path or a gs:// URI."""

from __future__ import annotations

import os
from pathlib import Path


def _split(uri: str) -> tuple[str, str]:
    bucket, _, blob = uri[len("gs://"):].partition("/")
    return bucket, blob


def _client():
    from google.cloud import storage

    # On a workstation without ADC: GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token)
    token = os.environ.get("GOOGLE_OAUTH_ACCESS_TOKEN")
    if token:
        from google.oauth2.credentials import Credentials

        return storage.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "unused"), credentials=Credentials(token))
    return storage.Client()


def write_bytes(uri: str, data: bytes) -> None:
    if uri.startswith("gs://"):
        bucket, blob = _split(uri)
        _client().bucket(bucket).blob(blob).upload_from_string(data)
    else:
        Path(uri).parent.mkdir(parents=True, exist_ok=True)
        Path(uri).write_bytes(data)


def write_text(uri: str, text: str) -> None:
    write_bytes(uri, text.encode())


def read_bytes(uri: str) -> bytes:
    if uri.startswith("gs://"):
        bucket, blob = _split(uri)
        return _client().bucket(bucket).blob(blob).download_as_bytes()
    return Path(uri).read_bytes()


def read_text(uri: str) -> str:
    return read_bytes(uri).decode()


def list_files(prefix: str) -> list[str]:
    if prefix.startswith("gs://"):
        bucket, blob = _split(prefix.rstrip("/") + "/")
        return [f"gs://{bucket}/{b.name}" for b in _client().list_blobs(bucket, prefix=blob)]
    return [str(p) for p in Path(prefix).iterdir()] if os.path.isdir(prefix) else []


def local_copy(uri: str, cache_dir: str = "/tmp/cachelab") -> str:
    """Path of a local copy of `uri`, downloading gs:// objects once."""
    if not uri.startswith("gs://"):
        return uri
    dst = Path(cache_dir) / uri[len("gs://"):]
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        bucket, blob = _split(uri)
        _client().bucket(bucket).blob(blob).download_to_filename(str(dst))
    return str(dst)
