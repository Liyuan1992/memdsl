# Runtime invariants and finite model checks

These arguments apply to a finite, fixed input workspace and to a fixed
view context, including its date. Identical declaration IDs can denote
different source occurrences. Object membership below refers to occurrences.
The executable checks use small fictional records.

## Identity and revision authority

Let `D` be the declarations and `C(r)` the multiset of declarations with
the exact full ID `r` when `r` is qualified, or the exact name `r` otherwise.
An empty or invalid reference resolves to nothing. The compiler's full-ID and
name indexes each insert the occurrence once. Lookup returns a declaration
only in the branch `len(C(r)) == 1`. The suffix lookup on a missing qualified
ID supplies diagnostic candidates and never sets the resolved declaration.
This proves exact resolution even when two types use the same name.

Let `G` consist of resolved, unique-source revision edges with active
sources. A revision edge `u → v` lies on a cycle of `G` iff there is a
positive-length path `v →* u` or `v = u`. For distinct endpoints,
concatenating the edge and the return path constructs a closed walk.
Removing repeated segments from the return path produces a simple cycle
through that edge. Conversely, removing that edge from its cycle gives a
return path. A self-edge is its own cycle. In report mode a `supersedes`
edge of `G` can suppress its target exactly when its endpoints do not belong
to the same cyclic component. The diagnostic graph also includes inactive sources and can
report additional cycles.

The compiler finds these components by a depth-first traversal followed by a
traversal of the reversed graph in decreasing finish-time order. Contract
each strongly connected component into one vertex. The contraction is
acyclic because a cycle between components would merge them. For an arc
`A → B` between components, the largest finish time in `A` exceeds the
largest in `B`. A traversal reaching `A` first must finish `B` before
finishing its root in `A`. A traversal reaching `B` first cannot reach `A`
from `B`, so it finishes `B` first. Consequently the largest remaining
finish time belongs to a source component in the remaining condensation
graph. A reversed traversal from it reaches exactly that component after
assigned vertices have been skipped. Induction on the remaining component
count proves the partition. Keeping non-singletons and singleton self-loops
selects the cyclic components. Inside each selected component, the smallest
vertex lies on a simple cycle. Enumerating simple paths from it in sorted
neighbor order must eventually find a closing edge.

## View classification and retrieval

A path-backed workspace can read the same physical file through several
logical inputs. A set of target hashes alone loses which input referred to
which target. In a three-file fixture, two distinct targets remained present
when the third input redirected from the first to the second. The old reload
signature stayed equal and the warm service returned the old multiplicity.
The current signature records the logical-to-target bindings as well as the
target inventory. Relative schema paths are interpreted at the manifest path
used by the loader. Explicit file arguments participate even if their suffix
differs from the extension used for directory discovery. A path-backed
workspace using aliases can therefore invalidate a cursor created with the
earlier signature format. The [source-binding properties](../tests/test_source_bindings.py)
check the warm and fresh reads against each other. Concurrent modifications
spanning the observation interval can still require another bounded reload.

For a regular enforced view, the ordered decision chain classifies each
source occurrence once by its first true condition, ending in an unconditional
provisional lane. This partitions input occurrences into authoritative,
provisional, quarantined and excluded. The authoritative branch explicitly
requires the active status. The workspace-blocking branch partitions by
readability, sending readable occurrences to quarantine and the rest to
excluded. For a report view, `current` splits by active status and excluded is
its occurrence complement. Each construction conserves the total number of
source occurrences.

For a searchable declaration `d`, let `Q` be the distinct query tokens,
`T(d)` its distinct search tokens, and `S(d)` denote a routable subject hit.
The lexical scorer has positive score iff
`Q ∩ T(d) ≠ ∅` or `S(d)`. Its confidence bonus is conditional on an already
positive score. Compilation adds one posting per distinct token in `T(d)`.
The union of postings for `Q` and the routable-subject postings, intersected
with the eligible search pool, is therefore precisely the positive set. The
join orders matched terms by their first occurrence in the query. Sorting
active and provisional hits independently, then slicing each, prevents any
provisional score from displacing an active result when their pools and
authority inputs are fixed.

For CONFLICT, a selected source must have unique identity. A reference is
emitted iff its compiled outgoing relation is `conflicts_with` and the
resolved target ID belongs to the selected set. Unresolved or
strict-visibility-rejected references have no target ID. Iterating qualifying
edges by declaration ordinal preserves the spelling, order, and multiplicity
of valid source references. Before this check, `symbol:pear` could appear as
a conflict when only `fact:pear` existed. A bare `pear` could also appear
when both `fact:pear` and `goal:pear` existed.

## Pagination

Fix the source, view, query parameters and serialization, and forbid changes
between page requests. For resolved lists define the rank `R = n − offset`.
For Trace define `R = (nodes − node_offset) + (edges − edge_offset)`. The
cursor embeds the old offsets plus the number of emitted items in each
dimension. New offsets therefore select disjoint consecutive slices of the
original sequences. A successful page with a continuation emits at least
one item, so `0 ≤ R' < R`. Since `R` is a natural number, continuation
terminates after at most the initial rank in nonempty pages. When no item
fits, the list returns `budget_limited` when its error envelope fits and
raises a byte-budget error otherwise. Trace raises its byte-budget error.
Exact compact UTF-8 size checks bound the returned page, including
its cursor. The complete-page check matters because removing a cursor can
make a complete final page smaller than a partial one.

The [SMT-LIB model](proofs/pagination.smt2) checks the integer transitions in
`fitting_prefix` and the list/Trace offsets. Under the monotone-prefix
assumption, exponential search brackets the maximal prefix and bisection
retains it while strictly decreasing the bracket width. Nonempty continuation
pages strictly decrease the remaining item count. Run
`z3 docs/proofs/pagination.smt2` for the five negated obligations. All return
`unsat`. Removing the nonempty-page condition gives a satisfying example
with one edge remaining and no items returned. Serialization and runtime
branch selection are checked separately by the executable tests.

Two ordinary source records used to give a resolved list of two available
items, zero returned items and an identical continuation on retry. A two-node
Trace could likewise report zero nodes and edges while asking the caller to
continue. A Catalog page has a separate existing contract. If the envelope
fits but no item fits, it explicitly tells the caller to increase its budget
or narrow its filters; the fixed-budget progress theorem above concerns list
and Trace.

## Guard evaluation and deterministic sampling

For eligible declarations with unique IDs, the compliance evaluator examines
every applicable active constraint, including every global one. There is no
retrieval limit in this loop. Let `V` be the violations and `U` the unknowns
it records. By exhaustive case analysis of the final decision, the verdict is
`block` when `V` is nonempty, `needs_review` when `V` is empty and `U` is
nonempty, and `allow` when both are empty. Permuting otherwise independent
rules preserves existence of a violation or unknown, hence this verdict.

For two declarations with equal kind, name, module and normalized fields,
sorted-key canonical serialization produces the same byte sequence. Hashing
those bytes yields the same content hash. For any fixed pair of valid content
and policy hashes, the sampling bucket is a deterministic function of their
ASCII serialization, reduced modulo 100. Its range is exactly bounded by
`0 ≤ bucket < 100`. The implication uses equal inputs and makes no converse
claim about distinct inputs or uniform distribution.

## Review decisions and retries

For a single pending proposal with a well-formed ledger, let A be the
original approval's target, actor, force flag and audit fields. Assume
cooperating writers use the same store lock, replacements are atomic,
appended audit rows are intact and other writers preserve the source block.
New approvals persist A and a marker in a private pending-proposal header.
Their state transitions are:

```text
(no intent, no block, no decision, pending)
  → (A, no block, no decision, pending)
  → (A, block at A.target, no decision, pending)
  → (A, block at A.target, approve(A,t), pending)
  → (no intent, block at A.target, approve(A,t), approved(t))
```

Before the block exists a retry may choose a different valid decision.
Once the block exists, approval and rejection both consult the recorded
target. One exact marked block identifies the committed approval, and
a conflicting marked block prevents finalization. Recovering the decision
therefore preserves A across approval at a different target, or rejection.
The last step copies the persisted decision time. A retry before the audit
append may record a later decision time. Older proposals with no intent
or audit event need their original target for marker-only recovery.
Reject has the analogous two-step
sequence `reject(t) → rejected(t)` without a target append. A recorded
opposite decision is replayed by the entry-point check before any new
decision. Under the single-lock assumption, ordering concurrent calls by
their lock ownership reduces this last property to the sequential case.
These arguments require a retry to finish; they impose no time bound on
recovery. The generated tests exercise the normal, retry and racing paths
on a temporary filesystem. See [the historical property inventory](baselines/history-properties.md).

The [executable recovery model](proofs/review_recovery_model.py) enumerates
two targets, two actors, two force states and two audit-field values, and
closes the reachable states under interruption after every individual write.
It checks source uniqueness, original approval attribution, consistency with
rejection and terminal metadata. Disk failure during an audit append,
out-of-band replacement and power-loss persistence are outside this model.

The [SMT induction](proofs/review_recovery.smt2) checks initialization and
each durable transition for one pending proposal. Tickets, targets, actors,
metadata and markers have arbitrary cardinality. The transition predicates
inspect marker presence at the recorded target. The strengthened invariant
relates the model's first physical write to its pending intent and recorded
decision. Nine negated obligations are unsatisfiable; three successful
traces and three counterexamples to the older protocol are satisfiable.
The same lock, intact-block and complete-write assumptions apply.

### Concurrent submissions of the same content

An earlier implementation admitted this sequence. One caller loaded a workspace
and validated a proposal. A second caller submitted and auto-approved the same
content before the first caller staged it. The first caller found the approved
proposal in the store, checked for its content in the workspace loaded before
approval, and staged a second proposal. The resulting store contained both an
approved proposal and a pending proposal for the same declaration.

Consider cooperating submissions to the same store using the same schema,
normalized content and authoritative workspace paths. Assume successful file
operations, a valid ledger, and no rejection, removal or replacement of the
winning content during the interval in question. Both submission routes check
for duplicates before validation and again under the store lock immediately
before staging. Order the operations that stage a proposal by acquisition of
that final lock. After the first stage, the next caller's check finds either
the pending proposal or an approved proposal. For the approved case, it reloads
the target workspace from the authoritative paths while still holding the lock
and sees the matching content. Both branches skip staging. Induction gives
at most one new proposal during this interval. An approval whose content
has subsequently been removed permits a new submission. An in-memory checkout
with no authoritative paths cannot establish the current contents of a file.

The [overlapping submission tests](../tests/test_review.py) force a second caller
to finish after the first loads the workspace or after it validates. They
cross these two schedules with a pending or auto-approved winner, policy or
no policy for the other caller, and path input or a preloaded workspace with
paths. All 16 combinations return the winning ID and leave one proposal. Two
additional cases check the effect of retaining or removing the approved content.
The argument assumes every writer honors the same lock and covers successful
submission. Independent file edits and crashes partway through a write need
their own recovery analysis.

## Executable checks

Run from the checkout with the project interpreter.

```console
python -m pytest -q tests/test_semantic_invariants.py
python -c "import runpy; runpy.run_path('tests/test_semantic_invariants.py')['check_revision_components'](4)"
```

| Property | Input domain exercised |
| --- | --- |
| Cyclic components and witness validity | Every directed graph on three labeled nodes, including loops. The second command checks all 65,536 four-node graphs against an independent reachability closure. |
| Authoritative supersedes | 324 graphs with two identities, two lifecycle choices per identity and three possible revision labels for each ordered pair. |
| View partition | 150 views covering five lifecycle statuses per occurrence, duplicate or distinct identity and three enforcement modes. |
| Conflict identity | 45 target decisions varying the two candidate kinds, their selection, and five reference forms. An additional strict-linking example checks visibility, order and duplicate references. |
| List progress and byte limit | 84 combinations of Latin or Han claim text, byte budget and count limit, following continuations to completion or an explicit budget result. |
| Trace progress and byte limit | 97 byte budgets on a two-node cycle, checking every returned page. |
| Verdict composition | All 27 ordered triples of passing, unknown and violated global constraints. |
| Content hash and sampling | All six permutations of three fields and three whitespace/comment separators. |

## Scope of the proofs

An in-memory compiled handle shares its declaration objects with its source
workspace. A caller can compile a declaration whose claim is `peach`, then
assign `pear` to the original declaration's claim field. The handle's
declaration now says `pear` while its lexical index still has the original
token. Recompiling updates the index. The retrieval proof assumes the caller
recompiles after editing in-memory source objects.

The models cover the input sets specified in each section. The public grammar,
custom schema validation, policy routing, review recovery, filesystem
concurrency, CLI serialization, MCP transport and release artifacts have further
regression tests. A complete formal model for those surfaces and for the full
workspace-v3 Edge contract remains open. The arguments concern program
semantics. The factual truth of an authored declaration requires its own evidence.

## Independent explicit Edge histories

Consider a v3 workspace with uniquely resolved, structurally valid Edge records,
active endpoints, valid active events with unique IDs, and uniquely resolved
replacement Edges. Hold the endpoint declarations, Edge records and their IDs
fixed. First take offset-aware ISO-8601 event times that denote distinct
instants at the parser's microsecond precision.

For each Edge `e`, project the time-ordered event sequence onto events targeting
`e`. Call that sequence `H(e)`. If it is empty, the compiled status is the
initial status. Otherwise it is the status assigned by the final action.

| Final action | Compiled status |
| --- | --- |
| `confirm` | `active` |
| `dispute` | `disputed` |
| `retract` | `retracted` |
| `supersede` | `superseded` |

To prove this, start with zero events. The compiler copies the Edge lifecycle
and has an empty applied history. For the induction step, append a valid event
with a strictly later time. Resolution puts it in the group for exactly one
Edge. Each action assigns its status independently of the old status. The loop
appends the event to the applied history and records its ID and timestamp.
`supersede` also records the replacement ID. No other Edge's projection
changes. The loop updates local variables and the copied lifecycle dictionary;
it only reads the endpoint declarations. Induction gives both the final-status
formula and preservation of each earlier event. Under the stated endpoint and
resolution assumptions, the authoritative-edge index includes exactly those
Edges with final status `active`. A valid later confirmation can therefore
reactivate a retracted Edge while preserving its earlier retraction.

Offset-aware events compare by their instants, with canonical event ID breaking
ties. The original timestamp spelling remains available in the history. Before
this comparison, confirmation at April 2, 00:00 +08:00 and a later retraction at
April 1, 18:00 UTC were replayed in reverse order. The first instant is April 1,
16:00 UTC. The erroneous ordering left the Edge active.

For a history that also contains zone-less timestamps, the compiler first
orders by timestamp text, event ID, path and line. Records with no declared
offset and structurally invalid records keep their positions. The valid
offset-aware records occupy the remaining positions in instant order.
This defines a deterministic order for mixed histories without assigning
a timezone to an unspecified timestamp. The temporal induction above assumes
comparable instants; it makes no temporal claim across an unspecified offset.

The executable model enumerates two independently addressed Edges, four actions
and lengths zero through three. That gives `1 + 8 + 64 + 512 = 585` schedules.
Two assignments of initial status and two physical document orders yield 2,340
compiler/model comparisons. Each compares the complete projected history,
statuses, last-event metadata, authoritative incoming and outgoing indexes,
and endpoint fields. The replacement Edge stays present throughout.
Another 32 input permutations cover unequal offsets, equal instants,
unspecified offsets and a malformed timestamp.

```console
python -m pytest -q tests/test_edge_lifecycle_properties.py
```

## Opt-in applicability and confirmed execution

Fix a source snapshot, resolved view, task, candidate and explicit exception
assertions. Let R contain its readable, uniquely identified, active
authoritative constraints. Let G be the IDs of its global constraints and
H the IDs confirmed for this task. On an unblocked view with H contained
in R's IDs, the executor selects exactly the members of R with IDs in H ∪ G.
Its traversal visits the authoritative lane, checks role, lifecycle, identity
and readability, then tests membership in that union. Sorting its keys fixes
the order. An unavailable requested ID rejects the request. An unavailable
mandatory rule introduces an anonymous unknown, which precludes an allow
verdict.

The shared guard loop evaluates each selected rule with the fixed inputs.
Declared exceptions can waive a triggered rule only when the caller asserts
a matching name. A violation determines a block even if another rule is
unknown. A possible unconfirmed obligation or unresolved intent precludes
allow in the opt-in orchestration. The selection stage accepts no candidate
text, so varying the draft alone preserves the selected rules while permitting
the guard result to change. These implications also apply when replaying a
recorded host decision. The upstream model may produce a different decision
on another call. The [executor tests](../tests/test_confirmed_compliance.py)
and [applicability tests](../tests/test_applicability.py) exercise these
boundaries on synthetic workspaces.

For a local clause containing a recognized explicit choice, let B be its
nonempty finite set of branches. For each b in B let I(b) be the set of
positively recognized activities in that branch. For each recognized
action/object pair, intersect the rule sets of the catalog entries still
possible in its domain. Let R(b) be the union of these guaranteed rules
across the branch's action/object pairs. The confirmed activities from this clause are the
intersection of I(b) over B. A source-visible rule in the intersection of
R(b) over B may run even while the particular activity is undecided.
Membership in this intersection entails membership in R(b) for any branch
the user subsequently chooses. Adding an alternative intersects with one more
set and can only remove previously guaranteed IDs. An unrecognized branch
contributes an empty set. Global rules and independently requested clauses
retain their own authority. This argument concerns the identified branches.
It does not prove that a natural-language sentence has been parsed correctly.
The independent two-branch test enumerates 16 assignments of rule sets and
nine ordered pairs of known or unknown activities for each assignment.
The [SMT model](proofs/alternatives.smt2) compares the intersection with
universal quantification over possible choices. It also checks the implication
after a third branch is added and exhibits a model in which taking the union
would impose a rule absent from the chosen branch.

For a host decision, let C be the set of confirmed activity IDs and P the
set of possible IDs. The open alternatives are P ∖ C. For any T ⊆ C,
(P ∪ T) ∖ C = P ∖ C by membership in the set difference. The explicit
uncertainty flag and diagnostics for unavailable IDs are separate inputs.
The order of submitted IDs can change the recorded host-input digest.
Execution and normalized decision fields depend only on their membership.
The [host confirmation model](proofs/host_confirmation.smt2) checks the
identity and disjointness, then supplies a counterexample to treating any
nonempty P as ambiguous. The [generated property](../tests/test_host_intent_properties.py)
checks the public result with two catalogued activities and one unknown ID.

A recorded host decision is bound to the canonical encoding of its protocol
version, source fingerprint, resolved view ID, task, catalog and observations.
Reordering JSON object keys preserves the encoding. Changing any of these
values to one with a different encoding changes the request digest under the
usual SHA-256 collision-resistance assumption. A caller able to replace a
record can also compute a new digest, so its provenance depends on the host.
For an accepted record, replay changes only the declared activity dispositions
and provenance in the original observations. Draft text and exception
assertions are independent executor inputs. The [replay tests](../tests/test_recorded_intent.py)
vary these inputs, the requesting principal and the source, and exercise the
same draft checks through the CLI and SDK.

## Literal string lists

For an ordinary built-in Python string, the list shortcut admits a nonempty,
comma-separated list of quoted strings. Outside quotes the only separators
it skips are space, tab, CR and LF. Inside quotes each unit is either a
literal code point other than quote or backslash, or a backslash followed by
quote, backslash, slash, `n` or `t`. The first code point determines the
unit's length. This fixes the position of each unescaped closing quote and
the closing bracket. Comments, trailing commas and additional DSL escapes
continue through the ordinary tokenizer.

By induction on these units, the DSL and the non-strict JSON decoder emit
identical code points. Both copy a literal unchanged, including control
characters, and apply the same mapping for the five admitted escapes. By
induction on commas, both therefore emit the same ordered list. The number
of source line advances is exactly the number of literal LF characters in
the matched range because no admitted escape contains a physical LF.
The shortcut keeps a token at each bracket with its original value and line.
In a value position it consumes the same range. In a position that rejects
the opening bracket it yields the same public error. At the next token the
ordinary parser resumes with the same source position and line. Repeating
this argument covers multiple admitted lists, including inside ordinary
nested lists, assuming sufficient memory and stack space.

The optimization tests the input type before probing its characters.
Subclasses retain the ordinary tokenizer and its order of character
comparisons. The [public parser properties](../tests/test_parser_string_lists.py)
include a subclass that counts across the whole buffer and one that
observes comparisons on indexed characters.

## Candidate budgets and recall

Fix an unchanged, authorized view, task and project. Candidate eligibility,
scores and the total order by descending score and ascending ID are
independent of the requested limit. BM25 uses the strictly positive task
postings as its eligible set. A project-only term cannot insert a member.
In the default anchored ranking the relative-score floor compares against
the first accepted score, and the gap check compares against the preceding
accepted score. Neither comparison depends on the eventual length. By
induction on accepted rows, increasing the limit preserves every ID and score
in the shorter result, in the same order. A limit of zero returns the empty
prefix. This property concerns successful reads on the same view.

There is also a limit on what any ranking can retrieve. For task i let Nᵢ
be its pool size, Pᵢ its known positive count and Fᵢ its known negative
count. With a maximum of k results per task, every ranking has at most
H = Σ min(k, Nᵢ − Fᵢ) hits, and misses at least
M = Σ max(0, Pᵢ − k) positives. Thus micro-averaged recall, when defined,
is at most H/(H+M). Under freely assignable unknown labels this is tight:
keep the known positives first and make exactly enough remaining eligible
rows positive to fill unused slots, up to the available unknowns. The
construction attains both extrema at once. The bound concerns candidate
retrieval; rule execution has a separate denominator. The
[integer model](proofs/candidate_budget.smt2) checks both inequalities and
the simultaneous construction for each task.

## Ordering compiled declarations

For finite input with parser-supported fields, sorting declarations in stable
ID groups gives the same sequence of occurrences as one stable sort on
`(id, source category, normalized file, line, field digest)`. Any pair with
different IDs is ordered by the first component in both traversals. Inside an
ID group the full keys order the pair identically. Equal full keys retain
their input order because insertion into each group follows the input and the
sort is stable. This covers every pair, including distinct occurrences with
equal fields. The legacy first-occurrence lookup is built in input order.
The [compiler test](../tests/test_compiler.py) checks object identity for all
120 permutations of a fixture containing both kinds of ties.
The [pair-order model](proofs/compile_order.smt2) represents each component
by its rank in the finite input and checks the comparator for arbitrary ranks.

## Reconfiguring the paths on a live service

The file-state signature normalizes and deduplicates root paths. The loader
preserves repeated roots, so one source file can produce multiple occurrences.
For a nonempty single-declaration file, configurations `[p]` and `[p, p]`
give the same signature and respectively one and two loaded occurrences.
The service now binds its cache entry to the exact path sequence passed to
that load. The [reconfiguration property](../tests/test_snapshot_query_properties.py)
changes multiplicities on both service implementations and compares with
an independent fresh load after each change.

## Physical line numbers in source

For a built-in string, immediately before scanning offset `i`, the lexer
line is one plus the number of LF characters at offsets below `i`. At
offset zero the count is zero. Whitespace and call-like atoms count the
LFs they consume. A comment stops before LF, and a plain atom excludes LF.
Single punctuation consumes none. Packed lists count their consumed source
slice. For a quoted value the two delimiters contain no LF, and the raw
interior accounts for every other consumed character. Counting it before
decoding includes a real LF after a backslash, while the source spelling
backslash followed by the letter n advances zero lines. Each case therefore
preserves the invariant. A line recorded for the next declaration or the
opening quote of an unterminated string refers to its physical source line.

The [segment model](proofs/lexer_lines.smt2) checks the induction step on
arbitrary nonnegative counts. It produces a witness for the old escaped-LF
omission and for counting decoded newlines. The [parser properties](../tests/test_parser_string_lists.py)
exercise both declarations and diagnostics, including nested list positions.

## Action and object binding in coordinated tasks

Assume each positive clause names one unambiguous catalog action and one
object, no alias spans the conjunction, and the host supplies no overriding
slots. For a sequence of such clauses, the confirmed activities are the set
of the stated pairs. An empty union contains no pairs. Appending one clause
adds exactly its pair and preserves every existing member. For alternatives
the selector intersects the resulting branch sets. A pair that occurs only
by crossing two clauses cannot become an obligation shared by the branches.

The [membership model](proofs/coordinated_intents.smt2) checks the induction
step for one arbitrary pair and supplies a witness against pooling verbs and
objects first. The [public API property](../tests/test_applicability.py)
crosses two verbs with two objects, three conjunctions, both catalog orders
and candidate text that violates one of the four available rules. Shared
verbs, shared objects, and an alias containing the conjunction have separate
controls. The model assumes the clauses have already been correctly identified.

For a matched catalog name starting at source offset `s`, a conjunction at
relative offsets `[i, j)` occupies `[s+i, s+j)` in the task. The selector
protects exactly these occurrences. The first character of `和纸` therefore
does not suppress a later `以及`. A separate regression checks that
`museum: stamp card and file slip` retains its opening domain when two
domains have the same filing activity. A later explicit domain selects
that item's local scope. The properties evaluate each available guard to
catch a missing binding that would downgrade a block to review.

For explicit alternatives, each branch inherits the opening `domain:` unless
it names its own domain. A structured domain from the host takes precedence.
At a recognized separator the selector checks the owners of catalog names
covering that occurrence. Adding a name owned only by a different domain
leaves the separator visible. An unknown activity within a named domain
supplies no positive evidence for the domain's other activities.

The [scoped-choice model](proofs/scoped_choices.smt2) proves the owner filter
by induction over covering names and exhibits a counterexample when the
filter uses only positions. It also checks local scope inheritance and the
empty guarantee on an unknown branch. It assumes normalized, correctly
matched names and a recognized domain header. The public API tests exercise
those assumptions with English and Chinese alternatives, lists, name
collisions across domains, both catalog orders and individual guard outcomes.

For a recognized conditional with an unobserved predicate, a rule is
guaranteed if independent work requires it or both feasible branches
require it. An omitted alternative contributes an empty branch. Rule
membership is calculated even when distinct activities share a guard.
The [conditional model](proofs/conditional_tasks.smt2) checks membership
for both predicate outcomes and gives a witness against pooling obligations.
It assumes the host or selector has identified the clause boundaries.

The same proof file checks the arithmetic used to skip vocabulary comparisons.
Nonoverlapping matching blocks consume at most the multiset intersection of
the strings. That intersection also fits in the shorter string. Either bound
can discard a pair below the similarity threshold after prefix matching.
Generated tests compare qualifying scores and reasons with the reference
matcher, including Unicode, repeated characters and long prefix matches.

The [revision model](proofs/revised_tasks.smt2) considers membership of one
rule after a recognized task withdrawal. A global rule survives, as does any
rule still required by an independent active task. The model gives witnesses
for two faulty implementations. Retaining every mentioned task keeps a
withdrawn obligation, and clearing all rules of the withdrawn task can drop
a shared obligation. With an unobserved exception and no alternative work,
only obligations independent of that branch hold in both possible worlds.
These statements assume that the host has identified the correction and its
target. Interpreting arbitrary natural-language corrections is outside the
model.

When a task withdraws exactly one of several requests without naming it, a
shared obligation can still be mandatory. For example, if two independent
requests both require a receipt, either remaining request requires a receipt.
The [support count proof](proofs/partitive_support.smt2) generalizes this to
removing exactly `k` occurrences from a known list. An obligation is guaranteed
precisely when more than `k` occurrences support it. Two occurrences can refer
to the same activity. Counting distinct activity IDs loses that information.
The [projection proof](proofs/retraction_projection.smt2) checks that removing
a named activity twice has the same effect as removing it once in each possible
world. The [generated tests](../tests/test_partitive_retractions.py) compare
the local selector's required rules and memories with explicit enumeration.
These results assume a resolved list of requests and the specified withdrawals.

The [feasible activity model](proofs/feasible_activities.smt2) checks membership
of one rule or context reference. Each feasible outcome contributes the union of
its activities' references. The intersection across outcomes retains exactly
the mandatory references in this model. Adding a feasible outcome can only
remove a mandatory reference. Filtering once against a fixed reader's view
commutes with intersection over a nonempty family. Two outcomes can share
all catalog activities and still differ on whether external work is involved.
These claims assume the host has supplied the feasible outcomes.

The [cycle search model](proofs/cycle_search.smt2) checks the cut used to prune
finished vertices in a sorted depth-first search. While a prefix is active, a
finished vertex has no edge back to the root, and steps from the finished set
that avoid the active prefix stay in that set. The two checks give the base and
induction step for finite paths. Exhaustive small-graph tests compare emitted
witnesses with the lexicographically first simple cycle.

The [query conflict model](proofs/conflict_selection.smt2) treats the two
endpoints of a resolved conflict as eligible ranked guidance or context hits.
With their relative active ranks fixed, inserting provisional matches anywhere
preserves their conflict when each lifecycle has its own result budget. A
shared budget of two loses the conflict when one provisional match precedes
both active hits. The [historical regression](../tests/test_history_properties.py)
also checks the endpoint lifecycles and declaration order in the public query.
The proof assumes stable source resolution and stable relative active scores.

An empty catalog outcome alone cannot distinguish a withdrawn task from an
unresolved one. The [empty activity model](proofs/confirmed_no_activity.smt2)
gives a guard-clean example where those outcomes require different final
verdicts. Explicit host confirmation can resolve the first. A violated global
guard still blocks, and an unavailable source still sends a clean draft to
review. The [replay tests](../tests/test_confirmed_no_activity.py) check
these properties against the actual SDK and CLI.

An activity record preserves membership. A host checking whether two distinct
work items were created also needs object identities and evidence of creation.
The [delivery identity model](proofs/delivery_identity.smt2) gives records
that agree on activity membership and disagree on the exact delivery count.
It also demonstrates why a duration has to be attached to the requested
artifact and why an incomplete register can establish a lower bound.

Consider a visible supporting memory and two independently requested choices.
It is present in every combination exactly when at least one of the choices
requires it in all of its alternatives. If neither choice guarantees the
memory, choosing a missing branch from each gives a combination without it.
This argument applies to any finite number of independent choices. Correlated
choices require evaluation over their actual feasible combinations. A rule
reference and a memory reference with the same spelling remain distinct.
The [shared context model](proofs/shared_context.smt2) proves the two-choice
identity and gives counterexamples for discarding correlation or role.

With a complete ordered history, withdrawing the first occurrence in a scope
preserves the order and multiplicity of every occurrence in other scopes.
For an empty history the statement holds directly. A leading occurrence in
the selected scope disappears under either outside projection. A leading
occurrence in another scope stays in place and the induction hypothesis
applies to its tail. The [ordered scope model](proofs/scoped_activity_order.smt2)
checks all three cases and gives a two-occurrence counterexample for global
deletion. The host supplies the scope and occurrence order as inputs.
