"""Colabで集計したカテゴリ間のルールを起動時に読み込む。"""

import logging
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


logger = logging.getLogger(__name__)
RULES_FILE = Path(__file__).resolve().parents[2] / "models" / "co-viewed" / "v2" / "rules.json"
CategoryCode = Annotated[str, Field(min_length=1, max_length=40)]


class CoViewRule(BaseModel):
    model_config = ConfigDict(strict=True)

    category_code: CategoryCode
    lift: Annotated[float, Field(gt=1, allow_inf_nan=False)]
    co_view_sessions: Annotated[int, Field(ge=1)]


class CoViewRulesDocument(BaseModel):
    model_config = ConfigDict(strict=True)

    schema_version: Literal[1]
    rule_version: Annotated[str, Field(min_length=1)]
    rules_by_source_category: dict[CategoryCode, list[CoViewRule]]

    @model_validator(mode="after")
    def validate_categories(self) -> Self:
        for source, rules in self.rules_by_source_category.items():
            targets = {rule.category_code for rule in rules}
            if source in targets or len(targets) != len(rules):
                raise ValueError("Invalid target categories in co-viewed rules")
        return self


def load_co_viewed_rules(path: Path = RULES_FILE) -> dict[str, tuple[str, ...]]:
    try:
        document = CoViewRulesDocument.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as error:
        logger.warning("Co-viewed rules could not be loaded: %s", type(error).__name__)
        return {}

    return {
        source: tuple(
            rule.category_code
            for rule in sorted(rules, key=lambda rule: (-rule.lift, -rule.co_view_sessions, rule.category_code))
        )
        for source, rules in document.rules_by_source_category.items()
    }
