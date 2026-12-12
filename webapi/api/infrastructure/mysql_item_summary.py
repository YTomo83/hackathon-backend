"""商品カードの読み取りに共通するSQLと行の変換。"""

from datetime import UTC
from uuid import UUID

from sqlalchemy import RowMapping

from ..application.catalog import ItemSummary
from ..domain.models import Category
from .gcs_item_images import public_item_image_url


# 価格は表示する一覧に応じて、呼び出し側のSELECTで指定する。
ITEM_SUMMARY_COLUMNS = """
    i.id, i.title, i.category_id, c.code AS category_code, c.name AS category_name,
    i.item_condition, i.shipping_fee_payer, i.status, i.created_at, cover.object_key AS cover_image_key
""".strip()

ITEM_SUMMARY_JOINS = """
    JOIN categories AS c ON c.id = i.category_id
    LEFT JOIN item_images AS cover ON cover.item_id = i.id AND cover.`position` = 1
""".strip()


def item_summary_from_row(row: RowMapping, image_bucket: str) -> ItemSummary:
    return ItemSummary(
        id=UUID(row["id"]),
        title=row["title"],
        category=Category(row["category_id"], row["category_code"], row["category_name"]),
        price=row["price"],
        item_condition=row["item_condition"],
        shipping_fee_payer=row["shipping_fee_payer"],
        status=row["status"],
        # MySQLのDATETIMEはタイムゾーンを持たないため、保存時のUTCを明示する。
        created_at=row["created_at"].replace(tzinfo=UTC),
        cover_image_url=public_item_image_url(image_bucket, row["cover_image_key"]),
    )
