"""出品画像をCloud Storageに保存するアダプター。"""

import logging
from urllib.parse import quote

from google.api_core.exceptions import GoogleAPIError, NotFound
from google.auth.exceptions import GoogleAuthError
from google.cloud import storage
from google.cloud.storage.exceptions import DataCorruption
from requests.exceptions import RequestException
from starlette.concurrency import run_in_threadpool

from ..application.catalog import ImageStorageUnavailable


logger = logging.getLogger(__name__)
STORAGE_TIMEOUT = (3, 10)
STORAGE_ERRORS = (DataCorruption, GoogleAPIError, GoogleAuthError, RequestException)


def public_item_image_url(bucket_name: str, object_key: str | None) -> str | None:
    if not bucket_name or not object_key:
        return None
    return f"https://storage.googleapis.com/{quote(bucket_name, safe='')}/{quote(object_key)}"


class GCSItemImageStorage:
    def __init__(self, bucket_name: str):
        self.client = storage.Client()
        self.bucket = self.client.bucket(bucket_name)

    def close(self) -> None:
        self.client.close()

    async def upload(self, object_key: str, data: bytes) -> None:
        blob = self.bucket.blob(object_key)
        try:
            await run_in_threadpool(
                blob.upload_from_string, data, content_type="image/webp",
                if_generation_match=0, timeout=STORAGE_TIMEOUT, retry=None,
            )
        except STORAGE_ERRORS as error:
            logger.warning("Item image upload unavailable: object_key=%s error=%s", object_key, type(error).__name__)
            raise ImageStorageUnavailable from error

    async def delete(self, object_key: str) -> None:
        blob = self.bucket.blob(object_key)
        try:
            await run_in_threadpool(blob.reload, timeout=STORAGE_TIMEOUT, retry=None)
            await run_in_threadpool(
                blob.delete, if_generation_match=blob.generation, timeout=STORAGE_TIMEOUT, retry=None,
            )
        except NotFound:
            return
        except STORAGE_ERRORS as error:
            raise ImageStorageUnavailable from error
