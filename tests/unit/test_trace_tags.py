"""Stories and acceptance criteria named by scenario tags (qa_reporting.traceability)."""

import pytest

from qa_reporting.traceability import (
    Criterion,
    criteria,
    item_keys,
    named_criteria,
    traced_name,
)

TAGS = ("smoke", "PAY-124", "PAY-124:AC-2", "PAY-125:AC-1", "jira:SHOP-12", "PAY-124:AC-2", "neg")


def test_item_keys_from_key_and_criterion_tags() -> None:
    assert item_keys(TAGS) == ("PAY-124", "PAY-125")


@pytest.mark.parametrize(
    "tag",
    ["pay-124", "PAY-124:AC-", "PAY-124/AC-2", "PAY-124:ac-2", "P-1", "PAY-124:AC-2:x", "@PAY-124"],
)
def test_other_tags_are_ignored(tag: str) -> None:
    assert item_keys([tag]) == ()
    assert criteria([tag]) == ()


def test_criteria_from_tags() -> None:
    assert criteria(TAGS) == (Criterion("PAY-124", "AC-2"), Criterion("PAY-125", "AC-1"))
    assert str(Criterion("PAY-124", "AC-2")) == "PAY-124/AC-2"


# The names of DI Definition's own fixture (packages/core/test/fixtures/junit/results.xml).
@pytest.mark.parametrize(
    ("name", "classname", "found"),
    [
        ("PAY-124/AC-1 deletes a saved card from the list", "test/cards.test.ts", ["PAY-124/AC-1"]),
        ("lists saved cards", "test/cards.test.ts", []),
        ("AC-2 retry submits the payment again", "PAY-125 \u203a retry", ["PAY-125/AC-2"]),
        ("TSK-57 AC-1 and PAY-1: AC-3", "", ["TSK-57/AC-1", "PAY-1/AC-3"]),
        ("AC-1 checks something", "Feature without a key", []),
        ("AC-1/AC-2 is not a key", "", []),
    ],
)
def test_named_criteria_as_di_definition_reads_them(
    name: str, classname: str, found: list[str]
) -> None:
    assert [str(c) for c in named_criteria(name, classname)] == found


def test_traced_name_adds_only_what_the_name_does_not_say() -> None:
    tags = ("PAY-124:AC-2", "PAY-124:AC-3")
    assert (
        traced_name("PAY-124/AC-2 Retry", "Payments", tags) == "PAY-124/AC-2 Retry [PAY-124/AC-3]"
    )
    assert traced_name("Retry", "Payments", tags) == "Retry [PAY-124/AC-2, PAY-124/AC-3]"
    assert traced_name("AC-2 and AC-3", "PAY-124 Retry payment", tags) == "AC-2 and AC-3"
    assert traced_name("Retry", "Payments", ("PAY-124", "smoke")) == "Retry"
