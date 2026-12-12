"""Candidate suggestions on fictional, independently authorized read snapshots."""
from dataclasses import replace
from datetime import date
from math import log1p

import pytest

from memdsl.candidates import CandidateIndex
from memdsl.compiler import compile_workspace
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.view import ViewContext, resolve_view


def fact(name, claim, extra=""):
    return f'''fact {name} {{ claim: "{claim}" {extra}
               evidence {{ source: synthetic quote: "Fictional evidence." }} }}'''


def checkout(*records, mode="report", reader=None, trusted=False):
    ws = Workspace(schema_version="memdsl.workspace.v2", enforcement_mode=mode)
    ws.add_document(parse_text("\n".join(records), file="studio.mem"))
    source = compile_workspace(ws)
    ctx = ViewContext(source.source_fingerprint, date(2025, 6, 5),
                      principal=reader, principal_trusted=trusted, enforcement_mode=mode)
    return resolve_view(source, ctx)


def test_weights_blank_repeated_project_only_and_returned_values():
    view = checkout(fact("pigment", "Ochre"))
    index = CandidateIndex(view)
    assert index.view_id == view.view_id
    raw = index.suggest("OCHRE", view=view)
    assert raw == [{"id": "fact:pigment", "score": pytest.approx(log1p(1 / 3))}]
    assert index.suggest("ＯＣＨＲＥ ochre", view=view) == raw
    assert index.suggest("ochre", view=view, project="ochre")[0]["score"] == pytest.approx(
        1.25 * raw[0]["score"])
    for query in ("", "  ", "unmentioned", "123"):
        assert index.suggest(query, view=view, project="ochre") == []
    empty = checkout()
    assert CandidateIndex(empty).suggest("ochre", view=empty) == []
    raw[0]["score"] = -1
    assert index.suggest("ochre", view=view)[0]["score"] > 0
    with pytest.raises(TypeError):
        index.suggest(None, view=view)


@pytest.mark.parametrize("ranking", ["anchored", "bm25"])
def test_candidate_universe_controls_document_statistics_and_cannot_widen_access(ranking):
    target = fact("swatch", "vermilion")
    other = fact("frame", "stretcher")
    private = fact("private", "vermilion", "access_policy { readers: [curator] }")
    extra = [fact(f"copy{i}", "vermilion") for i in range(15)]
    full = checkout(target, other, private, *extra)
    narrow = checkout(target, other)
    allowed = ["fact:swatch", "fact:frame", "fact:private", "fact:missing", "fact:swatch"]
    index = CandidateIndex(full, candidate_ids=iter(allowed))
    assert index.suggest("vermilion", view=full, ranking=ranking) == CandidateIndex(narrow).suggest(
        "vermilion", view=narrow, ranking=ranking)
    assert CandidateIndex(full, candidate_ids=[]).suggest("vermilion", view=full, ranking=ranking) == []
    with pytest.raises(TypeError):
        CandidateIndex(full, candidate_ids="fact:swatch")
    with pytest.raises(ValueError):
        CandidateIndex(full, candidate_ids=[" fact:swatch"])


def test_equal_scores_use_id_order_with_limit_independent_of_source_order():
    matching = [fact(f"swatch{i:02d}", "vermilion") for i in range(10)]
    others = [fact(f"frame{i:02d}", "stretcher") for i in range(20)]
    orders = (matching + others, list(reversed(matching + others)))
    results = []
    for records in orders:
        view = checkout(*records)
        index = CandidateIndex(view)
        results.append(index.suggest("vermilion", view=view))
        full = index.suggest("vermilion", view=view, limit=100)
        assert len(full) == 10 and results[-1] == full[:8]
        for limit in range(12):
            assert index.suggest("vermilion", view=view, limit=limit) == full[:limit]
        for invalid in (-1, True, 3.5, "8", None):
            with pytest.raises(ValueError, match="limit"):
                index.suggest("vermilion", view=view, limit=invalid)
    assert results[0] == results[1]
    assert [r["id"] for r in results[0]] == [f"fact:swatch{i:02d}" for i in range(8)]
    assert len({r["score"] for r in results[0]}) == 1


@pytest.mark.parametrize("ranking", ["anchored", "bm25"])
def test_role_filter_applies_before_candidate_budget(ranking):
    records = [
        fact("bright", "Fictional verdigris pattern"),
        fact("brush", "Fictional verdigris pattern", "force: strong").replace("fact brush", "preference brush"),
        fact("private", "Fictional verdigris pattern", "force: strong access_policy { readers: [editor] }")
        .replace("fact private", "preference private"),
        *(fact(f"other{i}", "Plain squares") for i in range(8)),
    ]
    view = checkout(*records)
    index = CandidateIndex(view)
    assert index.suggest("verdigris", view=view, limit=1, ranking=ranking)[0]["id"] == "fact:bright"
    options = {"view": view, "limit": 1, "ranking": ranking, "runtime_role": "guidance"}
    assert [hit["id"] for hit in index.suggest("verdigris", **options)] == ["preference:brush"]
    assert index.suggest("verdigris", view=view, runtime_role="unlisted") == []
    assert index.suggest("missing", project="verdigris", **options) == []


def test_bm25_ranks_common_task_terms_without_project_only_or_inactive_hits():
    records = [fact("paper", "ochre ink"), fact("canvas", "ochre pigment"),
               fact("lamp", "lantern"), fact("former", "ochre", "status: archived")]
    for items in (records, list(reversed(records))):
        view = checkout(*items)
        index = CandidateIndex(view)
        assert index.suggest("ochre", view=view) == []
        hits = index.suggest("ochre", view=view, ranking="bm25", project="ink lantern")
        assert [hit["id"] for hit in hits] == ["fact:paper", "fact:canvas"]
        assert hits[0]["score"] > hits[1]["score"] > 0
        for limit in range(4):
            assert index.suggest("ochre", view=view, ranking="bm25", project="ink lantern", limit=limit) == hits[:limit]
        for task in ("", "unmatched"):
            assert index.suggest(task, view=view, ranking="bm25", project="lantern") == []
        with pytest.raises(ValueError, match="ranking"):
            index.suggest("ochre", view=view, ranking="unknown", limit=0)


@pytest.mark.parametrize(("counts", "kept"), [([7, 3], 1), ([7, 5, 3, 2], 3)])
def test_score_gap_and_relative_floor_cut_different_slates(counts, kept):
    # Unique query terms have identical document frequency. Padding each
    # declaration to seven words makes score ratios equal to the hit counts.
    records, query = [], []
    for i, count in enumerate(counts):
        terms = [f"tone{i}{j}" for j in range(count)]
        query.extend(terms)
        records.append(fact(f"paint{i}", " ".join(terms + ["spare"] * (7 - count))))
    view = checkout(*records)
    hits = CandidateIndex(view).suggest(" ".join(query), view=view)
    assert [hit["id"] for hit in hits] == [f"fact:paint{i}" for i in range(kept)]


@pytest.mark.parametrize("mode", ["report", "quarantine", "strict"])
@pytest.mark.parametrize("ranking", ["anchored", "bm25"])
def test_index_is_bound_to_reader_and_filters_visibility_before_scoring(mode, ranking):
    records = [fact("card", "pencil"), fact("private", "pencil quartz",
                                            "access_policy { readers: [editor] }")]
    visible = checkout(records[0], mode=mode)
    guest = checkout(*records, mode=mode, reader="editor")
    editor = resolve_view(guest.compiled, replace(guest.context, principal_trusted=True))
    guest_index, editor_index = CandidateIndex(guest), CandidateIndex(editor)
    assert guest_index.suggest("quartz", view=guest, ranking=ranking) == []
    assert guest_index.suggest("pencil", view=guest, ranking=ranking) == CandidateIndex(visible).suggest(
        "pencil", view=visible, ranking=ranking)
    assert [r["id"] for r in editor_index.suggest("quartz", view=editor, ranking=ranking)] == ["fact:private"]
    for other in (guest, resolve_view(editor.compiled, editor.context)):
        with pytest.raises(ValueError, match="original"):
            editor_index.suggest("quartz", view=other, ranking=ranking)
    assert guest_index.view_id != editor_index.view_id


def test_excludes_duplicate_superseded_provisional_quarantined_and_blocked():
    records = [fact("duplicate", "quartz"), fact("duplicate", "quartz", "status: candidate"),
               fact("pending", "quartz", "status: candidate"), fact("former", "quartz"),
               fact("current", "ochre", "relations { supersedes: former }")]
    report = checkout(*records)
    assert CandidateIndex(report).suggest("quartz", view=report) == []
    blocked = checkout(*records, mode="quarantine")
    assert blocked.blocked
    for invalid in (blocked, replace(report, compiled=None), None):
        with pytest.raises(ValueError, match="unblocked"):
            CandidateIndex(invalid)
    enforced = checkout(fact("broken", "vermilion", "relations { supports: absent }"),
                        fact("healthy", "quartz"), mode="quarantine")
    assert enforced.quarantined
    assert CandidateIndex(enforced).suggest("vermilion", view=enforced) == []


def test_suggestions_do_not_trigger_guards_or_add_all_global_rules():
    boundary = '''boundary paper { rule: "Use archival paper." force: hard scope: global
                  guard { deny_any: ["rough"] } evidence { source: synthetic quote: "Plain." } }'''
    view = checkout(boundary, fact("ink", "Cobalt"))
    index = CandidateIndex(view)
    assert [r["id"] for r in index.suggest("cobalt", view=view)] == ["fact:ink"]
    assert index.suggest("rough", view=view) == []
    result = index.suggest("archival", view=view)
    assert [set(row) for row in result] == [{"id", "score"}]
    assert result[0]["id"] == "boundary:paper"


def test_snapshot_rebuild_after_mutation_and_access_change():
    view = checkout(fact("paint", "Ochre"))
    index = CandidateIndex(view)
    decl = view.authoritative[0]
    decl.fields["claim"] = "Vermilion"
    assert index.suggest("vermilion", view=view) == []
    compiled = compile_workspace(view.compiled.workspace)
    fresh = resolve_view(compiled, replace(view.context, source_fingerprint=compiled.source_fingerprint))
    assert [r["id"] for r in CandidateIndex(fresh).suggest("vermilion", view=fresh)] == ["fact:paint"]
    decl.fields["access_policy"] = {"readers": ["editor"]}
    with pytest.raises(ValueError, match="rebuild"):
        index.suggest("ochre", view=view)


def test_cjk_ngrams_camel_case_and_short_numbers():
    view = checkout(fact("blue", "蓝色墨水 graphPaper 42"), fact("red", "朱红颜料"))
    index = CandidateIndex(view)
    for query in ("墨水", "蓝色墨", "GRAPH", "paper", "42"):
        assert [r["id"] for r in index.suggest(query, view=view)] == ["fact:blue"]
    for query in ("墨", "4"):
        assert index.suggest(query, view=view) == []
