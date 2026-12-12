"""一覧の取得結果から表示する行と次ページのカーソルを返す。"""

from collections.abc import Callable
from typing import TypeVar


Row = TypeVar("Row")
Cursor = TypeVar("Cursor")


def page_from_rows(
    rows: list[Row], limit: int, cursor_for: Callable[[Row], Cursor],
) -> tuple[list[Row], Cursor | None]:
    # 呼び出し側が1件多く取得し、次ページの有無を判定する。
    page = rows[:limit]
    next_cursor = cursor_for(page[-1]) if len(rows) > limit else None
    return page, next_cursor
