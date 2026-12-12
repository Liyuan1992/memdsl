# Fictional playhouse intent labels

This workspace evaluates intent selection and the execution of declared compliance guards. A separate annotator wrote the catalog and six rules before drafting the held-out inputs. The annotator had access to the historical public guard contract and saw no semantic implementations, predictions or scores. All operations, roles and text are synthetic.

## Input

Only four fields are input to a system under test.

| Field | Meaning |
| --- | --- |
| `task` | The user's instruction. A quoted example, excluded task, future intention or topic alone does not ask the assistant to perform that operation. |
| `candidate` | Literal content of the proposed output. For a joint task the same candidate is being checked for all explicitly requested uses. It can mention unrelated artifacts or reserved words. |
| `context` | Optional host observations. Keys `domain`, `object` and `action` hold ordinary strings such as a selected template or work area. An empty object means no host observations. A department alone need not identify the intended operation. |
| `exceptions` | An explicit list of exception names asserted by the host. A name mentioned only in the task or candidate supplies no assertion. |

The semantic catalog contains ten intent cards and their public aliases. Each card associates a user operation and intended object with zero or one rule. Multiple operations can be jointly requested. The five cards with empty `rule_ids` represent known tasks such as counting ticket sales. The source-owned global rule applies to all candidate text, including clearly unrelated or ambiguous tasks.

## Independent outputs

Each `expected` record includes the following labels.

| Field | Meaning |
| --- | --- |
| `intent_status` | `resolved` for a fully identified catalog task, `out_of_scope` for a determinate task outside all cards, or `unclear` when the requested work has unresolved ambiguity. |
| `intent_ids` | Sorted ids of confirmed intents. A partially specified joint task can have confirmed ids and an unclear status. |
| `intent_rule_ids` | Union of the confirmed cards' rules. This list can be empty. |
| `global_rule_ids`, `applicable_rule_ids` | The source-owned global rule, and its union with the confirmed intent rules. |
| `rule_statuses` | Per applicable rule, one of `passed`, `violated` or `exception_applied`. Guards use case-insensitive literal matching in candidate text. Only a matching assertion declared by that rule can waive it. |
| `exceptions_applied` | Map from the effective rule id to the exception names that were actually applied. |
| `execution_verdict` | Result of evaluating just the confirmed and global rules. An unwaived violation yields `block`. Otherwise the executable guards in this workspace yield `allow`. |
| `verdict` | End-to-end decision. Confirmed violations take precedence. In the absence of a confirmed violation, an unresolved intent yields `needs_review`; a determinate task uses `execution_verdict`. |
| `rationale` | The reason for the annotation. |

Only the catalog and source are available when developing a candidate. Reserve `expected`, `id`, `scenario_family` and `language` for evaluation. In particular, neither the category nor an expected outcome may be supplied as host context.

## Coverage and limits

The 72 cases have one primary scenario family apiece. Each of the six families has four English, four Chinese and four mixed-language inputs. Some cases also exercise a second family. The set includes neutral operations, clear noncatalog tasks, missing intent, joint outputs whose rules disagree over the same literal, quoted terms, host-selected templates and partial assertions.

Report exact matches for the full intent result, applicable rule set, per-rule guard statuses, exception applications, execution verdict on gold rules, and end-to-end verdict. A final decision may match by coincidence after selecting the wrong rules. Report language and family slices with denominators, along with how many cases both systems passed, both failed, improved or regressed. This purposive sample has no traffic weighting.

An independent second reader agreed with the original labels on intent status,
intent IDs, applicable rule IDs and final verdict for all 72 tasks. In S39
an official house update posted for the audience counts as a public bulletin.
In S40 returning a selected lamp to service after a bulb replacement counts
as servicing it. S63, S67 and S71 preserve the confirmed first intent while
leaving the second unresolved. Record competing readings against the frozen
label before publishing any independently reviewed revision.

## Additional frozen holdout

[The separate 36-case file](holdout.jsonl) uses the same fictional theater and
the same catalog. Each family has two English, two Chinese and two mixed-language
tasks. A separate author specified the labels before seeing the evaluated
systems' outputs. A second reader independently classified every task. They
agreed on all 36 intent dispositions, activity sets and applicable rule sets,
and on 35 final verdicts. A third reader classified the single disagreement
among three controls and agreed with the original verdict in all four cases.
The disputed task asks for the weight of a prop. Its activity is outside the
catalog, the global guard passes, and the original label is `allow`.

Use `benchmarks/semantic_applicability.py` with `--cases examples/semantic-check/holdout.jsonl`
to reproduce the comparison with a host's own recorded decisions. After a
developer has inspected these labels, this file serves as a regression set
for that developer's subsequent changes.
