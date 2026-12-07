"""出品時に受け取った演奏音源の形式を検証する。"""

import json
import logging
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from ..application.catalog import ItemAudio


MAX_ITEM_AUDIO_MIB = 10
MAX_ITEM_AUDIO_BYTES = MAX_ITEM_AUDIO_MIB * 1024 * 1024
INVALID_AUDIO_MESSAGE = "有効なMP3またはM4A（AAC）の音声ファイルを選んでください。"

logger = logging.getLogger(__name__)


class InvalidItemAudio(Exception):
    pass


class AudioValidationUnavailable(Exception):
    pass


def validate_item_audio(data: bytes) -> ItemAudio:
    if not data:
        raise InvalidItemAudio(INVALID_AUDIO_MESSAGE)

    try:
        # M4Aはファイル末尾にメタデータを持つことがあるため、シーク可能なファイルにする。
        with TemporaryDirectory(prefix="item-audio-") as directory:
            path = Path(directory) / "audio"
            path.write_bytes(data)
            result = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-protocol_whitelist", "file",
                    "-format_whitelist", "mp3,mov",
                    "-enable_drefs", "0",
                    "-count_packets",
                    "-show_entries", "format=format_name:stream=codec_type,codec_name,nb_read_packets"
                    ":stream_disposition=attached_pic",
                    "-of", "json", "-i", str(path),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
                check=False,
            )
    except subprocess.TimeoutExpired as error:
        raise InvalidItemAudio("音源の確認に時間がかかりすぎました。別の音声ファイルを選んでください。") from error
    except OSError as error:
        logger.warning("Item audio validation unavailable: %s", type(error).__name__)
        raise AudioValidationUnavailable from error

    if result.returncode != 0 or result.stderr:
        raise InvalidItemAudio(INVALID_AUDIO_MESSAGE)

    try:
        metadata = json.loads(result.stdout)
    except ValueError as error:
        raise InvalidItemAudio(INVALID_AUDIO_MESSAGE) from error

    # アルバムのカバー画像を除き、音声トラックだけを受け付ける。
    streams = [
        stream for stream in metadata.get("streams", [])
        if not (stream.get("codec_type") == "video" and stream.get("disposition", {}).get("attached_pic") == 1)
    ]
    if len(streams) != 1 or streams[0].get("codec_type") != "audio":
        raise InvalidItemAudio(INVALID_AUDIO_MESSAGE)

    audio = streams[0]
    packets = str(audio.get("nb_read_packets", ""))
    formats = metadata.get("format", {}).get("format_name", "").split(",")
    codec = audio.get("codec_name")
    supported = ("mp3" in formats and codec == "mp3") or ("m4a" in formats and codec == "aac")
    if not supported or not packets.isdecimal() or int(packets) == 0:
        raise InvalidItemAudio(INVALID_AUDIO_MESSAGE)
    return ItemAudio(data, "audio/mpeg" if codec == "mp3" else "audio/mp4")
