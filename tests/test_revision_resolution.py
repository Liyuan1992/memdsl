"""Revision enforcement is scoped to the current authoritative graph."""
import pytest

from memdsl.compiler import compile_workspace, supersession_heads
from memdsl.linter import lint
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.view import resolve_view


def entry(key, *targets, extra=""):
    link = "supersedes: [" + ", ".join(targets) + "]" if targets else ""
    return (f'fact {key} {{ claim: "version {key}" {link} {extra} '
            'evidence { source: sample quote: "test" } }\n')


def graph(*entries, mode="strict"):
    ws = Workspace(schema_version="memdsl.workspace.v2", enforcement_mode=mode)
    ws.add_document(parse_text("".join(entries), file="example.mem"))
    return compile_workspace(ws)


def visible(view):
    return {d.id for d in view.authoritative}


@pytest.mark.parametrize("mode", ["strict", "quarantine"])
def test_nonactive_link_cannot_quarantine_the_active_side(mode):
    compiled = graph(entry("x", extra="revision_of: draft"),
                     entry("draft", "x", extra="status: candidate"), mode=mode)
    assert "revision_cycle" in {d.code for d in lint(compiled)}
    assert visible(resolve_view(compiled)) == {"fact:x"}


def test_active_cycle_inside_a_larger_structural_cycle_still_isolated():
    compiled = graph(entry("x", "y", "draft"), entry("y", "x"),
                     entry("draft", "independent", extra="status: candidate"),
                     entry("independent", extra="revision_of: x"))
    view = resolve_view(compiled)
    assert visible(view) == {"fact:independent"}
    assert {d.id for d in view.quarantined} == {"fact:x", "fact:y"}


@pytest.mark.parametrize("mode", ["strict", "quarantine"])
def test_explicit_join_closes_fork_and_preserves_historical_lint(mode):
    entries = [entry("base"), entry("a", "base"), entry("b", "base"),
               entry("b2", "b"), entry("join", "a", "b2"), entry("next", "join")]
    for ordered in (entries, reversed(entries)):
        compiled = graph(*ordered, mode=mode)
        assert supersession_heads(compiled, "fact:base") == ("fact:next",)
        assert supersession_heads(compiled, "fact:next") == ()
        assert "supersedes_fork" in {d.code for d in lint(compiled)}
        view = resolve_view(compiled)
        assert not view.quarantined
        assert visible(view) == {"fact:next"}
        assert "resolved_supersedes_fork" in {d.code for d in view.diagnostics}


@pytest.mark.parametrize("extra", [
    "status: candidate", "status: retracted", "valid_until: 2000-01-01",
    'access_policy { readers: ["owner"] }', 'depends_on: missing',
])
def test_unavailable_join_does_not_settle_a_fork(extra):
    compiled = graph(entry("base"), entry("a", "base"), entry("b", "base"),
                     entry("join", "a", "b", extra=extra))
    assert "supersedes_fork" in {d.code for d in resolve_view(compiled).diagnostics}


def test_branch_with_a_second_live_leaf_stays_unsettled():
    compiled = graph(entry("base"), entry("a", "base"), entry("b", "base"),
                     entry("join", "a", "b"), entry("other", "b"))
    assert supersession_heads(compiled, "fact:base") == ("fact:join", "fact:other")
    assert "supersedes_fork" in {d.code for d in resolve_view(compiled).diagnostics}
