"""Optional, offline intent selection before deterministic compliance checking.

The catalog describes tasks and refers to existing source IDs. A host may
provide observed task metadata or a reviewed interpretation as a TaskIntent.
Candidate output, quoted instructions and guard outcomes do not supply intent.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter, OrderedDict, defaultdict, deque
from itertools import chain
from dataclasses import asdict, dataclass, field, replace
from functools import cache
from typing import Mapping, Optional, Tuple

from memdsl._wire import canonical_bytes, digest_json
from memdsl.compliance import execute_confirmed_constraints
from memdsl.view import ResolvedView, _readable, resolve_view


CATALOG_VERSION = "memdsl.intent_catalog.example.v1"
_SLOTS = ("domain", "action", "object")
_QUOTED = re.compile(r'''"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|`[^`\n]*`|「[^」\n]*」|(?<!\w)'[^'\n]*'(?!\w)''')
_REPORTED_QUOTE = re.compile(
    r"(?:^|(?<=[:;.。；!?！？\n]))\s*(?:(?:the|this|that|a) "
    r"(?:(?!(?:and|or|must|shall|should|can|then)\b)[a-z][a-z-]* ){0,3}"
    r"(?:poster|sign|label|note|notice|message|instruction) (?:reads|says|said|mentions(?: the (?:phrase|words?))?)|"
    r"(?:旧|原先的|(?:前|上)(?:一)?批次的)?(?:工单|指示|海报|告示|标签|纸条|标牌|便签|通知)(?:上面|上)?(?:写着|印着|注明))"
    r"\s*:?\s*(?:" + _QUOTED.pattern + r")(?=\s*(?:[,;.。；!?！？\n]|$))", re.I)
_PART = re.compile(r"[;.。；!?！？\n]|\b(?:but|instead(?!\s+of\b)|then|also)\b"
                   r"|\band\s+(?=(?:maybe|perhaps|possibly)\b)|(?:和|以及)(?=也许|或许|可能)"
                   r"|而是|然后|另外|同时|并且", re.I)
_SENTENCE = re.compile(r"[;.。；!?！？\n]+(?!\s*(?:otherwise\b|else\b|否则))", re.I)
_IF = re.compile(r"\b(?:(?:only\s+)?if|unless)\b|如果|只有|若|除非", re.I)
_THEN = re.compile(r"\bthen\b|,\s*(?:then\b|那么|则|就|才)?|那么|则|就|才", re.I)
_ELSE = re.compile(r"\botherwise\b|\belse\b|否则", re.I)
_MAYBE = re.compile(r"\b(?:maybe|perhaps|possibly)\b|也许|或许|可能", re.I)
_NO_ACTION = re.compile(r"(?:都不做|都不要|一个也不|什么也不|neither\b|do neither\b|do nothing\b)", re.I)
_COMMON = r"(?:in (?:both cases|either case)|either way|whatever happens|regardless of (?:that|the outcome))\b|无论如何|不管怎样"
_COMMON_INTRO = re.compile(r"^(?:" + _COMMON + r")\s*,?\s*", re.I)
_COMMON_JOIN = re.compile(
    r"(?:,\s*(?=(?:" + _COMMON + r"))|(?:,\s*|\s+)(?:and|but)\s+"
    r"(?=(?:always\b|" + _COMMON + r")|[^,;.?!]*\b(?:either way|in either case|in both cases)\s*$))", re.I)
_BEFORE_IF = re.compile(r"\s+\b(?:and|then)\b\s*,?\s*(?=\b(?:(?:only\s+)?if|unless)\b)", re.I)
_DOMAIN_INTRO = re.compile(r"^in (?:the )?([^,]+),\s*", re.I)
_ONE_OF = re.compile(r"^(?:请|再|然后|接着)?从(.+?)(?:之中|中)(?:任)?选(?:择)?(?:一项|一个|其一)$")
_PROHIBITION = re.compile(r"\s*(?:\b(?:do\s+not|don't|never|avoid)\b|不要|不用|无需|不必)", re.I)
_EXCLUDED = re.compile(r"\b(?:instead\s+of|rather\s+than)\b|而不是|而非", re.I)
_CHOICE = re.compile(r"\bor\b|或者|还是", re.I)
_AND = re.compile(r"\band\b|以及|和", re.I)
_LEADING_CONJUNCTION = re.compile(_AND.pattern + r"|且", re.I)
_EXCLUDED_ASIDE = re.compile(r"\(\s*(?:" + _EXCLUDED.pattern + ")", re.I)
_CONNECTOR = re.compile(f"(?P<choice>{_CHOICE.pattern})|(?P<conjunction>{_AND.pattern})|(?P<comma>[,、])", re.I)
_NON_ASSERTION = re.compile(
    r"\b(?:not|never|avoid|without|don't|do not|if|hypothetically)\b"
    r"|不要|不用|无需|不必|并非|假设|如果|而非", re.I)
_REQUESTED_OBJECT = re.compile(
    r"(?:\b(?:i|we) (?:need|want|would like)|\bplease (?:give|send) me)"
    r"(?: (?:an?|the|some))? $|(?:想要|需要|我要|来)(?:一[张份个本])?$")
_CORRECTION = re.compile(r"^(?:correction|更正|纠正|改正)\s*[:,]\s*|^(?:scratch that|算了)\s*,\s*|"
                         r"^(?:改为|改成|改做|换成)", re.I)
_WITHDRAW = re.compile(r"(?:(?:on second thought|after reconsideration|actually),\s*|(?:想了想|再想想)[, ]*)?"
                       r"(?:please\s+|请)?(?:temporarily\s+|暂时|先)?"
                       r"(?:\b(?:cancel|retract|revoke|skip|withdraw)\b|取消|撤销|收回|撤回|跳过)\s*", re.I)
_NAMED_REFERENCE = re.compile(r"(?:(?:only )?(?:(?:the|my|that|this) )?(?:instruction|request|step|task) "
                              r"(?:to|for) (.+)|(?:只)?(.+?)的(?:要求|指令|请求|任务))", re.I)
_POINTED_WORK = re.compile(r"(?:(?:that|this) (.+?) of (?:the |an? )?(.+)|"
                          r"(.+?)(?:这|那)(?:一)?(?:项|个|次)(?:安排|任务|操作|要求|指令))", re.I)
_UNIT = r"(?:one|step|task|request|instruction)"
_QUALIFIED_ONE = re.compile(
    r"(?:(?:exactly |just |only )?(?:one|1)(?: (?:job|task|step|request|instruction|item))?"
    r"|(?:仅|只|恰好)?[一1][个项件条步](?:任务|指令|工作)?)"
    r"\s*(?::|[—–]|,\s*(?:(?:specifically|namely|that is|i mean)\b|具体|也就是|指的是|即))"
    r"\s*[:,]?\s*(.+)", re.I)
_PARTITIVE = re.compile(
    r"(?:(?:exactly |just |only )?one of (?:them|(?:the|these|those|my|our) "
    r"(?:(?:previous|earlier|preceding|prior|last) )?(?:(two|three|four|five|six|seven|eight|nine|[0-9]+)"
    r"(?: (?:tasks|steps|requests|instructions|items))?|(?:tasks|steps|requests|instructions|items)))"
    r"|(?:恰好|仅|只)?(?:其中|(?:上述|前面|这|那)([两二三四五六七八九]|[0-9]+)[个项条步](?:任务|要求|指令)?(?:之中|中)(?:的)?)"
    r"(?:任意)?(?:一[项条个步]|其一))", re.I)
_KEEP_REST = re.compile(r"(?:(?:(?:i|we)(?: will|'ll) (?:still )?(?:do|complete)|keep|retain) "
                        r"(?:the )?(?:other(?: one| tasks?)?|others|remaining (?:tasks?|ones?)|rest)"
                        r"|(?:the )?(?:other(?: one| tasks?)?|others|rest) (?:still (?:stands?|appl(?:y|ies))|remains?)"
                        r"|(?:其余|其他|另一)(?:的)?(?:一?[项个条步]|任务)?(?:仍然|仍|继续)?(?:照做|照常(?:执行)?|保留|执行))", re.I)
_PREVIOUS = re.compile(r"(?:it|(?:this|that)(?: " + _UNIT + r")?|(?:(?:the|my|our) )?(?:last|previous|preceding) " + _UNIT +
                       r"|(?:我|我们)?(?:刚才|先前|之前)的(?:任务|指令|要求|请求)|"
                       r"(?:前一|上一|刚才这|刚才那|刚才的这|这|那)(?:一)?(?:项|个|条|步)(?:任务|指令|要求|请求)?)"
                       r"(?: for now)?", re.I)
_ALL_PREVIOUS = re.compile(r"(?:all (?:the |my |our )?(?:earlier|previous|preceding|prior) "
                           r"(?:steps|tasks|requests|instructions)|(?:前面|此前|上述|之前)(?:的)?(?:所有|全部)"
                           r"(?:任务|指令|要求|请求)|(?:前面|此前|上述|之前)([一二两三四五六七八九]|[0-9]+)项(?:任务|指令|要求)?)", re.I)
_PASSIVE_WITHDRAWAL = re.compile(r"^(.+?)(?:\s+(?:are|were) (?:all )?(?:cancelled|canceled|withdrawn)|"
                                 r"(?:全部|均|都)?(?:作废|取消|撤销))\s*$", re.I)
_RECONSIDER = re.compile(r"^(?:wait,?\s*)?(?:i|we) (?:may|might) have (?:meant|intended)\s+|"
                         r"^(?:等等[, ]*)?(?:我|我们)(?:也许|可能)(?:原本)?想(?:说|让你)\s*", re.I)


def _strings(value, name):
    if not isinstance(value, (tuple, list)) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"{name} must be a sequence of nonempty strings")
    return tuple(dict.fromkeys(item.strip() for item in value))


@dataclass(frozen=True)
class TaskIntent:
    """Host input only. Positive confirmations cannot waive mandatory rules."""

    domain: str = ""
    action: str = ""
    object: str = ""
    scopes: Tuple[str, ...] = ()
    subjects: Tuple[str, ...] = ()
    confirmed_intent_ids: Tuple[str, ...] = ()
    possible_intent_ids: Tuple[str, ...] = ()
    confirmed_rule_ids: Tuple[str, ...] = ()
    confirmed_memory_ids: Tuple[str, ...] = ()
    uncertain: bool = False
    out_of_scope: bool = False
    provenance: str = ""

    def __post_init__(self):
        for key in (*_SLOTS, "provenance"):
            if not isinstance(getattr(self, key), str):
                raise ValueError(f"{key} must be a string")
        if len(self.provenance) > 160 or any(ord(c) < 32 for c in self.provenance):
            raise ValueError("provenance must be a short single-line host label")
        for key in ("scopes", "subjects", "confirmed_intent_ids", "possible_intent_ids",
                    "confirmed_rule_ids", "confirmed_memory_ids"):
            object.__setattr__(self, key, _strings(getattr(self, key), key))
        if type(self.uncertain) is not bool or type(self.out_of_scope) is not bool:
            raise ValueError("intent dispositions must be boolean")


@dataclass(frozen=True)
class _ConfirmedNoActivity(TaskIntent):
    """The host attests that no requested work remains."""

    def __post_init__(self):
        super().__post_init__()
        if self.confirmed_intent_ids or self.possible_intent_ids or self.uncertain or self.out_of_scope:
            raise ValueError("confirmed no activity conflicts with another activity disposition")


_DECISION_VERSION = "memdsl.intent_decision.v1"
WORLD_RECORD_VERSION = "memdsl.feasible_activities.v2"
ORDERED_ACTIVITIES_VERSION = "memdsl.ordered_activities.v1"
CONFIRMED_NO_ACTIVITY_VERSION = "memdsl.confirmed_no_activity.v1"
_LEGACY_WORLDS = "host.feasible_activities.v1"
_WORLD_VERSIONS = (_LEGACY_WORLDS, WORLD_RECORD_VERSION, CONFIRMED_NO_ACTIVITY_VERSION)
_INTENT_FIELDS = {"confirmed_intent_ids", "possible_intent_ids", "uncertain", "out_of_scope"}


def intent_request_id(view: ResolvedView, task: str, *, catalog, observations: TaskIntent) -> str:
    """Identify the inputs a trusted host used to interpret a task before seeing a draft."""
    return digest_json([_DECISION_VERSION, view.context.source_fingerprint, view.view_id,
                        task, catalog, asdict(observations)])


def replay_intent(view: ResolvedView, task: str, *, catalog, observations: TaskIntent, record) -> TaskIntent:
    """Apply a host's recorded activity interpretation to the matching request."""
    if isinstance(record, dict) and record.get("schema_version") in (*_WORLD_VERSIONS, ORDERED_ACTIVITIES_VERSION):
        return _replay_worlds(view, task, catalog, observations, record)
    if not isinstance(record, dict) or set(record) != {"schema_version", "request_id", "decision"}:
        raise ValueError("invalid recorded intent envelope")
    if record["schema_version"] != _DECISION_VERSION:
        raise ValueError("unsupported recorded intent version")
    if record["request_id"] != intent_request_id(view, task, catalog=catalog, observations=observations):
        raise ValueError("recorded intent belongs to a different request or view")
    decision = record["decision"]
    if (not isinstance(decision, dict) or set(decision) - (_INTENT_FIELDS | {"provenance"})
            or not isinstance(decision.get("provenance"), str) or not decision["provenance"].strip()
            or not any(decision.get(k) for k in _INTENT_FIELDS)):
        raise ValueError("recorded intent requires a host disposition and provenance")
    return replace(observations, **decision)


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _han(char):
    return "\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff" or "\U00020000" <= char <= "\U0003134f"


def _word(char):
    return char == "_" or (char.isalnum() and not _han(char))


def _phrase_spans(text, phrase):
    """Locate entire aliases; Han literals can delimit each other without spaces."""
    left = text.find(phrase)
    while left != -1 and phrase:
        right = left + len(phrase)
        if not (left and _word(phrase[0]) and _word(text[left - 1])) and not (
            right < len(text) and _word(phrase[-1]) and _word(text[right])
        ):
            yield left, right
        left = text.find(phrase, right)


def _contains(text, phrase):
    return bool(phrase) and next(_phrase_spans(text, phrase), None) is not None


@dataclass(frozen=True)
class _Card:
    id: str
    aliases: dict
    rules: tuple
    memories: tuple

    @property
    def references(self):
        return {("rule", ref) for ref in self.rules} | {("memory", ref) for ref in self.memories}


def _catalog(raw):
    if raw is None:
        return {}, ()
    if not isinstance(raw, Mapping) or raw.get("schema_version") != CATALOG_VERSION:
        raise ValueError("unsupported applicability catalog version")
    entries = raw.get("intents")
    if not isinstance(entries, (tuple, list)):
        raise ValueError("catalog intents must be a sequence")
    cards = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("invalid intent catalog entry")
        key = entry.get("id")
        if not isinstance(key, str) or not key.strip() or key in cards:
            raise ValueError("catalog requires distinct nonempty intent IDs")
        aliases = {}
        for slot in _SLOTS:
            names = _strings([entry.get(slot)], slot) + _strings(entry.get(slot + "_aliases", ()), slot)
            aliases[slot] = tuple(dict.fromkeys(_normal(name) for name in names))
        cards[key] = _Card(
            key, aliases, _strings(entry.get("rule_ids"), "rule_ids"),
            _strings(entry.get("memory_ids", ()), "memory_ids"))
    return cards, _strings(raw.get("global_rule_ids", ()), "global_rule_ids")


def _world_record(view, task, catalog, observations, worlds, out_of_scope, provenance, version):
    if version not in _WORLD_VERSIONS:
        raise ValueError("unsupported feasible-activities record")
    if not isinstance(worlds, (tuple, list)) or not worlds:
        raise ValueError("supply at least one feasible activity list")
    if type(out_of_scope) is not bool or not isinstance(provenance, str) or not provenance.strip():
        raise ValueError("supply a boolean scope disposition and a source for the interpretation")
    if observations is None:
        observations = TaskIntent()
    if (not isinstance(observations, TaskIntent) or isinstance(observations, _ConfirmedNoActivity)
            or observations.confirmed_intent_ids or observations.possible_intent_ids
            or observations.uncertain or observations.out_of_scope):
        raise ValueError("supply observed context separately from the activity interpretation")
    if catalog is None:
        raise ValueError("a feasible-activities record requires an intent catalog")
    cards, _ = _catalog(catalog)
    if any(key != key.strip() for key in cards):
        raise ValueError("world activity IDs cannot contain surrounding whitespace")
    outcomes = set()
    for world in worlds:
        outside = out_of_scope
        if version != _LEGACY_WORLDS and isinstance(world, dict):
            if set(world) != {"activities", "outside"} or type(world["outside"]) is not bool:
                raise ValueError("an annotated world requires activities and a boolean outside flag")
            world, outside = world["activities"], world["outside"]
        if not isinstance(world, (tuple, list)) or not all(isinstance(k, str) and k in cards for k in world):
            raise ValueError("each world must be a list of known activity IDs")
        if out_of_scope and (world or not outside):
            raise ValueError("world contradicts the out-of-scope interpretation")
        outcomes.add((tuple(sorted(set(world))), outside))
    no_activity = version == CONFIRMED_NO_ACTIVITY_VERSION
    if no_activity and (len(worlds) != 1 or outcomes != {((), False)}):
        raise ValueError("confirmed no activity requires a single empty world with outside false")
    choices = {frozenset(keys) for keys, _ in outcomes}
    out_of_scope = all(not keys and outside for keys, outside in outcomes)
    certain = frozenset.intersection(*choices)
    possible = frozenset.union(*choices) - certain

    def required_in_every(attribute):
        return set.intersection(*(_refs(cards, world, attribute) for world in choices))

    ordered = sorted(outcomes)
    encoded = ([list(keys) for keys, _ in ordered] if version == _LEGACY_WORLDS else
               [{"activities": list(keys), "outside": outside} for keys, outside in ordered])
    source = {"schema_version": version, "worlds": encoded, "out_of_scope": out_of_scope, "provenance": provenance}
    decision = {"provenance": "feasible-activities/" + digest_json(source),
                "confirmed_intent_ids": sorted(certain), "possible_intent_ids": sorted(possible),
                "uncertain": len(outcomes) > 1 or (not certain and not out_of_scope and not no_activity),
                "out_of_scope": out_of_scope}
    observed = replace(observations, confirmed_rule_ids=sorted(
        set(observations.confirmed_rule_ids) | required_in_every("rules")))
    if version == _LEGACY_WORLDS:
        # The original example bound its derived rules and only inferred shared rule IDs.
        source["envelope"] = {"schema_version": _DECISION_VERSION, "decision": decision,
                              "request_id": intent_request_id(view, task, catalog=catalog, observations=observed)}
    else:
        base = intent_request_id(view, task, catalog=catalog, observations=observations)
        source["request_id"] = digest_json([base, source])
        observed = replace(observed, confirmed_memory_ids=sorted(
            set(observations.confirmed_memory_ids) | required_in_every("memories")))
    interpretation = replace(observed, **decision)
    if no_activity:
        interpretation = _ConfirmedNoActivity(**asdict(interpretation))
    return source, interpretation


def record_worlds(view, task, *, catalog, worlds, out_of_scope=False, provenance, observations=None,
                  schema_version=WORLD_RECORD_VERSION):
    """Bind feasible activities to a task and view. CONFIRMED_NO_ACTIVITY_VERSION attests no requested work."""
    record, _ = _world_record(view, task, catalog, observations, worlds, out_of_scope, provenance, schema_version)
    return record


def _ordered_history(events, cards):
    if not isinstance(events, (tuple, list)):
        raise ValueError("each activity history must be an ordered list")
    snapshot = []
    active = OrderedDict()
    by_scope = defaultdict(deque)
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            raise ValueError("expected a requested occurrence or a withdrawal")
        event = event.copy()
        snapshot.append(event)
        withdrawal = set(event) == {"withdraw_first"}
        scope = event.get("withdraw_first") if withdrawal else event.get("scope")
        if not (withdrawal and scope is None) and not (
            isinstance(scope, str) and scope and scope == scope.strip()
        ):
            raise ValueError("each occurrence or scoped withdrawal requires an exact nonempty scope ID")
        if withdrawal:
            if not active or (scope is not None and not by_scope.get(scope)):
                raise ValueError("withdrawal has no active occurrence in its scope")
            if scope is None:
                scope = next(iter(active.values()))[0]
            del active[by_scope[scope].popleft()]
        else:
            if set(event) == {"scope", "request"} and isinstance(event["request"], str) and event["request"] in cards:
                activity = event["request"]
            elif set(event) == {"scope", "outside"} and event["outside"] is True:
                activity = None
            else:
                raise ValueError("each request requires a known catalog activity or an explicit outside occurrence")
            active[index] = (scope, activity)
            by_scope[scope].append(index)
    activities = [activity for _, activity in active.values()]
    return snapshot, {"activities": [key for key in activities if key is not None], "outside": None in activities}


def _ordered_record(view, task, catalog, observations, histories, complete, provenance):
    if complete is not True or not isinstance(histories, (tuple, list)) or not histories:
        raise ValueError("supply a complete, nonempty set of feasible histories")
    cards, _ = _catalog(catalog)
    snapshots, worlds = zip(*(_ordered_history(history, cards) for history in histories))
    no_activity = all(not world["activities"] and not world["outside"] for world in worlds)
    version = CONFIRMED_NO_ACTIVITY_VERSION if no_activity else WORLD_RECORD_VERSION
    projected, intent = _world_record(view, task, catalog, observations, [[]] if no_activity else worlds,
                                      False, provenance, version)
    source = {"schema_version": ORDERED_ACTIVITIES_VERSION, "histories": list(snapshots),
              "complete": True, "provenance": provenance}
    source["request_id"] = digest_json([projected["request_id"], source])
    return source, replace(intent, provenance="ordered-activities/" + source["request_id"])


def record_ordered_activities(view, task, *, catalog, histories, complete, provenance, observations=None):
    """Bind complete, ordered host histories to the task and view, preserving each occurrence and its scope."""
    record, _ = _ordered_record(view, task, catalog, observations, histories, complete, provenance)
    return record


def _replay_worlds(view, task, catalog, observations, record):
    if not isinstance(record, dict):
        raise ValueError("expected a feasible-activities record")
    if record.get("schema_version") == ORDERED_ACTIVITIES_VERSION:
        expected, intent = _ordered_record(view, task, catalog, observations, record.get("histories"),
                                          record.get("complete"), record.get("provenance"))
    else:
        expected, intent = _world_record(view, task, catalog, observations, record.get("worlds"),
                                        record.get("out_of_scope"), record.get("provenance"),
                                        record.get("schema_version"))
    if canonical_bytes(record) != canonical_bytes(expected):
        raise ValueError("feasible-activities record differs from its bound interpretation or request")
    return intent


def check_record(view, task, candidate, *, catalog, record, observations=None, exceptions=()):
    """Replay feasible worlds or ordered activities and apply the ordinary deterministic checks."""
    intent = _replay_worlds(view, task, catalog, observations, record)
    return check_applicability(view, task, candidate, catalog=catalog, intent=intent, exceptions=exceptions)


def _refs(cards, keys, attribute):
    return {ref for key in keys for ref in getattr(cards[key], attribute)}


def _header(text, domains):
    prefix, colon, _ = text.partition(":")
    prefix = prefix.strip()
    return prefix if colon and prefix in domains else ""


def _connectors(text, cards, host_domain):
    """Locate separators outside names belonging to the applicable domain."""
    tokens = list(_CONNECTOR.finditer(text))
    if not tokens:
        return []
    protected = {}
    domains = {d for card in cards.values() for d in card.aliases["domain"]}
    for card in cards.values():
        for aliases in card.aliases.values():
            for name in aliases:
                for inner in _CONNECTOR.finditer(name):
                    for start, _ in _phrase_spans(text, name):
                        span = (start + inner.start(), start + inner.end())
                        protected.setdefault(span, set()).update(card.aliases["domain"])
    opening = _header(text, domains)
    previous = 0
    operators = []
    for token in tokens:
        scope = host_domain or _header(text[previous:token.start()], domains) or opening
        owners = protected.get(token.span())
        if not owners or (scope and scope not in owners):
            operators.append((token.lastgroup, token.span()))
            previous = token.end()
    return operators


def _split_at(text, spans):
    parts = []
    start = 0
    for left, right in spans:
        parts.append(text[start:left])
        start = right
    parts.append(text[start:])
    return parts


def _options(text, operators, comma_list):
    choices = [span for kind, span in operators if kind == "choice"]
    if comma_list:
        separators = [span for kind, span in operators if kind == "comma"]
        # The comma immediately before an explicit "or" closes the same
        # option. Other list separators delimit alternatives on their own.
        for left, right in choices:
            previous = len(text[:left].rstrip()) - 1
            if (previous, previous + 1) in separators:
                separators.remove((previous, previous + 1))
                left = previous
            separators.append((left, right))
        choices = sorted(separators)
    return _split_at(text, choices)


def _task_text(task):
    source = unicodedata.normalize("NFKC", task)
    unquoted = _QUOTED.sub(" ", _REPORTED_QUOTE.sub(" ", source))
    # An excluded parenthesis ends at its matching close, even when it
    # contains parentheses of its own. Retain the following task text.
    depth = 0
    kept = []
    for i, char in enumerate(unquoted):
        if depth:
            depth += (char == "(") - (char == ")")
        elif char == "(" and _EXCLUDED_ASIDE.match(unquoted, i):
            depth = 1
            kept.append(" ")
        else:
            kept.append(char)
    return "".join(kept), bool(depth)


def _tentative_groups(body):
    parts = re.split(r",\s*(?=(?:" + _MAYBE.pattern + r"|要么))", body)
    groups = []
    choices = []
    for part in parts:
        if part.startswith("要么"):
            choices.extend(part[2:].split("要么"))
        elif match := _MAYBE.match(part):
            work = part[match.end():].strip()
            if choices and _NO_ACTION.match(work):
                choices.append(None)
            else:
                groups.append((work, None))
        else:
            groups.append((part,))
    if choices:
        groups.append(tuple(choices))
    return groups


def _conditional_groups(body):
    condition = _IF.search(body)
    if condition is None:
        if alternate := _ELSE.match(body):
            return [(None, body[alternate.end():].strip())]
        return _tentative_groups(body)
    leading = body[:condition.start()].strip()
    branches = _ELSE.split(body[condition.end():], maxsplit=1)
    tail = branches[0]
    if _IF.search(tail) or (len(branches) > 1 and (_IF.search(branches[1]) or _ELSE.search(branches[1]))):
        return [(None, "")]  # The extent of a nested condition needs host interpretation.
    if condition.group() == "除非" and not leading and len(branches) == 2 and not _THEN.search(tail.rstrip(" ,")):
        return [(None, branches[1].strip(" ,;"))]
    delimiter = _THEN.search(tail)
    if not leading:
        if delimiter is None:
            return [(None, "")]
        work = tail[delimiter.end():]
    elif leading.endswith(",") and delimiter and tail[delimiter.start()] == ",":
        # An inserted condition, e.g. "the next task, if ready, is to file it".
        work = leading.rstrip(" ,") + " " + tail[delimiter.end():]
    else:
        work = leading
    return [(work.strip(" ,;"), branches[1].strip(" ,;") if len(branches) > 1 else None)]


def _independent_parts(sentence):
    # A second conditional within a prefix conditional may be nested. Leave it
    # together so the conditional parser can abstain on its unknown scope.
    coordinated = [sentence] if _IF.match(sentence) else _BEFORE_IF.split(sentence)
    for phrase in coordinated:
        split = [m.span() for m in _COMMON_JOIN.finditer(phrase)
                 if not (_IF.match(phrase) and phrase[m.end():].startswith("always "))]
        yield from _split_at(phrase, split)


def _affirmed_clauses(text, cards, host_domain):
    clauses = []
    domains = {name for card in cards.values() for name in card.aliases["domain"]}
    heading = _header(text, domains)
    if heading and text.partition(":")[2].strip():
        text = text.partition(":")[2].strip()
    scope = host_domain or heading
    for part_index, part in enumerate(_PART.split(text)):
        part = _normal(part)
        operators = _connectors(part, cards, scope)
        choices = [span for kind, span in operators if kind == "choice"]
        comma_list = choices and (any(part[:left].rstrip().endswith(",") for left, _ in choices)
                                  or "、" in part or re.search(r"\beither\b", part, re.I))
        commas = [span for kind, span in operators if kind == "comma" and part[span[0]] == ","]
        paired = part.startswith("要么")
        phrases = [part] if comma_list or paired or _ONE_OF.fullmatch(part) else _split_at(part, commas)
        for phrase in phrases:
            affirmed = _normal(_EXCLUDED.split(phrase, maxsplit=1)[0])
            # A comma may leave the conjunction attached to a new domain
            # header. Resolve the explicit header before inheriting the old one.
            leading = _LEADING_CONJUNCTION.match(affirmed)
            if leading and not _header(affirmed, domains):
                after = affirmed[leading.end():].lstrip()
                if _header(after, domains):
                    affirmed = after
            if affirmed and not _PROHIBITION.match(re.sub(r"^(?:please\s+|请)", "", affirmed)):
                local = operators if affirmed == part else _connectors(affirmed, cards, scope)
                if one_of := _ONE_OF.fullmatch(affirmed):
                    items = one_of[1]
                    options = _split_at(items, [span for _, span in _connectors(items, cards, scope)])
                elif paired:
                    options = [opt or "" for group in _tentative_groups(affirmed) for opt in group]
                else:
                    options = _options(affirmed, local, comma_list)
                optional = False
                for i, option in enumerate(options):
                    if maybe := _MAYBE.match(option.lstrip()):
                        option = option.lstrip()[maybe.end():].strip()
                        options[i] = option
                        optional = True
                    if _NON_ASSERTION.search(option):
                        for kind, (left, right) in _connectors(option, cards, scope):
                            if kind == "conjunction" and _PROHIBITION.match(option, right):
                                option = option[:left]
                                break
                        options[i] = "" if _NON_ASSERTION.search(option) else option
                if any(options):
                    if optional:
                        options.append("")
                    if heading:
                        options = [heading + ": " + opt if opt and not _header(opt, domains) else opt
                                   for opt in options]
                    clauses.append((part_index, options))
    return clauses


def _match_slots(card, observed, header, matching_name):
    slots = {}
    for slot in _SLOTS:
        aliases = card.aliases[slot]
        if observed[slot]:
            if observed[slot] not in aliases:
                return {}
            slots[slot] = ("host", observed[slot])
        elif slot == "domain" and header:
            slots[slot] = ("task", header)
        else:
            alias = matching_name(aliases)
            if alias:
                slots[slot] = ("task", alias)
    return slots


def _clause_intents(cards, clause, observed):
    header = _header(clause, {d for card in cards.values() for d in card.aliases["domain"]})
    if header:
        clause = clause.partition(":")[2].strip()
    scope = observed["domain"] or header

    @cache
    def matching_name(aliases):
        return max((name for name in aliases if _contains(clause, name)), key=len, default="")

    matches = {key: slots for key, card in cards.items()
               if not scope or scope in card.aliases["domain"]
               if (slots := _match_slots(card, observed, header, matching_name)) and ("object" in slots or "domain" in slots)}
    objects = {key: slots["object"][1] for key, slots in matches.items() if "object" in slots}
    # A longer compound explains its embedded name, except at a separate occurrence.
    objects = {key: name for key, name in objects.items() if not any(
        long != name and _contains(long, name) and not _contains(clause.replace(long, " "), name)
        for long in objects.values())}
    groups = {}
    for key, name in objects.items():
        slots = matches[key]
        if "action" in slots:
            action = slots["action"][1]
        elif _REQUESTED_OBJECT.search(clause.partition(name)[0]):
            action = ""
        else:
            continue
        groups.setdefault((action, name), set()).add(key)
    affirmative, ambiguous, references = set(), set(), set()
    for keys in groups.values():
        keys = {key for key in keys if "domain" in matches[key]} or keys
        if len(keys) == 1:
            affirmative.update(keys)
        else:
            ambiguous.update(keys)
        references.update(set.intersection(*(cards[key].references for key in keys)))
    explained = {objects[key] for key in affirmative}
    ambiguous.update(key for key, name in objects.items() if name not in explained)
    if not objects:
        ambiguous.update(matches)
    return affirmative, ambiguous, references, matches


def _scoped_parts(cards, parts, observed):
    if len(parts) > 1 and ":" in parts[0] and not observed["domain"]:
        domains = {name for card in cards.values() for name in card.aliases["domain"]}
        opening = _header(parts[0], domains)
        if opening:
            return [part if not part or _header(part, domains) else opening + ": " + part for part in parts]
    return parts


def _coordinated_intents(cards, option, observed):
    parts = _conjuncts(option, cards, observed) if _AND.search(option) else [option]
    decisions = [_clause_intents(cards, part, observed) for part in parts]
    # A shared verb or noun still belongs to the whole phrase.
    if len(decisions) == 1 or all(
        any(all(slot in slots and slots[slot][0] == "task" for slot in ("action", "object"))
            for slots in matches.values()) for _, _, _, matches in decisions
    ):
        return decisions
    return [_clause_intents(cards, option, observed)]


def _local_intents(cards, clauses, host):
    confirmed, possible, shared_refs, evidence = set(), set(), set(), {}
    observed = {slot: _normal(getattr(host, slot)) for slot in _SLOTS}
    matched_parts = set()
    for part_index, options in clauses or [(0, ("",))]:
        branches, branch_refs = [], []
        for option in _scoped_parts(cards, options, observed):
            branch, refs = set(), set()
            branches.append(branch)
            branch_refs.append(refs)
            if not option and len(options) > 1:
                continue
            for affirmative, ambiguous, references, matches in _coordinated_intents(cards, option, observed):
                branch.update(affirmative)
                refs.update(references)
                # A standalone domain hint can seed host review. An unknown
                # alternative cannot add every activity from its inherited domain.
                possible.update(k for k in ambiguous if len(options) == 1 or matches[k].keys() != {"domain"})
                if matches:
                    matched_parts.add(part_index)
                for key, slots in matches.items():
                    evidence.setdefault(key, set()).update(f"{origin}:{slot}" for slot, (origin, _) in slots.items())
        common = set.intersection(*branches)
        confirmed.update(common)
        if len(branches) > 1:
            possible.update(set.union(*branches))
        shared_refs.update(set.intersection(*branch_refs))
    uncovered_part = bool(matched_parts and {part for part, _ in clauses} - matched_parts)
    return confirmed, possible - confirmed, shared_refs, evidence, uncovered_part


def _mark(mapping, key, reason):
    mapping.setdefault(key, set()).add(reason)


@dataclass
class _InstructionGroup:
    arms: tuple
    retired: set = field(default_factory=set)
    may_retire: set = field(default_factory=set)

    # Positive loss counts describe a single pool of jointly requested occurrences.
    losses: int = 0
    certain_losses: int = 0

    def optional(self):
        if self.losses:
            self.losses = len(self.arms)
        else:
            self.arms += (None,)

    def alternatives(self):
        # Unobserved, independent withdrawals only remove activities. The
        # two extrema determine both the intersection and the union.
        masks = [self.retired]
        if self.may_retire - self.retired:
            masks.append(self.retired | self.may_retire)
        return [(arm, mask) for arm in self.arms for mask in masks]


def _withdrawal(sentence):
    if not (_WITHDRAW.search(sentence) or _PASSIVE_WITHDRAWAL.match(sentence)):
        return None
    conditional = False
    if _IF.search(sentence):
        groups = _conditional_groups(sentence)
        if len(groups) != 1 or len(groups[0]) != 2 or None not in groups[0]:
            return None
        sentence = next((arm for arm in groups[0] if arm), "").strip()
        conditional = True
    marker = _WITHDRAW.match(sentence)
    named_sentence = sentence.removeprefix("只").removeprefix("仅")
    named_marker = marker or _WITHDRAW.match(named_sentence)
    if named_marker and (qualified := _QUALIFIED_ONE.fullmatch(named_sentence[named_marker.end():])):
        return "qualified", qualified[1], "", conditional
    if marker:
        reference, _, rest = sentence[marker.end():].partition(",")
    elif passive := _PASSIVE_WITHDRAWAL.fullmatch(sentence):
        reference, rest = passive[1], ""
    else:
        return None
    reference = reference.strip()
    partitive = _PARTITIVE.fullmatch(reference)
    kept_rest = _KEEP_REST.fullmatch(rest.strip())
    if partitive or (kept_rest and reference in ("it", "它", "一项", "一个")):
        size = next((n for n in partitive.groups() if n), "") if partitive else ""
        return "one", size, "" if kept_rest else rest, conditional
    if _PREVIOUS.fullmatch(reference):
        return "last", "", rest, conditional
    if collective := _ALL_PREVIOUS.fullmatch(reference):
        return "all", collective[1] or "", rest, conditional
    if named := _NAMED_REFERENCE.fullmatch(reference):
        return "named", named[1] or named[2], rest, conditional
    return None


def _named_edit(sentence, batches, cards, host, domain):
    """Bind a complete action/object reference to one still-effective prior instruction."""
    marker = _WITHDRAW.match(sentence)
    if not marker or _IF.search(sentence):
        return None
    reference, comma, rest = sentence[marker.end():].partition(",")
    if comma:
        rest = rest.strip()
        if correction := _CORRECTION.match(rest):
            rest = rest[correction.end():].strip()
        elif rest.endswith(" instead"):
            rest = rest[:-len(" instead")].strip()
        else:
            return None
        if not rest:
            return None
    elif reference.endswith(" instead"):
        body = reference[:-len(" instead")]
        for kind, (left, right) in _connectors(body, cards, host.domain or domain):
            if kind == "conjunction" and _POINTED_WORK.fullmatch(body[:left].strip()):
                reference, rest = body[:left].strip(), body[right:].strip()
                break
    named = _POINTED_WORK.fullmatch(reference.strip())
    if not named:
        return None
    scope = _normal(host.domain or domain)
    targets = []
    for key, card in cards.items():
        aliases = card.aliases
        if scope and scope not in aliases["domain"]:
            continue
        if named[3] is None:
            matches = named[1] in aliases["action"] and named[2] in aliases["object"]
        else:
            matches = any(named[3].startswith(verb) and named[3][len(verb):] in aliases["object"]
                          for verb in aliases["action"])
        if matches:
            targets.append(key)
    if len(targets) != 1:
        return None
    if rest:
        replacement = _affirmed_clauses(rest, cards, scope)
        confirmed, possible, _, _, unmatched = _local_intents(cards, replacement, host)
        if not confirmed or possible or unmatched:
            return None
    target, = targets
    for group in chain.from_iterable(batches):
        if not group.losses and (target in group.retired or target in group.may_retire):
            continue
        # In a deletion pool, a named instruction can be withdrawn wherever it remains.
        bound = any if group.losses else all
        if bound(arm and target in _local_intents(
                cards, _affirmed_clauses(arm, cards, host.domain), host)[0] for arm in group.arms):
            return target, rest
    return None


def _conjuncts(option, cards, observed):
    spans = [span for kind, span in _connectors(option, cards, observed["domain"])
             if kind == "conjunction"]
    return _scoped_parts(cards, _split_at(option, spans), observed)


def _requested_occurrences(batch, cards, host, *, with_keys=False):
    observed = {slot: _normal(getattr(host, slot)) for slot in _SLOTS}
    occurrences = []
    for group in batch:
        if group.losses or len(group.arms) != 1 or not group.arms[0] or group.may_retire:
            return None
        for _, options in _affirmed_clauses(group.arms[0], cards, host.domain):
            if len(options) != 1:
                return None
            for part in _conjuncts(options[0], cards, observed):
                known, ambiguous, _, matches = _clause_intents(cards, part, observed)
                if len(known) != 1 or ambiguous:
                    return None
                key, = known
                if not all(matches[key].get(slot, ("",))[0] == "task" for slot in ("action", "object")):
                    return None
                if key not in group.retired:
                    occurrences.append((key, part) if with_keys else part)
    return occurrences


def _drop_qualified(batches, phrase, conditional, cards, host):
    """A qualified withdrawal can only bind an occurrence in the requested work."""
    phrase = re.sub(r"^(?:要)?(?:撤销|撤掉|取消|收回|跳过)的(?:是)?", "", phrase).strip()
    bare = re.sub(r"^(?:the|that|this) |(?:这|那)(?:一)?[项件条个步](?:任务|指令|工作)?$", "", phrase)
    forms = (phrase, bare)
    matches = []
    for group in chain.from_iterable(batches):
        parts = _requested_occurrences([group], cards, host, with_keys=True)
        if parts is None:
            return False
        for key, _ in parts:
            aliases = cards[key].aliases
            if any(word in aliases["object"] or any(
                word in (verb + " " + obj, verb + " the " + obj, verb + obj, obj + verb)
                for verb in aliases["action"] for obj in aliases["object"]
            ) for word in forms):
                matches.append((group, key))
    if len(matches) == 1:
        group, key = matches[0]
        (group.may_retire if conditional else group.retired).add(key)
        return True
    # A collision or unknown name cannot revise the prior obligations. Flag it for review.
    return False


def _drop_one(batches, reference, conditional, cards, host):
    """Bind the partitive to a complete prior list. Count occurrences, including repetitions."""
    if not batches:
        return False
    words = ("two", "three", "four", "five", "six", "seven", "eight", "nine")
    count = str(words.index(reference) + 2) if reference in words else reference.translate(
        str.maketrans("二两三四五六七八九", "223456789"))
    begin = len(batches) - 1
    latest = batches[begin]
    if len(latest) == 1 and latest[0].losses:
        pool = latest[0]
        available = len(pool.arms) - pool.certain_losses
        if (not count or (pool.losses == pool.certain_losses and count == str(available))) and available >= 1:
            pool.losses = min(len(pool.arms), pool.losses + 1)
            pool.certain_losses += int(not conditional)
            if pool.certain_losses == len(pool.arms):
                batches.pop()
            return True
    parts = _requested_occurrences(latest, cards, host)
    # Prefer the most recent explicit list. A numerical reference can span
    # sentences. An unnumbered reference to adjacent individual instructions
    # has an unambiguous pair when there are exactly two such instructions.
    target = int(count) if count and len(count) < 9 else None
    if not count and parts and len(parts) == 1 and len(batches) == 2:
        target = 2
    while parts is not None and target and len(parts) < target and begin:
        prior = _requested_occurrences(batches[begin-1], cards, host)
        begin -= 1
        parts = None if prior is None else prior + parts
    if parts and len(parts) >= 2 and (not count or count == str(len(parts))):
        batches[begin:] = [[_InstructionGroup(tuple(parts), losses=1, certain_losses=int(not conditional))]]
        return True
    if parts is None or (len(parts) < 2 and not count):
        begin = 0
    for group in chain.from_iterable(batches[begin:]):
        group.optional()
    return False


def _revised_statements(text, cards, host):
    """Bind a revision to earlier instructions. Later requests can reinstate an activity."""
    batches = []
    domain = ""
    domains = {d for card in cards.values() for d in card.aliases["domain"]}
    unresolved = False
    withdrew = False
    after_partitive = False
    for sentence in filter(None, (_normal(s) for s in _SENTENCE.split(text))):
        if after_partitive and _KEEP_REST.fullmatch(sentence):
            after_partitive = False
            continue
        after_partitive = False
        heading = _header(sentence, domains)
        location = _DOMAIN_INTRO.match(sentence)
        if heading:
            domain, sentence = heading, sentence.partition(":")[2].strip()
        elif location and location[1] in domains:
            domain, sentence = location[1], sentence[location.end():]
        correction = _CORRECTION.match(sentence)
        if correction:
            sentence = sentence[correction.end():]
        pending = _RECONSIDER.match(sentence)
        if withdrawal := _withdrawal(sentence):
            withdrew = True
            extent, reference, sentence, conditional = withdrawal
            if extent == "qualified":
                unresolved |= not _drop_qualified(batches, reference, conditional, cards, host)
            elif extent == "one":
                after_partitive = True
                unresolved |= not _drop_one(batches, reference, conditional, cards, host)
            elif extent in ("all", "last"):
                start = -1 if extent == "last" else 0
                unresolved |= extent == "last" and not batches
                if reference:
                    count = reference.translate(str.maketrans("一二两三四五六七八九", "1223456789")).lstrip("0") or "0"
                    prior = set()
                    clear = True
                    for group in chain.from_iterable(batches):
                        for arm, retired in group.alternatives():
                            clauses = _affirmed_clauses(arm, cards, host.domain) if arm else []
                            known, maybe, _, _, unmatched = _local_intents(cards, clauses, host)
                            clear &= bool(known) and not (maybe or unmatched or len(group.arms) > 1)
                            prior.update(known - retired)
                    if not clear or str(len(prior)) != count:
                        conditional = unresolved = True
                if conditional:
                    for group in chain.from_iterable(batches[start:]):
                        group.optional()
                else:
                    del batches[start:]
            else:
                scope = host.domain or _header(reference, domains) or domain
                target_host = TaskIntent(domain=scope)
                clauses = _affirmed_clauses(reference, cards, scope)
                targets, maybe, _, _, unmatched = _local_intents(cards, clauses, target_host)
                if targets and not (unmatched or maybe):
                    for group in chain.from_iterable(batches):
                        (group.may_retire if conditional else group.retired).update(targets)
                else:
                    unresolved = True
        elif batches and (edit := _named_edit(sentence, batches, cards, host, domain)):
            target, sentence = edit
            withdrew = True
            for group in chain.from_iterable(batches):
                group.retired.add(target)
        elif correction and batches:
            batches.pop()
        elif pending:
            sentence = sentence[pending.end():]
        batch = []
        for clause in _independent_parts(sentence):
            body = _COMMON_INTRO.sub("", clause.lstrip(" ,"))
            if body:
                for arms in _conditional_groups(body):
                    scoped = tuple(domain + ": " + arm if arm and domain and not _header(arm, domains)
                                   else arm for arm in arms)
                    batch.append(_InstructionGroup(scoped))
        if not batch:
            continue
        if pending and batches:
            prior = batches.pop()
            if len(prior) == len(batch) == 1 and not (prior[0].retired or prior[0].may_retire or prior[0].losses):
                batch[0].arms = prior[0].arms + batch[0].arms
            else:
                batch = prior + batch
                for group in batch:
                    group.optional()
            unresolved = True
        batches.append(batch)
    groups = list(chain.from_iterable(batches))
    # A standalone header is a legitimate hint, even without an action.
    if groups or withdrew:
        return groups, unresolved
    return [_InstructionGroup((domain + ":" if domain else "",))], unresolved


def _retained_clauses(clauses, retired, cards, host):
    """Remove named activities before deriving shared rules or matching source triggers."""
    observed = {slot: _normal(getattr(host, slot)) for slot in _SLOTS}
    kept, unresolved = [], False
    for index, options in clauses:
        remaining = []
        for option in _scoped_parts(cards, options, observed):
            parts = _conjuncts(option, cards, observed)
            fragments = []
            for part in parts:
                known, ambiguous, _, _ = _clause_intents(cards, part, observed)
                if retired.isdisjoint(known | ambiguous):
                    fragments.append(part)
                else:
                    unresolved |= bool(ambiguous or known - retired)
            # For shared-verb shorthand, a named activity can emerge only after
            # reading the complete phrase. Abstain on a partially removed unit.
            if len(fragments) == len(parts):
                known, ambiguous, _, _ = _clause_intents(cards, option, observed)
                if not retired.isdisjoint(known | ambiguous):
                    unresolved |= bool(ambiguous or known - retired)
                    fragments = []
            remaining.append(option if len(fragments) == len(parts) else " and ".join(fragments))
        if any(remaining):
            kept.append((index, remaining))
    return kept, unresolved


def _interpret_task(task, cards, host):
    text, unresolved = _task_text(task)
    groups = []
    confirmed, possible, guaranteed, memories, signals = set(), set(), set(), set(), {}
    statements, uncertain_revision = _revised_statements(text, cards, host)
    unresolved |= uncertain_revision
    for statement in statements:
        alternatives = statement.alternatives()
        clauses_by_arm = []
        activities, references = Counter(), Counter()
        for arm, retired in alternatives:
            clauses = _affirmed_clauses(arm, cards, _normal(host.domain)) if arm else []
            if retired:
                clauses, uncertain = _retained_clauses(clauses, retired, cards, host)
                unresolved |= uncertain
            # All alternatives contribute possible activities. For a deletion pool,
            # guarantees use only the mask with all independent named withdrawals.
            count_support = not statement.losses or statement.may_retire <= retired
            if count_support:
                clauses_by_arm.append(clauses)
            if arm is None or ((retired or len(alternatives) > 1) and not clauses):
                unresolved |= arm == ""
                continue
            known, maybe, refs, evidence, uncovered = _local_intents(cards, clauses, host)
            unresolved |= uncovered or (bool(clauses) and (len(statements) > 1 or len(alternatives) > 1)
                                        and not (known or maybe or refs))
            possible.update(known | maybe)
            if count_support:
                activities.update(known)
                references.update(refs)
            for k, origins in evidence.items():
                signals.setdefault(k, set()).update(origins)
        required = statement.losses + 1 if statement.losses else len(clauses_by_arm)
        def supported(counts):
            return {key for key, count in counts.items() if count >= required}
        common = supported(activities)
        confirmed.update(common)
        shared = supported(references)
        guaranteed.update({ref for role, ref in shared if role == "rule"} - _refs(cards, common, "rules"))
        memories.update(ref for role, ref in shared if role == "memory")
        groups.append((required, clauses_by_arm))
    return groups, confirmed, possible - confirmed, guaranteed, memories, signals, unresolved


def _source_triggered(groups, words):
    def matches(clauses):
        return any(all(any(_contains(option, word) for word in words) for option in options)
                   for _, options in clauses)
    return any(sum(matches(clauses) for clauses in alternatives) >= required for required, alternatives in groups)


def _eligible_declarations(view):
    return {
        d.id: d for d in view.authoritative if d.status == "active" and
        _readable(d, view.context) and view.compiled.resolved_by_id.get(d.id) is d
    }


def visible_activity_ids(view, catalog):
    """Public catalog activities whose rule and memory references can be disclosed on this view."""
    cards, _ = _catalog(catalog)
    eligible = _eligible_declarations(view)
    rules = {key for key, d in eligible.items() if d.runtime_role == "constraint"}
    memories = eligible.keys() - rules
    return sorted(key for key, card in cards.items() if not view.blocked
                  and rules.issuperset(card.rules) and memories.issuperset(card.memories))


def select_applicability(workspace, task: str, *, catalog=None,
                         intent: Optional[TaskIntent] = None) -> dict:
    """Select visible rules and context for a task, independently of its output.

    Pass a trusted, workspace-bound ResolvedView when read permissions apply.
    Host confirmations and abstention take precedence over local inference.
    Rules missing from the catalog can still require review.
    """
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task must be nonempty text")
    if intent is not None and not isinstance(intent, TaskIntent):
        raise TypeError("intent must be a host-provided TaskIntent")
    host = intent or TaskIntent()
    cards, catalog_globals = _catalog(catalog)
    view = workspace if isinstance(workspace, ResolvedView) else resolve_view(workspace)
    if view.compiled is None:
        raise ValueError("view must be bound to a workspace")
    eligible = _eligible_declarations(view)
    rules = {key: d for key, d in eligible.items() if d.runtime_role == "constraint"}
    chosen, memories, problems = {}, {}, set()
    possible_rules = set()
    checked_cards = set()
    if host.uncertain:
        problems.add("host_uncertain")
    if view.blocked:
        problems.add("compiler_error")
    no_activity = isinstance(host, _ConfirmedNoActivity)
    direct = bool(host.confirmed_intent_ids or host.possible_intent_ids or host.confirmed_rule_ids
                  or host.out_of_scope or host.uncertain or no_activity)
    if direct:
        confirmed = set(host.confirmed_intent_ids)
        possible = set(host.possible_intent_ids) - confirmed
        evidence = {key: {"host:confirmed_intent"} for key in confirmed}
        evidence.update({key: {"host:possible_intent"} for key in possible})
    else:
        groups, confirmed, possible, shared_rules, shared_memories, evidence, unresolved = _interpret_task(task, cards, host)
        for ref in shared_memories & (eligible.keys() - rules.keys()):
            _mark(memories, ref, "catalog_context")
        for ref in shared_rules & rules.keys():
            _mark(chosen, ref, "task:all_alternatives")
        if unresolved:
            problems.add("unresolved_intent")
    if host.out_of_scope and (confirmed or possible or host.confirmed_rule_ids or host.scopes or host.subjects):
        problems.add("conflicting_host_context")
    if possible:
        problems.add("ambiguous_intent")
    publishable = set()
    for key in sorted(confirmed | possible):
        card = cards.get(key)
        if card is None:
            problems.add("unavailable_reference")
            continue
        complete = all(ref in rules for ref in card.rules) and all(
            ref in eligible and ref not in rules for ref in card.memories)
        if complete and not view.blocked:
            publishable.add(key)
        else:
            problems.add("unavailable_reference")
        if key in confirmed:
            checked_cards.add(key)
        for ref in card.rules:
            if ref in rules:
                if key in confirmed:
                    _mark(chosen, ref, "intent:" + key if complete else "confirmed_intent")
                else:
                    possible_rules.add(ref)
        if key in confirmed:
            for ref in card.memories:
                if ref in eligible and ref not in rules:
                    _mark(memories, ref, "catalog_context")
    def confirm(ref, reason):
        if ref in rules:
            _mark(chosen, ref, reason)
        else:
            problems.add("unavailable_reference")

    for ref in host.confirmed_rule_ids:
        confirm(ref, "host:confirmed_rule")
    for ref in host.confirmed_memory_ids:
        if ref in eligible and ref not in rules:
            _mark(memories, ref, "host:confirmed_memory")
        else:
            problems.add("unavailable_reference")
    for ref in catalog_globals:
        if ref not in rules or rules[ref].scope != "global":
            problems.add("unavailable_reference")
    mapped = {ref for card in cards.values() for ref in card.rules}
    unavailable = {id(d) for d in view.unauthorized}
    for d in view.compiled.declarations:
        if d.runtime_role != "constraint" or not d._potentially_active:
            continue
        if d.status == "invalid":
            problems.add("unavailable_reference")
            continue
        lane = view.lane_for(d)
        if lane == "excluded" and id(d) not in unavailable:
            continue
        if lane == "provisional":
            continue
        if rules.get(d.id) is not d:
            # The public catalog cannot establish that an unreadable, ambiguous
            # or quarantined source rule is irrelevant. Do not route on its text.
            problems.add("unavailable_reference")
            continue
        reasons = []
        if d.scope == "global":
            reasons.append("source:global")
        if d.scope and d.scope in host.scopes:
            reasons.append("host:scope")
        if d.subject and d.subject in host.subjects and view.compiled.subject_is_routable(d):
            reasons.append("host:subject")
        if d.id not in mapped and not direct:
            guard = d.fields.get("guard")
            triggers = guard.get("when_any", ()) if isinstance(guard, dict) else ()
            aliases = d.fields.get("aliases", ())
            for field_name, phrases in (("when_any", triggers), ("alias", aliases)):
                if isinstance(phrases, str):
                    phrases = (phrases,)
                if not isinstance(phrases, (list, tuple)):
                    continue
                words = [_normal(word) for word in phrases if isinstance(word, str)]
                if _source_triggered(groups, words):
                    reasons.append("task:" + field_name)
        if reasons:
            for reason in reasons:
                _mark(chosen, d.id, reason)
        elif d.id not in mapped and d.id not in chosen and not (
            (host.scopes and d.scope and d.scope not in host.scopes)
            or (host.subjects and d.subject and d.subject not in host.subjects)
        ):
            problems.add("uncatalogued_constraint")
            possible_rules.add(d.id)
    if not checked_cards and not host.out_of_scope and not no_activity and not (
        host.confirmed_rule_ids or
        any(reasons - {"source:global"} for reasons in chosen.values())
    ):
        problems.add("unresolved_intent")
    selected_scopes = set(host.scopes) | {rules[k].scope for k in chosen if rules[k].scope != "global"}
    selected_subjects = set(host.subjects) | {
        rules[k].subject for k in chosen if rules[k].subject and view.compiled.subject_is_routable(rules[k])}
    for ref, d in eligible.items():
        subject_selected = d.subject in selected_subjects and view.compiled.subject_is_routable(d)
        if ref not in rules and (subject_selected or d.scope and d.scope in selected_scopes):
            _mark(memories, ref, "source:related_context")

    doubts = problems & {"host_uncertain", "ambiguous_intent", "conflicting_host_context", "unresolved_intent"}
    intent_status = "unclear" if doubts else "out_of_scope" if host.out_of_scope else "resolved"
    return {
        "schema_version": "memdsl.applicability.v1",
        "intent_status": intent_status, "intent_ids": sorted(confirmed & publishable),
        "applicability_status": "incomplete" if problems else "complete",
        "needs_intent_resolution": bool(doubts and not problems.difference(doubts)),
        "selected_ids": sorted(chosen), "possible_ids": sorted(possible_rules - chosen.keys()),
        "memory_ids": sorted(memories), "unresolved": sorted(problems),
        "trace": {
            "view_id": view.view_id, "source_fingerprint": view.context.source_fingerprint,
            "as_of": view.context.as_of.isoformat(), "enforcement_mode": view.context.enforcement_mode,
            "host_context_sha256": digest_json(asdict(host)),
            "catalog_version": catalog["schema_version"] if catalog is not None else None,
            "catalog_sha256": digest_json(catalog) if catalog is not None else None,
            "task": _text_receipt(task),
            "route": "host_confirmed_no_activity" if no_activity else "host_confirmed" if direct else "local",
            "provenance": host.provenance,
            "possible_intent_ids": sorted(possible & publishable),
            "intent_signals": {k: sorted(evidence[k]) for k in sorted(evidence.keys() & publishable)},
            "rule_reasons": {k: sorted(chosen[k]) for k in sorted(chosen)},
            "memory_reasons": {k: sorted(memories[k]) for k in sorted(memories)},
            "coverage": {"eligible_rules": len(rules), "catalogued_rules": len(mapped & rules.keys())},
        },
    }


def _text_receipt(value):
    return {"sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(), "characters": len(value)}


def check_applicability(workspace, task: str, candidate: str, *, catalog=None,
                        intent: Optional[TaskIntent] = None, exceptions=()) -> dict:
    """Select rules on one view, execute guards, and retain a replay receipt.

    Supply exceptions only as host assertions. Raw input never supplies these
    names. Only applied assertions for visible rules are echoed in the receipt.
    """
    if not isinstance(candidate, str):
        raise ValueError("candidate must be text")
    assertions = _strings(exceptions if exceptions is not None else (), "exceptions")
    view = workspace if isinstance(workspace, ResolvedView) else resolve_view(workspace)
    plan = select_applicability(view, task, catalog=catalog, intent=intent)
    trace = plan["trace"]
    trace["candidate"] = _text_receipt(candidate)
    trace["assertions_sha256"] = digest_json(sorted(assertions))
    execution = {"verdict": "needs_review", "evaluated": [], "violations": [], "unknowns": [],
                 "conditions": [], "exceptions_applied": []}
    if not view.blocked:
        try:
            pack = execute_confirmed_constraints(
                view, task, candidate, constraint_ids=plan["selected_ids"], asserted_exceptions=assertions)
        except ValueError:
            plan["unresolved"] = sorted(set(plan["unresolved"]) | {"unavailable_reference"})
            plan["applicability_status"] = "incomplete"
            plan["needs_intent_resolution"] = False
        else:
            visible = set(plan["selected_ids"])
            execution.update(
                verdict=pack.verdict,
                evaluated=[{"id": e["id"], "status": e["status"]} for e in pack.evaluated if e["id"] in visible],
                violations=[e["id"] for e in pack.violations if e["id"] in visible],
                unknowns=[e.get("id") if e.get("id") in visible else None for e in pack.unknowns],
                conditions=[{"id": e["id"], "reason": e["reason"], "patterns_sha256": digest_json(e["matched"])}
                            for e in pack.violations if e["id"] in visible],
                exceptions_applied=[{"id": e["id"], "exceptions": e["exceptions"]} for e in pack.exceptions_applied
                                    if e["id"] in visible],
            )
    plan["execution"] = execution
    if None in execution["unknowns"]:
        plan["unresolved"] = sorted(set(plan["unresolved"]) | {"unavailable_reference"})
        plan["applicability_status"] = "incomplete"
    if execution["unknowns"]:
        plan["needs_intent_resolution"] = False
    plan["execution_status"] = "incomplete" if execution["unknowns"] or execution["verdict"] == "needs_review" else "complete"
    verdict = execution["verdict"]
    plan["verdict"] = "needs_review" if plan["unresolved"] and verdict != "block" else verdict
    return plan
