"""Object storage port: put, get, delete, public URL and presigned download.

Public material (Inputs, Media Archive) goes under ``PUBLIC_PREFIX``, which
the bucket serves publicly. Ground Truth goes under ``PRIVATE_PREFIX`` and
never gets a public URL.

Routes take the port with ``Depends(get_object_storage)``; tests override
that dependency with ``InMemoryObjectStorage``.
"""

import io
import mimetypes
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import BinaryIO, Callable, Dict, List, Optional, Protocol, Union
from urllib.parse import urlencode

PUBLIC_PREFIX = "evalai/public/"
PRIVATE_PREFIX = "evalai/private/"

Body = Union[bytes, BinaryIO]


class ObjectNotFound(KeyError):
    """No object is stored under the key."""


class PrivateObjectError(ValueError):
    """A public URL was asked for an object outside the public prefix."""


class ObjectTooLarge(ValueError):
    """A bounded private-object read exceeded its explicit limit."""


def public_key(*parts: str) -> str:
    return PUBLIC_PREFIX + "/".join(parts)


def private_key(*parts: str) -> str:
    return PRIVATE_PREFIX + "/".join(parts)


def _require_public(key: str) -> None:
    if not key.startswith(PUBLIC_PREFIX):
        raise PrivateObjectError(f"{key!r} is not under the public prefix {PUBLIC_PREFIX!r}")


class ObjectStorage(Protocol):
    def put(self, key: str, body: Body, content_type: Optional[str] = None) -> None: ...

    def get(self, key: str) -> bytes: ...

    def get_limited(self, key: str, *, max_bytes: int) -> bytes: ...

    def open(self, key: str) -> BinaryIO:
        """A seekable reader that fetches only the parts that are read, for
        one file out of a large zip."""

    def delete(self, key: str) -> None:
        """Remove the object; removing a missing object is not an error."""

    def public_url(self, key: str) -> str:
        """URL anyone can download a public object from. Raises
        ``PrivateObjectError`` for keys outside the public prefix."""

    def presigned_download_url(self, key: str, *, expires_in_seconds: int, file_name: str) -> str:
        """Short-lived URL anyone can download the object from, public or
        private, saved as ``file_name``."""


@dataclass(frozen=True)
class PresignedDownload:
    """A presigned download the in-memory fake handed out."""

    key: str
    expires_in_seconds: int
    file_name: str
    url: str


class InMemoryObjectStorage:
    """Fake for tests. ``objects`` maps each key to its bytes;
    ``presigned_downloads`` records every presigned download URL handed out."""

    base_url = "https://storage.test"

    def __init__(self) -> None:
        self.objects: Dict[str, bytes] = {}
        self.content_types: Dict[str, Optional[str]] = {}
        self.presigned_downloads: List[PresignedDownload] = []

    def put(self, key: str, body: Body, content_type: Optional[str] = None) -> None:
        self.objects[key] = body if isinstance(body, bytes) else body.read()
        self.content_types[key] = content_type

    def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError:
            raise ObjectNotFound(key) from None

    def get_limited(self, key: str, *, max_bytes: int) -> bytes:
        content = self.get(key)
        if len(content) > max_bytes:
            raise ObjectTooLarge("The object exceeds the configured size limit.")
        return content

    def open(self, key: str) -> BinaryIO:
        return io.BytesIO(self.get(key))

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.content_types.pop(key, None)

    def public_url(self, key: str) -> str:
        _require_public(key)
        return f"{self.base_url}/{key}"

    def presigned_download_url(self, key: str, *, expires_in_seconds: int, file_name: str) -> str:
        query = urlencode(
            {"signature": len(self.presigned_downloads), "expires": expires_in_seconds, "filename": file_name}
        )
        url = f"{self.base_url}/{key}?{query}"
        self.presigned_downloads.append(PresignedDownload(key, expires_in_seconds, file_name, url))
        return url


class _KeptOpen:
    """The caller's file without its ``close``: boto3 closes what it uploads,
    and callers read the file again (a Media Archive also goes into the
    Dataset)."""

    def __init__(self, file: BinaryIO) -> None:
        self._file = file

    def __getattr__(self, name):
        return getattr(self._file, name)

    def close(self) -> None:
        pass


class _S3Reader(io.RawIOBase):
    def __init__(self, client, bucket: str, key: str) -> None:
        self._client, self._where, self._place = client, {"Bucket": bucket, "Key": key}, 0
        try:
            self._size = client.head_object(**self._where)["ContentLength"]
        except client.exceptions.ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                raise ObjectNotFound(key) from None
            raise

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._place

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self._place = max(0, offset + {io.SEEK_SET: 0, io.SEEK_CUR: self._place, io.SEEK_END: self._size}[whence])
        return self._place

    def readinto(self, buffer) -> int:
        end = min(self._place + len(buffer), self._size)
        if end <= self._place:
            return 0
        body = self._client.get_object(**self._where, Range=f"bytes={self._place}-{end - 1}")["Body"]
        try:
            content = body.read()
        finally:
            body.close()
        buffer[: len(content)] = content
        self._place += len(content)
        return len(content)


class S3ObjectStorage:
    """S3 implementation, configured from the same environment variables as
    the existing upload code (``AWS_ACCESS_KEY_ID``, ``AWS_SECRET_ACCESS_KEY``,
    ``AWS_REGION``, ``S3_BUCKET_NAME``, optional ``CLOUDFRONT_DOMAIN``).

    The bucket policy must grant public read on ``PUBLIC_PREFIX`` only, as
    ``CRUD.s3_utils.get_s3_bucket_policy_json`` and
    ``scripts/configure_s3_public_access.sh`` do.
    """

    def __init__(self, bucket: str, client=None) -> None:
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
                aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
                region_name=os.getenv("AWS_REGION"),
                # S3 rejects presigned URLs signed any other way. A presigned
                # URL names AWS_REGION, so it must be the bucket's region.
                config=Config(signature_version="s3v4"),
            )
        self.bucket = bucket
        self.client = client

    def put(self, key: str, body: Body, content_type: Optional[str] = None) -> None:
        fileobj = io.BytesIO(body) if isinstance(body, bytes) else _KeptOpen(body)
        content_type = content_type or mimetypes.guess_type(key)[0] or "application/octet-stream"
        # upload_fileobj switches to multipart upload for large bodies.
        self.client.upload_fileobj(
            fileobj,
            self.bucket,
            key,
            ExtraArgs={"ContentType": content_type, "ContentDisposition": "inline"},
        )

    def get(self, key: str) -> bytes:
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except self.client.exceptions.NoSuchKey:
            raise ObjectNotFound(key) from None
        return response["Body"].read()

    def get_limited(self, key: str, *, max_bytes: int) -> bytes:
        if max_bytes < 1:
            raise ValueError("The object read limit must be positive.")
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except self.client.exceptions.NoSuchKey:
            raise ObjectNotFound(key) from None
        body = response["Body"]
        try:
            if response.get("ContentLength", 0) > max_bytes:
                raise ObjectTooLarge("The object exceeds the configured size limit.")
            content = body.read(max_bytes + 1)
            if len(content) > max_bytes:
                raise ObjectTooLarge("The object exceeds the configured size limit.")
            return content
        finally:
            body.close()

    def open(self, key: str) -> BinaryIO:
        return io.BufferedReader(_S3Reader(self.client, self.bucket, key), 512 * 1024)

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def public_url(self, key: str) -> str:
        from CRUD.s3_utils import generate_public_s3_url

        _require_public(key)
        return generate_public_s3_url(key)

    def presigned_download_url(self, key: str, *, expires_in_seconds: int, file_name: str) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentDisposition": f'attachment; filename="{file_name}"',
            },
            ExpiresIn=expires_in_seconds,
        )


@lru_cache()
def _s3_object_storage() -> S3ObjectStorage:
    bucket = os.getenv("S3_BUCKET_NAME")
    if not bucket:
        raise RuntimeError("S3_BUCKET_NAME is not set")
    return S3ObjectStorage(bucket)


def get_object_storage() -> ObjectStorage:
    """FastAPI dependency for the object storage port."""
    return _s3_object_storage()


def get_object_storage_lazily() -> Callable[[], ObjectStorage]:
    """FastAPI dependency for routes that need object storage only
    sometimes: it returns ``get_object_storage`` uncalled, so the route
    works without S3 configured until it actually stores something."""
    return get_object_storage
