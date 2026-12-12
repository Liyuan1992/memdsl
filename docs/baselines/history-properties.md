# Historical regression properties

The [file resource regression](../../tests/test_file_resource_labels.py) checks
decimal aliases and literal names through the Python service and MCP stdio.
Unicode decimal digits and long zero prefixes resolve to the same index as
the ASCII spelling. Superscripts and other nondecimal labels follow file-name
lookup, and an absent name or out-of-range index returns `not_found`.

The more recently discovered Edge CLI regression has a separate generated
test in [the Edge workflow suite](../../tests/test_phase_six_explicit_edges.py).
It crosses two unsupported workspace versions with eight write operations or
source spellings. Each invocation must return a failure, report the diagnostic
on stderr and preserve the source files, queue and audit. This includes a
pending proposal created while the workspace still supported Edges.
The [applicability suite](../../tests/test_applicability.py) also covers
excluded alternatives and enumerates a two-way choice against an independent
set-of-rules model.

The [host intent property](../../tests/test_host_intent_properties.py)
checks a regression where including a confirmed activity in the possible
list sent a clean result to review. It varies the order, repetitions,
explicit uncertainty, candidate contents and an unknown activity. The
[source directory tests](../../tests/test_source_directory_reads.py) compare
source membership and audit-hook behavior on the optimized directory reader.

The audit started from `a5fe888`. Local Git refs contained 51 reachable commits, including 42 in the ancestry of that commit. A GitHub API check found all four remote branch tips within these commits. The repository's all-state issue list contained four merged pull requests (#1–#4) and zero standalone issues. Its issue-comment and review-comment lists were empty. The review covered commit messages, runtime/test diffs, the changelog, and the eight strict-xfail test families recorded in `cf8c2bc`. A local recovery checkpoint supplied two additional fixes present in the starting working tree. Independent issue trackers, support tickets, unrecorded incidents, and unreachable Git objects are outside this inventory.

Run the two generated suites with the development dependencies installed.

```console
python -m pytest -q tests/test_history_properties.py tests/test_history_properties_tooling.py
```

The suites use deterministic finite generators. The following map groups repeated fixes to one behavior. Static release checks, bounded input generation, and actual historical replays have different scopes.

## Runtime

| Fix or evidence commit | Historical behavior | Executable property and generated domain |
| --- | --- | --- |
| `7ad4126` | Concurrent review decisions and retries after a partial merge could duplicate the decision or declaration. | `concurrent_decisions_have_one_winner` races two or three independent store handles. `decision_sequences_obey_first_committed_decision` enumerates all approval/rejection sequences of lengths 1–3. `approval_recovers_after_interrupted_proposal_write` interrupts the last write 1–3 times and varies the retry destination. |
| `fc40604` | A filter could hide all matches with no explanation. | `excluded_matches_are_counted_before_preview` crosses 1–7 matching declarations with a matching or excluding type. It checks the total, preview cap and missing explanation. |
| `72274d9` | Candidate retrieval and alias resolution could affect active query results. | `ranked_lanes_have_independent_limits` varies both populations and result limit. `only_current_symbols_resolve_their_aliases` crosses three alias spellings with four statuses. Existing query tests cover the separate SHOULD, MUST and MISSING cases. |
| `244e8d2`, related `f75e7e7` | Supersession could remove current targets or change the set counted by a read surface. | `current_set_respects_source_standing` varies revision type, status, reference and source order. `drafts_preserve_current_constraint_decisions` checks MUST and compliance for nine generated combinations. `mcp_current_count_agrees_across_surfaces` checks Map, List, Status and vocabulary at three fork widths and both source orders. |
| `226e011`, `cf11bf8` | Forks and cycles lacked diagnostics. Cyclic revision edges could hide participating nodes. | `current_graph_ignores_only_cycle_edges_and_reports_every_fork` enumerates all 64 directed functional graphs over three active facts, including missing edges and self-loops, in forward and reverse order. A bounded path-following oracle determines which individual edges are cyclic and which targets have multiple eligible successors. |
| `244e8d2`, `cf11bf8` | Ambiguous, missing and wrongly prefixed references resolved inconsistently. Misspelled relations went unreported. Duplicate ids could return the first occurrence. | `reference_resolution_uses_exact_identity` crosses occurrence counts, kinds and reference forms with independent string matching. `explain_reports_duplicate_occurrences` varies multiplicity and source order. `unrecognized_relations_are_reported_without_linking` generates three unsupported relation names. |
| `c13d1e3` | Vocabulary silently omitted subjects above its limit. | `vocabulary_completeness` crosses seven populations through 51 with six cutoffs. The returned prefix and the reported size agree with the generated source. |
| `a5fe888` | Chinese lexical queries could produce no terms and miss an indexed declaration. | `han_run_token_boundaries_and_lookup` enumerates all 39 strings of length 1–3 over two BMP characters and one supplementary Han character. It checks mixed Latin/Han boundaries, retrieval by the generated terms, and a disjoint miss. |
| Local recovery checkpoint | A rejection could record distinct decision and audit times. | `decision_recovery_uses_the_persisted_time` advances the clock by 1, 2 or 7 seconds per call and interrupts the proposal write zero, one or two times. |
| Found during this audit | Approval had the equivalent clock discrepancy on a normal write and on retry after the target write but before the audit append. | The approval cases of `decision_recovery_uses_the_persisted_time` and `approval_after_interrupted_audit_uses_decision_time` compare proposal metadata to the first persisted decision. Both retry paths preserve a single decision event. |
| Found during source-interruption replay | After a target replacement and before the audit append, a retry at a different target duplicated the source, a rejection contradicted it, and a same-target retry could misattribute the approval. | `applied_source_keeps_the_original_review_decision` crosses three retry actions and two force states. It checks target bytes, event count, original reviewer, force flag, audit metadata and final status. All six cases failed on the preceding implementation. |
| Found during audit input replay | A valid extra metadata name could collide with a Python parameter, a lone surrogate could interrupt UTF-8 logging, and an invalid approver could leave source written before audit validation failed. | `approval_audit_metadata_keys_are_data` crosses four keys and two values. `invalid_audit_reviewer_leaves_approval_uncommitted` checks three invalid approvers. Nine of the eleven cases reproduced a failure on the preceding implementation. |

The side branch at `f75e7e7` also allowed a candidate source to replace a candidate target. The main-line specification grants exclusion authority only to active sources. The reusable `check_draft_visibility` oracle accepts the version's candidate behavior explicitly. Its 16 cases vary successor status, bare/full reference and source order over two fictional fruit records, always with a provisional target. It checks both Map and the query's provisional lane. The side branch and main-line regression test select their own expected standing rule.

## Distribution and integrations

| Fix or evidence commit | Executable coverage |
| --- | --- |
| `83c9f1d`, `519e0ce` | `release_version_check_rejects_every_disagreement` exhausts eight combinations of two project, runtime and expected versions. `ci_expected_package_version_matches_project` compares the actual historical or current CI setting to the package version. Existing release-candidate tests also check the classifier list and metadata. |
| `a251a82`, `c8fcd21`, `bd0b471` | `frozen_baseline_hash_matches_canonical_bytes` hashes each frozen input with LF. `required_document_members_are_complete` removes each required member in turn for two archive layouts. Existing release gates inspect complete built artifacts and verify public compiler documentation. |
| `5eddc89` | `one_build_backend_selected_per_supported_interpreter` evaluates the actual build/development requirement markers for Python 3.9–3.13. |
| `47ae79f`, local recovery checkpoint | `package_membership_independent_of_local_output_trees` checks actual Hatch sdist member selection without a Git repository. It adds 16 synthetic files across four output trees and two depths. Existing release CI checks ensure the CFF tool environment is external. |
| `2d87af7` | `canonical_baseline_digest_tracks_content_independent_of_platform_and_order` crosses all file orders with LF/CRLF choices, changes content and checks exact baseline runtime identity. |
| `38db99e` | `sdk_registration_for_each_supported_import_layout` checks v1-only, v2-only and dual SDK module layouts with registration stubs. Real stdio has its own integration test. |
| `f463e85` | `renderer_font_search_respects_configured_system_root` tests the renderer's file probes and font selection with an explicitly configured or absent font root and both weight settings. |

## Historical replays

Each row ran the same current property cases twice with a development interpreter on Windows. Each run used a fresh export of the identified runtime/module files, with its own `src` first in `PYTHONPATH`. Packaging and rendering checks also used the respective revision's package metadata or renderer. All reported cases executed. The totals are comparisons of targeted regression cases, with no production-accuracy interpretation.

| Pytest `-k` expression | Before | After | Cases per version | Failures before | Failures after |
| --- | --- | --- | ---: | ---: | ---: |
| `han_run` | `a061bc4` | `a5fe888` | 39 | 39 | 0 |
| `vocabulary_completeness` | `cf11bf8` | `c13d1e3` | 42 | 18 | 0 |
| `approval_recovers` | `a088395` | `7ad4126` | 3 | 3 | 0 |
| `decision_recovery_uses and reject` | `a5fe888` | local recovery checkpoint | 9 | 3 | 0 |
| `sdk_registration` | `519e0ce` | `38db99e` | 3 | 1 | 0 |
| `renderer_font` | `f49bc0f` | `f463e85` | 4 | 2 | 0 |
| `one_build_backend` | `f63f66c` | `5eddc89` | 5 | 1 | 0 |
| `package_membership_independent and not cff` | `a5fe888` | local recovery checkpoint | 3 | 3 | 0 |
| `historical_draft_visibility` (side-branch oracle below) | `72274d9` | `f75e7e7` | 16 | 8 | 0 |
| `draft_revisions_require_active_source` | `cf8c2bc` | `244e8d2` | 16 | 12 | 0 |
| `excluded_matches_are_counted` | `5cdf43a` | `fc40604` | 14 | 7 | 0 |
| `ranked_lanes_have_independent_limits` | `e8596aa` | `72274d9` | 18 | 12 | 0 |
| `current_graph_ignores_only_cycle_edges` | `226e011` | `cf11bf8` | 64 | 51 | 0 |
| `explain_reports_duplicate_occurrences` | `226e011` | `cf11bf8` | 6 | 6 | 0 |
| `unrecognized_relations_are_reported` | `226e011` | `cf11bf8` | 3 | 3 | 0 |
| `mcp_current_count_agrees` | `cf8c2bc` | `244e8d2` | 6 | 6 | 0 |
| `frozen_baseline_hash_matches_canonical_bytes` | `c8fcd21` | `bd0b471` | 3 | 3 | 0 |
| `package_membership_independent and cff` | `5eddc89` | `47ae79f` | 1 | 1 | 0 |
| `ci_expected_package_version` | `fc40604` | `83c9f1d` | 1 | 1 | 0 |
| `concurrent_decisions_have_one_winner` | `a088395` | `7ad4126` | 4 | 4 | 0 |
| `only_current_symbols_resolve_their_aliases` | `e8596aa` | `72274d9` | 12 | 9 | 0 |
| `current_set_respects_source_standing` | `cf8c2bc` | `244e8d2` | 24 | 16 | 0 |
| `drafts_preserve_current_constraint_decisions` | `cf8c2bc` | `244e8d2` | 9 | 9 | 0 |
| `wrong_reference_kind_retains_all_diagnostic_candidates` | `226e011` | `cf11bf8` | 16 | 12 | 0 |
| `text_explain_requires_one_matching_occurrence` | `226e011` | `cf11bf8` | 16 | 6 | 0 |
| `only_active_query_hits_can_propagate_their_subject_and_scope` | `e8596aa` | `72274d9` | 32 | 14 | 0 |
| `catalog_cursor_identity_tracks_the_lexical_contract` | `a061bc4` | `a5fe888` | 8 | 4 | 0 |
| `context_matched_terms_follow_first_query_occurrence` | `e8596aa` | `72274d9` | 18 | 9 | 0 |
| `tied_hits_and_excluded_previews_use_the_same_id_order` | `e8596aa` | `72274d9` | 18 | 15 | 0 |
| `ranking_limit_has_a_zero_lower_bound` | `e8596aa` | `72274d9` | 20 | 5 | 0 |
| `only_active_matches_explain_filtered_counts_and_open_questions` | `e8596aa` | `72274d9` | 24 | 9 | 0 |
| `map_labels_each_serviceable_declaration_with_its_source_lifecycle` | `e8596aa` | `72274d9` | 8 | 8 | 0 |
| `lint_permits_an_append_only_revision_without_relabeling_history` | `cf8c2bc` | `244e8d2` | 8 | 4 | 0 |
| `flat_benchmark_reports_current_constraint_recall` | `cf8c2bc` | `244e8d2` | 16 | 12 | 0 |
| `mcp_filtered_list_retains_revision_history` | `cf8c2bc` | `244e8d2` | 24 | 4 | 0 |
| `conflict_requires_two_selected_authoritative_endpoints` | `e8596aa` | `72274d9` | 18 | 10 | 0 |
| `text_evidence_identifies_each_returned_sources_standing` | `e8596aa` | `72274d9` | 12 | 12 | 0 |
| `compliance_evidence_retains_the_source_lifecycle_across_outcomes` | `e8596aa` | `72274d9` | 12 | 12 | 0 |
| `local_context_is_present_in_every_requested_alternative` | selector before shared context | shared context fix | 24 | 3 | 0 |
| `query_and_check_agree_on_replaced_boundary` | `7ad4126` | `29ce3ff` | 24 | 8 | 0 |
| `draft_hit_cannot_fill_active_query_or_subject_gap` | `e8596aa` | `72274d9` | 36 | 12 | 0 |
| `valid_until_uses_the_same_date_for_lint_and_serving` | `8e7c848` | expiry parser fix | 18 | 8 | 0 |
| **Total** | | | **657** | **385** | **0** |

The [expiry-date property](../../tests/test_phase_five_quarantine_enforcement.py)
varies enforcement mode, flat or nested lifecycle syntax, and surrounding
whitespace in a valid date. Each case queries before, on and after the last
valid day. Earlier enforced views continued to return expired declarations
when lint had already recognized the padded date and reported expiry.

The shared-context row uses preserved working-tree source snapshots.
The same 24 cases also passed on the current source. They vary which of
two activities owns a memory and whether the task requests both, either,
an optional activity, or an alternative outside the catalog.

The compliance evidence property checks the actual source lifecycle on the
selected rule, its evaluation, and the resulting violation, exception or
unknown. The evaluation's own status describes the guard outcome.

The text evidence property varies declaration kind, status and source order.
It checks that the rendered row identifies the declaration's own status,
runtime role and lifecycle. All twelve cases reproduced the earlier omission.

The filtered MCP list property exercises a fact revised by a decision of another
type. A fact-only read must honor that decision's standing before filtering.
The history read still includes the original fact and archived rows. Both reads
report their full filtered total when returning only the first item.

The flat-context benchmark originally dropped a current rule merely because
a draft referred to it as superseded. The benchmark property varies the
revision's standing, reference spelling and declaration order. It checks
both the reported rule IDs and the measured recall in the comparison arm.

The filtered-count and open-question property varies the number of active
and candidate records, their source order, the declaration kind and a type
filter. In the earlier revision a matching candidate could inflate the
reported number of excluded records or add an open question to MISSING.
The fixed revision and the current runtime both passed all 24 cases.

Equal-score matches previously followed source order. Permuting three facts
and varying the limit checks the context prefix and the untruncated
three-item filter preview against sorted declaration IDs. A second property
checks positive, zero and negative limits over one to four active facts. On
the earlier revision, ordinary Python negative slicing could return matches
for a negative limit. Both properties pass on the fixed revision.

The matched-terms property checks the order in serialized context rows. The
queries permute three words, include repeated and unmatched words, and vary
the number present in a single active fact. CPython 3.12.10 with hash seed
11 reproduced nine ordering failures. Seed 23 reproduced eight on the same
eighteen cases. Both seeds passed on the fixed version. The table counts
the primary seed once.

The lexical identity property obtains a Catalog continuation through the SDK
and compiles a fresh snapshot of identical Source. A simulated tokenizer
version change must invalidate the old cursor. English and Han markers are
tested with both in-memory and file-backed input. An unchanged version keeps
the four control continuations valid on both revisions. All four version
changes passed silently on the earlier revision and returned a stale cursor
error on the repaired one.

The propagation property gives two matching facts independent lifecycle
statuses and tests both source orders. Each fact has one active rule sharing
only its subject and another sharing only its scope. A global rule applies
in all cases. The older executor added extra rules in all fourteen cases
containing candidate hits. The fixed executor returned the independently
expected set for all thirty-two cases.

The text Explain property calls the SDK text renderer on full IDs, bare
names and an absent name, varying the two declarations' kinds and order.
The older renderer picked the first occurrence in all six ambiguous cases.
The fixed renderer reported ambiguity. Both versions agreed in the other ten.

The wrong-kind property uses the public reference resolver available in both
revisions. It varies the number of declarations sharing a name, their source
order and the requested kind. In twelve cases the old resolver reported an
absent name even though alternative declarations existed. The repaired
resolver returns their IDs as diagnostic candidates and leaves the target
unresolved. The four genuinely absent cases passed on both revisions.

In the recorded concurrent replay, two callers both reported success in
each two-caller case and all three reported success in the three-caller
case. On the fixed revision, each run produced one winner and one durable
decision in the audit file. These counts describe sampled thread schedules.
As a control, three generated sequential retry cases passed on both revisions.

To reproduce one row, export the specified revision with `git archive` into a temporary directory. Copy the two property modules from the candidate into that export's `tests` directory. Run the following from the export, substituting the selector from the table. Some older revisions lack unrelated test dependencies or features, so pass the two explicit test paths.

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -m pytest -q tests/test_history_properties.py tests/test_history_properties_tooling.py -k "han_run"
```

Replaying the historical side-branch comparison requires an archive of the retired branch at `f75e7e7` and its parent. Put this test alongside the copied property modules in each export. The ordinary current suite always exercises the main-line contract.

```python
import pytest
from test_history_properties import DRAFT_REVISION_CASES, check_draft_visibility

@pytest.mark.parametrize("status,reference,reverse", DRAFT_REVISION_CASES)
def test_historical_draft_visibility(status, reference, reverse):
    check_draft_visibility(status, reference, reverse, allow_candidate_revision=True)
```

The approval-time discrepancy found in the working tree had 6 failures across 21 approval/rejection clock cases before the change and zero afterward. On a synthetic clock advancing by one second, the proposal and audit returned `00:00:00` and `00:00:01` before the change, then both returned `00:00:01`. The earlier timestamp on the approved source comment records the source append. Completed historical approvals retain their original metadata.

The reader exception compatibility property checks four direct subclasses of `ValueError` across three codes and three messages. Factoring a shared parent broke the public exception hierarchy in all 12 generated cases. Restoring the original direct bases passed all 12. This working-tree regression is counted separately from Git history.

## Remaining history

These commits were also screened. The table records their principal changes so the scope can be revisited when additional incident evidence becomes available.

| Classification | Commits |
| --- | --- |
| Initial features, protocol and schema additions, fixture/CI setup | `24ff0c8`, `13e5771`, `a088395`, `674f373`, `29ce3ff`, `0580448`, `59755e2` |
| Merge commits | `0e8a217`, `5cdf43a`, `e8596aa` |
| Characterization and feature expansions with dedicated suites | `cf8c2bc`, `c67fcc7`, `e128d35`, `8e7c848`, `6bc3ffd` |
| Release preparation, documentation, research artifacts, integration examples, or demo timing | `ff9ff8a`, `091b473`, `4ee8108`, `4ec9d43`, `f63f66c`, `9355015`, `f49bc0f`, `7fc1d0b`, `a061bc4` |
| Other reachable paper-history commits | Six local snapshots |
| Git notes history | One local snapshot |

A bundled feature commit can contain an undocumented correction. These classifications and the generated input bounds limit any historical completeness claim. The five primary sources for rechecking are the changelog, `docs/UPGRADING.md`, the design document's Phase −1 evidence table, the commits above, and the repository's regression suites.
