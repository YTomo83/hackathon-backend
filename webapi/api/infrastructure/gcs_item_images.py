"""商品写真と演奏音源をCloud Storageに保存するアダプター。"""

import logging
from urllib.parse import quote

from google.api_core.exceptions import GoogleAPIError, NotFound
from google.auth.exceptions import GoogleAuthError
from google.cloud import storage
from google.cloud.storage.exceptions import DataCorruption
from requests.exceptions import RequestException
from starlette.concurrency import run_in_threadpool

from ..application.catalog import AudioStorageUnavailable, ImageStorageUnavailable, ItemAudio, ItemStorageUnavailable


logger = logging.getLogger(__name__)
STORAGE_TIMEOUT = (3, 10)
STORAGE_ERRORS = (DataCorruption, GoogleAPIError, GoogleAuthError, RequestException)


def public_item_object_url(bucket_name: str, object_key: str | None) -> str | None:
    if not bucket_name or not object_key:
        return None
    return f"https://storage.googleapis.com/{quote(bucket_name, safe='')}/{quote(object_key)}"


public_item_image_url = public_item_object_url


class GCSItemImageStorage:
    def __init__(self, bucket_name: str):
        self.client = storage.Client()
        self.bucket = self.client.bucket(bucket_name)

    def close(self) -> None:
        self.client.close()

    async def upload(self, object_key: str, data: bytes) -> None:
        try:
            await self._upload(object_key, data, "image/webp")
        except STORAGE_ERRORS as error:
            logger.warning("Item image upload unavailable: object_key=%s error=%s", object_key, type(error).__name__)
            raise ImageStorageUnavailable from error

    async def upload_audio(self, object_key: str, audio: ItemAudio) -> None:
        try:
            await self._upload(object_key, audio.data, audio.content_type, cache_control="no-store")
        except STORAGE_ERRORS as error:
            logger.warning("Item audio upload unavailable: object_key=%s error=%s", object_key, type(error).__name__)
            raise AudioStorageUnavailable from error

    async def _upload(
        self, object_key: str, data: bytes, content_type: str, *, cache_control: str | None = None
    ) -> None:
        blob = self.bucket.blob(object_key)
        blob.cache_control = cache_control
        await run_in_threadpool(
            blob.upload_from_string, data, content_type=content_type,
            if_generation_match=0, timeout=STORAGE_TIMEOUT, retry=None,
        )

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
            raise ItemStorageUnavailable from error
