"""Files in S3-compatible object storage (ADR-015). Needs the extra `storage`.

python -m dtps_kit.storage BUCKET...     creates the buckets that do not exist
"""

import asyncio
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import SecretStr
from pydantic_settings import BaseSettings

from dtps_kit.context import forbid_open_transaction
from dtps_kit.settings import Settings


class StorageSettings(BaseSettings):
    model_config = Settings.model_config

    s3_endpoint: str = "http://storage:8333"
    # Where people reach the same storage. Part of the signature of a link
    s3_public_url: str = "http://localhost:8080"
    s3_access_key: str
    s3_secret_key: SecretStr


class StorageError(Exception):
    """The storage did not do what was asked. It is safe to try again."""


class Storage:
    def __init__(self, settings: StorageSettings) -> None:
        def client(url: str) -> Any:
            return boto3.client(
                "s3",
                endpoint_url=url,
                aws_access_key_id=settings.s3_access_key,
                aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
                region_name="us-east-1",
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                    retries={"max_attempts": 2},
                    connect_timeout=3,
                    read_timeout=20,
                ),
            )

        self._inside, self._outside = client(settings.s3_endpoint), client(settings.s3_public_url)

    async def _call(self, work: Callable[[], Any]) -> Any:
        forbid_open_transaction()
        try:
            return await asyncio.to_thread(work)
        except (BotoCoreError, ClientError) as error:
            raise StorageError(type(error).__name__) from error

    async def put(self, bucket: str, key: str, content: bytes, media_type: str, name: str | None = None) -> None:
        extra = {"ContentDisposition": f'attachment; filename="{name}"'} if name else {}
        await self._call(
            lambda: self._inside.put_object(Bucket=bucket, Key=key, Body=content, ContentType=media_type, **extra)
        )

    async def get(self, bucket: str, key: str) -> bytes:
        return bytes(await self._call(lambda: self._inside.get_object(Bucket=bucket, Key=key)["Body"].read()))

    async def keys(self, bucket: str, prefix: str = "") -> list[str]:
        def work() -> list[str]:
            pages = self._inside.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
            return sorted(item["Key"] for page in pages for item in page.get("Contents", []))

        return list(await self._call(work))

    async def delete(self, bucket: str, key: str) -> None:
        await self._call(lambda: self._inside.delete_object(Bucket=bucket, Key=key))

    def link(self, bucket: str, key: str, life: timedelta) -> str:
        """Anybody who has the link can load this one file until it expires. No request is needed to make it."""
        return str(
            self._outside.generate_presigned_url(
                "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=int(life.total_seconds())
            )
        )

    def create(self, bucket: str, attempts: int = 60) -> None:
        for attempt in range(1, attempts + 1):
            try:
                if bucket not in {b["Name"] for b in self._inside.list_buckets()["Buckets"]}:
                    self._inside.create_bucket(Bucket=bucket)
                return
            except BotoCoreError, ClientError:
                if attempt == attempts:
                    raise
                time.sleep(1)


if __name__ == "__main__":
    storage = Storage(StorageSettings())  # type: ignore[call-arg]
    for name in sys.argv[1:]:
        storage.create(name)
        print(f"bucket {name} exists")
