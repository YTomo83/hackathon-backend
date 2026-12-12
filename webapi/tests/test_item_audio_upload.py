import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from shutil import which
from subprocess import CompletedProcess, run
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from api.application.catalog import (
    AudioStorageUnavailable, BrowseCatalog, CatalogReadRepository, CatalogUnavailable, EditItemAudio,
    ItemAccessDenied, ItemAudioChange, ItemAudioRepository, ItemCommitUncertain, ItemDetail, ItemMediaStorage,
    ItemPublishRepository, PublishItem,
)
from api.domain.models import Category, User
from api.presentation.catalog import router
from api.presentation.item_audio import MAX_ITEM_AUDIO_BYTES
from api.presentation.item_images import MAX_ITEM_IMAGE_BYTES


class ItemAudioUploadTests(unittest.TestCase):
    def setUp(self):
        self.item_data = {
            "title": "ギター", "category_id": 1, "description": "試奏用", "price": 5000,
            "item_condition": "good", "ship_from_prefecture_code": 13, "shipping_days_max": 2,
            "shipping_fee_payer": "seller", "shipping_method": "parcel",
        }
        self.user = User(firebase_uid="seller")
        self.other_user = User(firebase_uid="buyer")
        self.items = {}
        self.audio_keys = {}
        read_repository = AsyncMock(spec=CatalogReadRepository)
        read_repository.find_item.side_effect = self.items.get
        self.publish_repository = AsyncMock(spec=ItemPublishRepository)
        self.publish_repository.category_exists.return_value = True
        self.publish_repository.insert_item.side_effect = self.insert_item
        self.audio_repository = AsyncMock(spec=ItemAudioRepository)
        self.audio_repository.require_owner.side_effect = self.require_owner
        self.audio_repository.set_item_audio.side_effect = self.set_item_audio
        self.storage = AsyncMock(spec=ItemMediaStorage)
        app = FastAPI()
        app.state.register_user = AsyncMock()
        app.state.register_user.execute.side_effect = {"seller": self.user, "buyer": self.other_user}.__getitem__
        app.state.browse_catalog = BrowseCatalog(read_repository)
        app.state.publish_item = PublishItem(self.publish_repository, self.storage)
        app.state.edit_item_audio = EditItemAudio(self.audio_repository, self.storage)
        app.include_router(router)
        self.client = TestClient(app, headers={"Authorization": "Bearer seller"})
        self.addCleanup(self.client.close)

        with Image.new("RGB", (8, 8)) as image, BytesIO() as buffer:
            image.save(buffer, "PNG")
            self.photo = buffer.getvalue()

    @staticmethod
    def object_url(key):
        return f"https://storage.googleapis.com/test-media/{key}" if key else None

    def insert_item(self, item, image_keys=(), *, audio_key=None):
        image_urls = tuple(self.object_url(key) for key in image_keys)
        detail = ItemDetail(
            replace(item, created_at=datetime.now(UTC)), Category(1, "guitars", "ギター"),
            image_urls=image_urls, audio_url=self.object_url(audio_key),
        )
        self.items[item.id] = detail
        self.audio_keys[item.id] = audio_key
        return detail

    def require_owner(self, item_id, seller_id):
        if self.items[item_id].item.seller_id != seller_id:
            raise ItemAccessDenied

    def set_item_audio(self, item_id, seller_id, key):
        self.require_owner(item_id, seller_id)
        previous_key = self.audio_keys[item_id]
        self.audio_keys[item_id] = key
        self.items[item_id] = replace(self.items[item_id], audio_url=self.object_url(key))
        return ItemAudioChange(previous_key, self.object_url(key))

    def post_form(self, files):
        return self.client.post("/items", data={"item": json.dumps(self.item_data)}, files=files)

    @staticmethod
    def probe_result(format_name, codec, *extra_streams):
        output = {
            "format": {"format_name": format_name},
            "streams": [
                {"codec_type": "audio", "codec_name": codec, "nb_read_packets": "42"},
                *extra_streams,
            ],
        }
        return CompletedProcess(["ffprobe"], 0, json.dumps(output).encode(), b"")

    def test_json_and_photo_only_still_publish_without_probing(self):
        with patch("api.presentation.item_audio.subprocess.run") as probe:
            response = self.client.post("/items", json=self.item_data)
            self.assertEqual(response.status_code, 201)
            self.assertIsNone(response.json()["audio_url"])
            photos = [("images", ("photo.png", self.photo, "image/png"))] * 3
            self.assertEqual(self.post_form(photos).status_code, 201)

        probe.assert_not_called()
        self.assertEqual(self.publish_repository.insert_item.await_count, 2)

    def test_mp3_and_m4a_publish_with_public_url(self):
        max_photo = self.photo.ljust(MAX_ITEM_IMAGE_BYTES, b"\0")
        photos = [("images", ("photo.png", max_photo, "image/png"))] * 3
        for filename, uploads, result in (
            ("recording.mp3", [], self.probe_result("mp3", "mp3")),
            ("recording.m4a", photos, self.probe_result("mov,mp4,m4a,3gp,3g2,mj2", "aac")),
        ):
            with self.subTest(filename=filename), patch(
                "api.presentation.item_audio.subprocess.run", return_value=result
            ) as probe:
                audio = ("audio", (filename, b"a" * MAX_ITEM_AUDIO_BYTES, "application/octet-stream"))
                response = self.post_form([*uploads, audio])
                self.assertEqual(response.status_code, 201)
                item = response.json()
                key, stored_audio = self.storage.upload_audio.await_args.args
                self.assertEqual(len(stored_audio.data), MAX_ITEM_AUDIO_BYTES)
                self.assertEqual(stored_audio.content_type, "audio/mpeg" if not uploads else "audio/mp4")
                self.assertEqual(item["audio_url"], self.object_url(key))
                self.assertEqual(len(item["image_urls"]), len(uploads))
                detail = self.client.get(f"/items/{item['id']}", headers={"Authorization": ""})
                self.assertEqual(detail.json()["audio_url"], item["audio_url"])
                probe.assert_called_once()

    def test_rejects_video_and_invalid_audio_contents(self):
        video = self.probe_result("mov,mp4,m4a,3gp,3g2,mj2", "aac", {"codec_type": "video"})
        corrupt = CompletedProcess(["ffprobe"], 1, b"", b"Invalid data")
        for result in (video, corrupt):
            with self.subTest(result=result), patch("api.presentation.item_audio.subprocess.run", return_value=result):
                response = self.post_form([("audio", ("renamed.mp3", b"test", "audio/mpeg"))])
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["error"]["fields"][0]["field"], "audio")
        self.publish_repository.insert_item.assert_not_awaited()

    def test_rejects_duplicate_oversized_and_empty_audio_before_probing(self):
        audio = ("audio", ("recording.mp3", b"test", "audio/mpeg"))
        too_large = ("audio", ("large.mp3", b"a" * (MAX_ITEM_AUDIO_BYTES + 1), "audio/mpeg"))
        empty = ("audio", ("empty.mp3", b"", "audio/mpeg"))
        with patch("api.presentation.item_audio.subprocess.run") as probe:
            for uploads, status in (([audio, audio], 422), ([too_large], 413), ([empty], 422)):
                with self.subTest(status=status, uploads=len(uploads)):
                    response = self.post_form(uploads)
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.json()["error"]["fields"][0]["field"], "audio")
        probe.assert_not_called()
        self.publish_repository.insert_item.assert_not_awaited()

    @unittest.skipUnless(which("ffmpeg") and which("ffprobe"), "FFmpeg and ffprobe are required")
    def test_real_mp3_and_m4a_pass_validation(self):
        with TemporaryDirectory() as directory:
            for extension, codec in (("mp3", "libmp3lame"), ("m4a", "aac")):
                with self.subTest(extension=extension):
                    path = Path(directory) / f"recording.{extension}"
                    run(
                        [
                            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440",
                            "-t", "0.25", "-c:a", codec, str(path),
                        ],
                        capture_output=True, check=True, timeout=10,
                    )
                    response = self.post_form([("audio", (path.name, path.read_bytes(), "application/octet-stream"))])
                    self.assertEqual(response.status_code, 201)
                    self.assertTrue(response.json()["audio_url"].endswith(f".{extension}"))

    def test_four_photos_are_rejected_with_the_four_file_parser_limit(self):
        photos = [("images", ("photo.png", self.photo, "image/png"))] * 4
        response = self.post_form(photos)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["fields"][0]["field"], "images")
        self.publish_repository.insert_item.assert_not_awaited()

    def test_failed_audio_upload_cleans_up_attempted_audio_and_photos(self):
        self.storage.upload_audio.side_effect = AudioStorageUnavailable
        with patch("api.presentation.item_audio.subprocess.run", return_value=self.probe_result("mp3", "mp3")):
            response = self.post_form([
                ("images", ("photo.png", self.photo, "image/png")),
                ("audio", ("recording.mp3", b"music", "audio/mpeg")),
            ])

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "AUDIO_STORAGE_UNAVAILABLE")
        self.publish_repository.insert_item.assert_not_awaited()
        self.assertEqual(
            [call.args[0] for call in self.storage.delete.await_args_list],
            [self.storage.upload.await_args.args[0], self.storage.upload_audio.await_args.args[0]],
        )

    def test_owner_adds_replaces_and_deletes_existing_item_audio(self):
        item = self.client.post("/items", json=self.item_data).json()
        path = f"/items/{item['id']}/audio"
        files = {"audio": ("recording.mp3", b"music", "audio/mpeg")}
        with patch("api.presentation.item_audio.subprocess.run", return_value=self.probe_result("mp3", "mp3")) as probe:
            for token, status in (("", 401), ("Bearer buyer", 403)):
                with self.subTest(token=token):
                    self.assertEqual(self.client.put(path, files=files, headers={"Authorization": token}).status_code, status)
                    self.assertEqual(self.client.delete(path, headers={"Authorization": token}).status_code, status)
            probe.assert_not_called()

            added = self.client.put(path, files=files)
            self.assertEqual(added.status_code, 200)
            first_key = self.storage.upload_audio.await_args.args[0]
            self.assertEqual(added.json(), {"audio_url": self.object_url(first_key)})
            self.storage.delete.assert_not_awaited()

            replaced = self.client.put(path, files=files)
            self.assertEqual(replaced.status_code, 200)
            second_key = self.storage.upload_audio.await_args.args[0]
            self.assertNotEqual(first_key, second_key)
            self.assertEqual(replaced.json(), {"audio_url": self.object_url(second_key)})
            self.storage.delete.assert_awaited_once_with(first_key)

            removed = self.client.delete(path)
            self.assertEqual(removed.status_code, 200)
            self.assertEqual(removed.json(), {"audio_url": None})
            self.assertEqual(self.storage.delete.await_args.args[0], second_key)
            self.assertEqual(self.client.delete(path).json(), {"audio_url": None})
            self.assertEqual(self.storage.delete.await_count, 2)

    def test_replacement_failure_preserves_previous_audio(self):
        files = {"audio": ("recording.mp3", b"music", "audio/mpeg")}
        with patch("api.presentation.item_audio.subprocess.run", return_value=self.probe_result("mp3", "mp3")):
            item = self.post_form(list(files.items())).json()
            path = f"/items/{item['id']}/audio"

            self.audio_repository.set_item_audio.side_effect = CatalogUnavailable
            self.assertEqual(self.client.put(path, files=files).status_code, 503)
            discarded_key = self.storage.upload_audio.await_args.args[0]
            self.storage.delete.assert_awaited_once_with(discarded_key)

            self.audio_repository.set_item_audio.side_effect = ItemCommitUncertain
            uncertain = self.client.put(path, files=files)
            self.assertEqual(uncertain.json()["error"]["code"], "ITEM_AUDIO_UPDATE_UNCERTAIN")
            self.assertEqual(self.storage.delete.await_count, 1)

        self.assertEqual(self.client.get(f"/items/{item['id']}").json()["audio_url"], item["audio_url"])
