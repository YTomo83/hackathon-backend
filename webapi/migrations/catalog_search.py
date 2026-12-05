"""商品検索用の列を追加し、既存データの検索用文字列を更新する。

新しいAPIを起動する前に、webapiから `python -m migrations.catalog_search backfill` を実行する。
旧版APIの停止後に再実行し、切り替え中の出品分も反映する。SQLで商品やカテゴリを直接投入した場合も再実行する。
カテゴリ名は `python -m migrations.catalog_search rename-category ID NAME` で変更する。
"""

import argparse
import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from api.application.catalog import CategoryNotFound, normalize_search_text
from api.database import create_db_engine
from api.domain.models import MAX_CATEGORY_ID


SEARCH_COLUMNS = (("categories", "name", "search_name"), ("items", "title", "search_title"))
BATCH_SIZE = 200


async def migrate_catalog_search(engine: AsyncEngine) -> dict[str, int]:
    async with engine.begin() as connection:
        for table, _, column in SEARCH_COLUMNS:
            exists = await connection.scalar(text("""
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = DATABASE() AND table_name = :table AND column_name = :column
            """), {"table": table, "column": column})
            if not exists:
                await connection.execute(text(f"""
                    ALTER TABLE {table} ADD COLUMN {column} TEXT CHARACTER SET utf8mb4 NULL
                """))

    return {
        table: await backfill_column(engine, table, source, column)
        for table, source, column in SEARCH_COLUMNS
    }


async def backfill_column(engine: AsyncEngine, table: str, source: str, column: str) -> int:
    last_id = None
    updated_count = 0
    update = text(f"UPDATE {table} SET {column} = :value WHERE id = :id")
    while True:
        where = "WHERE id > :last_id" if last_id is not None else ""
        async with engine.begin() as connection:
            # 元の値を読み取ってから書き戻すまで、同じ行の更新を直列化する。
            result = await connection.execute(text(f"""
                SELECT id, {source} AS original, {column} AS normalized
                FROM {table} {where} ORDER BY id LIMIT :batch_size FOR UPDATE
            """), {"last_id": last_id, "batch_size": BATCH_SIZE})
            rows = result.mappings().all()
            updates = []
            for row in rows:
                value = normalize_search_text(row["original"])
                if row["normalized"] != value:
                    updates.append({"id": row["id"], "value": value})
            if updates:
                await connection.execute(update, updates)

        updated_count += len(updates)
        if len(rows) < BATCH_SIZE:
            return updated_count
        last_id = rows[-1]["id"]


async def rename_category(engine: AsyncEngine, category_id: int, name: str) -> None:
    async with engine.begin() as connection:
        existing = await connection.scalar(
            text("SELECT id FROM categories WHERE id = :id FOR UPDATE"), {"id": category_id},
        )
        if existing is None:
            raise CategoryNotFound
        await connection.execute(text("""
            UPDATE categories SET name = :name, search_name = :search_name WHERE id = :id
        """), {"id": category_id, "name": name, "search_name": normalize_search_text(name)})


async def run(args: argparse.Namespace) -> None:
    engine = create_db_engine()
    try:
        if args.command == "backfill":
            counts = await migrate_catalog_search(engine)
            print(f"検索用データを更新しました（カテゴリ {counts['categories']} 件、商品 {counts['items']} 件）。")
        else:
            await rename_category(engine, args.category_id, args.name)
            print(f"カテゴリ {args.category_id} の名前と検索用データを更新しました。")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="商品検索用データを管理する。")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backfill", help="検索用の列を追加し、商品名・カテゴリ名から値を埋める。")
    rename = commands.add_parser("rename-category", help="カテゴリ名と検索用の名前を同時に更新する。")
    rename.add_argument("category_id", type=int)
    rename.add_argument("name")
    args = parser.parse_args()
    if args.command == "rename-category":
        args.name = args.name.strip()
        if not 1 <= args.category_id <= MAX_CATEGORY_ID or not 1 <= len(args.name) <= 80:
            parser.error("有効なカテゴリIDと1〜80文字の名前を指定してください。")
    try:
        asyncio.run(run(args))
    except CategoryNotFound:
        parser.error("指定されたカテゴリが見つかりません。")


if __name__ == "__main__":
    main()
