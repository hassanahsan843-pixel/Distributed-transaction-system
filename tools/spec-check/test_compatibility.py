import copy
from typing import Any

import pytest
from compatibility import problems

OLD: dict[str, Any] = {
    "required": ["a"],
    "properties": {"a": {"type": "string"}, "b": {"type": "array", "items": {"enum": ["X"]}}},
}


def changed(**parts: Any) -> dict[str, Any]:
    new = copy.deepcopy(OLD)
    new["properties"] |= parts.pop("properties", {})
    return new | parts


def test_new_optional_field_is_compatible() -> None:
    assert list(problems(OLD, changed(properties={"c": {"type": "integer"}}))) == []


@pytest.mark.parametrize(
    "new",
    [
        changed(required=["a", "b"]),
        changed(required=[]),
        changed(properties={"a": {"type": "integer"}}),
        changed(properties={"b": {"type": "array", "items": {"enum": ["X", "Y"]}}}),
        {**OLD, "properties": {"a": {"type": "string"}}},
        {},
    ],
)
def test_other_changes_are_refused(new: dict[str, Any]) -> None:
    assert list(problems(OLD, new))
