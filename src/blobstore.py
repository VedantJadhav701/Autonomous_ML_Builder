"""
Durable object storage for model artifacts and queued uploads (S3 API).

Works with anything that speaks S3: Supabase Storage (S3 endpoint), Cloudflare R2, AWS S3,
MinIO. Path-style addressing is used so custom endpoints behave the same everywhere.

Local disk stays the working cache; this is the system of record. Keys are always built by
`Store` from hashed/validated ids, never from user input.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from src.monitoring.logger import get_logger

logger = get_logger(__name__)


class BlobStore:
    def __init__(self, bucket: str, prefix: str = "", endpoint_url: Optional[str] = None,
                 access_key_id: Optional[str] = None, secret_access_key: Optional[str] = None,
                 region: Optional[str] = None, client=None):
        if client is None:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as e:  # pragma: no cover
                raise RuntimeError("S3_BUCKET is set but boto3 is not installed. Run: pip install boto3") from e
            client = boto3.client(
                "s3", endpoint_url=endpoint_url or None, aws_access_key_id=access_key_id or None,
                aws_secret_access_key=secret_access_key or None, region_name=region or "us-east-1",
                config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 5, "mode": "standard"},
                              connect_timeout=10, read_timeout=60),
            )
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self._s3 = client

    @classmethod
    def from_env(cls) -> Optional["BlobStore"]:
        bucket = os.getenv("S3_BUCKET", "").strip()
        if not bucket:
            return None
        return cls(bucket=bucket, prefix=os.getenv("S3_PREFIX", ""), endpoint_url=os.getenv("S3_ENDPOINT_URL"),
                   access_key_id=os.getenv("S3_ACCESS_KEY_ID"), secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY"),
                   region=os.getenv("S3_REGION"))

    def _k(self, key: str) -> str:
        key = key.lstrip("/")
        return f"{self.prefix}/{key}" if self.prefix else key

    # ── single objects ───────────────────────────────────────────────────────
    def put_file(self, key: str, path: Path) -> None:
        self._s3.upload_file(str(path), self.bucket, self._k(key))

    def put_bytes(self, key: str, data: bytes) -> None:
        self._s3.put_object(Bucket=self.bucket, Key=self._k(key), Body=data)

    def get_bytes(self, key: str) -> Optional[bytes]:
        try:
            return self._s3.get_object(Bucket=self.bucket, Key=self._k(key))["Body"].read()
        except self._s3.exceptions.NoSuchKey:
            return None

    def get_file(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._s3.download_file(self.bucket, self._k(key), str(path))

    def exists(self, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=self.bucket, Key=self._k(key))
            return True
        except Exception as e:
            code = getattr(e, "response", {}).get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def delete(self, key: str) -> None:
        self._s3.delete_object(Bucket=self.bucket, Key=self._k(key))

    # ── prefixes ─────────────────────────────────────────────────────────────
    def list_keys(self, prefix: str) -> List[str]:
        """Keys under `prefix`, returned relative to the configured bucket prefix."""
        strip = f"{self.prefix}/" if self.prefix else ""
        out: List[str] = []
        token = None
        while True:
            kw = {"Bucket": self.bucket, "Prefix": self._k(prefix)}
            if token:
                kw["ContinuationToken"] = token
            page = self._s3.list_objects_v2(**kw)
            out.extend(o["Key"][len(strip):] for o in page.get("Contents", []))
            if not page.get("IsTruncated"):
                return out
            token = page["NextContinuationToken"]

    def delete_prefix(self, prefix: str) -> int:
        keys = self.list_keys(prefix)
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            self._s3.delete_objects(Bucket=self.bucket,
                                    Delete={"Objects": [{"Key": self._k(k)} for k in chunk], "Quiet": True})
        if keys:
            logger.info(f"Deleted {len(keys)} object(s) under {prefix}")
        return len(keys)
