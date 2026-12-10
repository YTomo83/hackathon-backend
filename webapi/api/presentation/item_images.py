"""商品写真を検証し、メタデータを取り除いたWebPに変換する。"""

from io import BytesIO

from anyio import CapacityLimiter, to_thread
from PIL import Image, ImageOps, UnidentifiedImageError


MAX_ITEM_IMAGES = 3
MAX_ITEM_IMAGE_MIB = 5
MAX_ITEM_IMAGE_BYTES = MAX_ITEM_IMAGE_MIB * 1024 * 1024
MAX_ITEM_IMAGE_PIXELS = 25_000_000
MAX_ITEM_IMAGE_DIMENSION = 1920
ITEM_IMAGE_FORMATS = ["JPEG", "PNG", "WEBP"]
# デコード中は圧縮前の画素をメモリに置くため、同時処理数を制限する。
image_encoding_limit = CapacityLimiter(2)


class InvalidItemImage(Exception):
    pass


def encode_item_image(data: bytes) -> bytes:
    try:
        with Image.open(BytesIO(data), formats=ITEM_IMAGE_FORMATS) as source:
            if source.width * source.height > MAX_ITEM_IMAGE_PIXELS:
                raise InvalidItemImage("写真は2,500万画素以下にしてください。")
            if getattr(source, "n_frames", 1) != 1:
                raise InvalidItemImage("動く画像は登録できません。静止画を選んでください。")

            source.thumbnail((MAX_ITEM_IMAGE_DIMENSION, MAX_ITEM_IMAGE_DIMENSION))
            # 撮影時の向きを反映してから、位置情報等を含むメタデータを取り除く。
            ImageOps.exif_transpose(source, in_place=True)
            with source.convert("RGBA" if source.has_transparency_data else "RGB") as image:
                image.info.clear()
                with BytesIO() as output:
                    image.save(output, format="WEBP", quality=85)
                    return output.getvalue()
    except Image.DecompressionBombError as error:
        raise InvalidItemImage("写真は2,500万画素以下にしてください。") from error
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, OverflowError) as error:
        raise InvalidItemImage("有効なJPEG・PNG・WebPの写真を選んでください。") from error


async def prepare_item_image(data: bytes) -> bytes:
    return await to_thread.run_sync(encode_item_image, data, limiter=image_encoding_limit)
