"""Public, synthetic examples of history-aware duplicate and index checks."""
import pytest

from memdsl import Workspace
from memdsl.authority import claim_index, projection_coverage
from memdsl.lexical import LiteralIndex


@pytest.fixture
def workspace(tmp_path):
    records = [
        ("old", "amber", ""),
        ("changed", "blue", "relations { supersedes: old }"),
        ("cancelled", "orange", "status: retracted"),
        ("reused", "Orange", ""),
        ("twin", "Blue", ""),
        ("past", "rose", "status: archived"),
    ]
    (tmp_path / "plant.mem").write_text("".join(
        'fact ' + name + ' { claim: "' + claim + '" ' + other
        + ' evidence { source: fiction quote: "garden" } }\n'
        for name, claim, other in records), encoding="utf-8")
    return Workspace.load([str(tmp_path)])


def test_historical_overlap_is_visible_not_selected(workspace):
    keys = claim_index(workspace, normalize=str.lower)
    assert keys.matches == {"blue": ("fact:changed", "fact:twin")}
    assert keys.retired == {"amber", "orange"}
    assert claim_index(workspace, include_archived=True).matches["rose"] == ("fact:past",)
    with pytest.raises(TypeError):
        keys.matches["amber"] = ()


def test_projection_coverage_does_not_resurrect_stale_records(workspace):
    keys = {"fact:changed", "fact:twin", "fact:reused"}
    assert projection_coverage(workspace, keys).complete
    check = projection_coverage(workspace, keys | {"fact:old"}, invalid={"fact:changed"})
    assert check.current == check.searchable == keys
    assert check.superseded == check.noncurrent == check.extra == {"fact:old"}
    assert check.missing == {"fact:changed"}
    assert check.ready == keys - check.missing
    assert not check.complete
    with pytest.raises(ValueError):
        projection_coverage(workspace, ["a", "a"])


@pytest.mark.parametrize("needle", ["ab", "sixteen-symbols!", "🌳树木花朵" * 6, "a" * 21])
def test_literal_filter_has_no_false_negatives(needle):
    index = LiteralIndex(max_entries=3, max_blocks=4)
    needs = index.prepare([needle, "another fictional phrase"])
    for position in (0, 1, 2, 3, *range(2027, 2054), 4094, 4095, 5050):
        text = "z" * position + needle + "postfix"
        for _ in range(2):
            assert index.candidate(text, str.lower, needs) == text


def test_literal_index_rechecks_content_and_does_not_assert_a_match():
    index = LiteralIndex(max_entries=1)
    text = "mosaic of strange leaves"
    test = index.prepare([text])
    assert index.candidate("", str, test) == ""
    assert index.candidate("", str, test) is None
    assert index.candidate(text.upper(), str.lower, test) == text
    assert index.candidate(text.upper(), str.lower, test) == text
    assert index.candidate(text, str, index.prepare([""])) == text
    with pytest.raises(ValueError):
        LiteralIndex(max_blocks=0)
