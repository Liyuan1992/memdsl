"""Read-only inventory and change impact over a caller's resolved view."""

from collections import Counter, defaultdict, deque

from memdsl._wire import fitting_prefix, json_size
from memdsl.compiler import supersession_heads
from memdsl.edge import _edge_readable
from memdsl.serving import DEFAULT_READ_MAX_BYTES, _validated_bytes
from memdsl.view import _bound_source_view, _readable, _validate_scope


def _counts(values):
    return dict(sorted(Counter(values).items()))


def _present(value):
    if isinstance(value, (list, tuple)):
        return any(_present(item) for item in value)
    return isinstance(value, str) and bool(value.strip())


def _coverage(declarations):
    result = Counter(total=0, subject=0, scope=0, source_and_quote=0,
                     source_reference=0, as_of=0, valid_until=0)
    for item in declarations:
        evidence = item.evidence or {}
        result["total"] += 1
        result["subject"] += bool(item.subject)
        result["scope"] += bool(item.scope)
        result["source_and_quote"] += _present(evidence.get("source")) and _present(evidence.get("quote"))
        result["source_reference"] += any(_present(evidence.get(key)) for key in ("source_ref", "source_refs"))
        for key in ("as_of", "valid_until"):
            result[key] += bool(item.lifecycle.get(key))
    return dict(result)


def _reachable(reverse, roots):
    """Breadth-first distances to dependents, even with cycles and shared premises."""
    depth = dict.fromkeys(roots, 0)
    todo = deque(depth)
    while todo:
        key = todo.popleft()
        for child in reverse.get(key, ()):
            if child not in depth:
                depth[child] = depth[key] + 1
                todo.append(child)
    return {key: n for key, n in depth.items() if n}


def _visible_graph(view):
    """Never resolve a duplicate by position or traverse an unreadable intermediate."""
    compiled = view.compiled
    visible = {key: item for key, item in compiled.resolved_by_id.items()
               if _readable(item, view.context)}
    dependents, conflicts = defaultdict(set), defaultdict(set)
    for item in view.authoritative:
        if item.id not in visible:
            continue
        for edge in compiled.outgoing.get(item.id, ()):
            target = edge.target_id
            if edge.status != "resolved" or target not in visible:
                continue
            if edge.relation == "depends_on":
                dependents[target].add(item.id)
            elif edge.relation == "conflicts_with" and view.lane_for(visible[target]) == "authoritative":
                conflicts[target].add(item.id)
                conflicts[item.id].add(target)
    return visible, dependents, conflicts


def audit_workspace(source, *, scope=None):
    """Count declared metadata and readable links. Presence does not verify truth."""
    _validate_scope(scope)
    compiled, view = _bound_source_view(source)
    header = {"schema_version": "memdsl.audit.v1", "ok": not view.blocked,
              "status": view.status, "enforcement": view.context.enforcement_mode,
              "as_of": view.context.as_of.isoformat()}
    if view.blocked:
        return header
    visible, dependents, conflicts = _visible_graph(view)
    records = [d for d in compiled.declarations if _readable(d, view.context)
               and (scope is None or d.scope == scope)]
    active = [d for d in records if view.lane_for(d) == "authoritative"]
    by_type = defaultdict(list)
    for item in active:
        by_type[item.kind].append(item)
    local = {d.id for d in active if d.id in visible}
    # Filter the origins, never assume an out-of-scope prerequisite is stale.
    stale = {key for key in dependents if visible[key].status != "candidate"
             and view.lane_for(visible[key]) in {"quarantined", "excluded"}}
    impacted = _reachable(dependents, stale)
    pairs = {tuple(sorted((key, other))) for key in local for other in conflicts.get(key, ())}
    return {
        **header, "records": len(records),
        "source_statuses": _counts(d.status for d in records),
        "lanes": _counts(view.lane_for(d) for d in records),
        "active_roles": _counts(d.runtime_role for d in active),
        "distinct_scopes": len({d.scope for d in active if d.scope}),
        "coverage": _coverage(active),
        "by_type": {kind: _coverage(items) for kind, items in sorted(by_type.items())},
        "links_from_active": _counts(edge.relation for key in local
                                     for edge in compiled.outgoing.get(key, ())
                                     if edge.status == "resolved" and edge.target_id in visible),
        "explicit_edges": _counts(edge.relation for edge in compiled.authoritative_explicit_edges
                                  if edge.source_id in local and _edge_readable(edge, view)),
        "review": {
            "active_conflict_pairs": len(pairs),
            "direct_inactive_dependency": sum(impacted.get(key) == 1 for key in local),
            "any_inactive_dependency": len(local.intersection(impacted)),
            "expired_without_current_revision": sum(
                scope is None or d.scope == scope for d in view._expiry_gaps()),
        },
    }


def declaration_impact(source, reference, *, max_bytes=DEFAULT_READ_MAX_BYTES):
    """Show visible current successors, conflicts and downstream review candidates."""
    _validated_bytes(max_bytes)
    compiled, view = _bound_source_view(source)
    schema = "memdsl.impact.v1"

    def failed(status):
        return {"schema_version": schema, "ok": False, "status": status}

    if view.blocked:
        return failed("compiler_error")
    ref = str(reference or "").strip()
    if not ref:
        return failed("id_required")
    resolution = compiled.resolve_reference(ref)
    if resolution.status == "ambiguous":
        matches = (compiled.occurrences_by_id if ":" in ref else compiled.by_name).get(ref, ())
        count = sum(_readable(item, view.context) for item in matches)
        return failed("ambiguous" if count > 1 else "not_found")
    root = resolution.declaration
    if root is None or not _readable(root, view.context):
        return failed("not_found")
    visible, dependents, conflicts = _visible_graph(view)
    key = root.id
    successors = supersession_heads(
        compiled, key, can_follow=lambda x: x in visible and view.lane_for(visible[x]) != "quarantined")
    distances = _reachable(dependents, [key])
    rows = []

    def add(relation, target, depth=None):
        row = {"relation": relation, "id": target, "lane": view.lane_for(visible[target])}
        if depth is not None:
            row["depth"] = depth
        rows.append(row)

    for target in successors:
        if view.lane_for(visible[target]) == "authoritative":
            add("current_successor", target)
    for target in sorted(conflicts.get(key, ())):
        add("conflicts_with", target)
    for target in sorted(distances, key=lambda x: (distances[x], x)):
        add("dependent", target, distances[target])
    for target in view.inactive_dependencies(key):
        add("inactive_dependency", target)

    header = {
        "schema_version": schema, "ok": True, "status": "ok", "id": key,
        "source_status": root.status, "lane": view.lane_for(root),
        "reasons": list(view.reasons_for(root)), "total": len(rows),
        "counts": _counts(row["relation"] for row in rows),
        "boundary": "Review dependencies against their original premises. No automatic retargeting.",
    }
    if not header["reasons"] and header["lane"] == "excluded":
        header["reasons"] = ["superseded" if root.status == "active" else "lifecycle:" + root.status]

    def payload(items):
        return {**header, "items": items, "truncated": len(items) < len(rows)}

    selected = fitting_prefix(rows, lambda items: json_size(payload(items)) <= max_bytes)
    result = payload(selected)
    if (rows and not selected) or json_size(result) > max_bytes:
        return failed("budget_limited")
    return result
