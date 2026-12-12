"""Deterministic, bounded graph Trace projection for Phase 3.

Trace walks only explicit, resolved compiler edges.  It is navigation, not a
proof system: source declarations and their evidence remain authoritative.
"""

from __future__ import annotations

from collections import deque
from typing import Dict, List, Optional, Sequence, Tuple, Union

from memdsl._wire import (
    _blocked_page, PageCursor, bounded_integer as _validated_int,
    decode_page, digest_json as _digest_json,
    encode_page, fitting_prefix, json_size as _json_bytes,
)
from memdsl.compiler import (
    RELATION_REGISTRY,
    CompiledEdge,
    WorkspaceInput,
    ensure_compiled,
)
from memdsl.model import _declaration_fields, Declaration
from memdsl.view import (
    ResolvedView,
    access_policy_readable,
    diagnostic_summary,
    resolve_view,
    _bound_source_view, _enforcement_summary,
)


TRACE_SCHEMA = "memdsl.trace.v1"
MCP_TRACE_SCHEMA = "memdsl.mcp.trace.v1"
TRACE_SCHEMA_V2 = "memdsl.trace.v2"
MCP_TRACE_SCHEMA_V2 = "memdsl.mcp.trace.v2"
TRACE_SCHEMA_EXPLICIT_EDGE = "memdsl.trace.explicit-edge.experimental.v1"
MCP_TRACE_SCHEMA_EXPLICIT_EDGE = "memdsl.mcp.trace.explicit-edge.experimental.v1"
TRACE_CONTRACT_VERSION = "memdsl.trace.phase3.v1"
EXPLICIT_EDGE_TRACE_CONTRACT_VERSION = "memdsl.trace.phase6.experimental.v1"
TRACE_CURSOR_VERSION = 1
TRACE_DEFAULT_MAX_DEPTH = 3
TRACE_DEFAULT_MAX_NODES = 20
TRACE_DEFAULT_MAX_EDGES = 40
TRACE_DEFAULT_MAX_BYTES = 8192
TRACE_MIN_MAX_BYTES = 1024
TRACE_MAX_MAX_BYTES = 1024 * 1024
TRACE_MAX_NODES = 1000
TRACE_MAX_EDGES = 2000
TRACE_MAX_DEPTH = 100000

TraceSource = Union[WorkspaceInput, ResolvedView]


class TraceCursorError(ValueError):
    """A Trace cursor is invalid, stale, or bound to another request."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class TraceAnchorError(ValueError):
    """An anchor cannot be safely resolved in the requested Trace view."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def trace_memory(
    source: TraceSource,
    anchors: Sequence[str],
    *,
    direction: str = "outgoing",
    relations: Optional[Sequence[str]] = None,
    max_depth: int = TRACE_DEFAULT_MAX_DEPTH,
    max_nodes: int = TRACE_DEFAULT_MAX_NODES,
    max_edges: int = TRACE_DEFAULT_MAX_EDGES,
    max_bytes: int = TRACE_DEFAULT_MAX_BYTES,
    cursor: Optional[str] = None,
    include_provisional: bool = False,
    include_quarantined_metadata: bool = False,
) -> dict:
    """Return one statelessly paged BFS Trace under node/edge/byte budgets."""
    return _build_trace(
        source,
        anchors,
        schemas=(TRACE_SCHEMA, TRACE_SCHEMA_V2),
        direction=direction,
        relations=relations,
        max_depth=max_depth,
        max_nodes=max_nodes,
        max_edges=max_edges,
        max_bytes=max_bytes,
        cursor=cursor,
        include_provisional=include_provisional,
        include_quarantined_metadata=include_quarantined_metadata,
    )


def _build_trace(
    source: TraceSource,
    anchors: Sequence[str],
    *,
    schemas: Tuple[str, str],
    direction: str,
    relations: Optional[Sequence[str]],
    max_depth: int,
    max_nodes: int,
    max_edges: int,
    max_bytes: int,
    cursor: Optional[str],
    include_provisional: bool,
    include_quarantined_metadata: bool = False,
) -> dict:
    legacy_schema, enforced_schema = schemas
    schema_version = enforced_schema if isinstance(source, ResolvedView) and source.enforcement_active else legacy_schema
    normalized_direction = str(direction or "").strip().lower()
    if normalized_direction not in {"outgoing", "incoming", "both"}:
        raise ValueError("direction must be outgoing, incoming, or both")
    depth_limit = _validated_int(
        max_depth, "max_depth", minimum=0, maximum=TRACE_MAX_DEPTH)
    node_limit = _validated_int(
        max_nodes, "max_nodes", minimum=1, maximum=TRACE_MAX_NODES)
    edge_limit = _validated_int(
        max_edges, "max_edges", minimum=1, maximum=TRACE_MAX_EDGES)
    byte_limit = _validated_int(
        max_bytes,
        "max_bytes",
        minimum=TRACE_MIN_MAX_BYTES,
        maximum=TRACE_MAX_MAX_BYTES,
    )
    if not isinstance(include_provisional, bool):
        raise ValueError("include_provisional must be a boolean")
    if not isinstance(include_quarantined_metadata, bool):
        raise ValueError("include_quarantined_metadata must be a boolean")
    relation_filter = _normalized_relations(relations)
    compiled, view = _bound_source_view(source)
    if compiled.workspace.explicit_edges_enabled:
        schema_version = (
            MCP_TRACE_SCHEMA_EXPLICIT_EDGE
            if schema_version.startswith("memdsl.mcp.")
            else TRACE_SCHEMA_EXPLICIT_EDGE
        )
    known_relations = set(RELATION_REGISTRY)
    if compiled.workspace.explicit_edges_enabled:
        known_relations.update(compiled.workspace.registry.edge_relation_names())
    unknown_relations = sorted(set(relation_filter) - known_relations)
    if unknown_relations:
        raise ValueError(
            "unknown relation filter(s): " + ", ".join(unknown_relations))
    enforced = view.enforcement_active
    page_cursor = PageCursor(
        TRACE_CONTRACT_VERSION, TRACE_CURSOR_VERSION, TraceCursorError,
        "cursor Trace request identity changed", ("n", "e"), "cursor offsets are invalid",
    )
    if cursor:
        # Cursor revision identity wins over anchor resolution.  If Source or
        # View changed enough to remove an anchor, pagination must still fail
        # as stale rather than looking like an unrelated first-page miss.
        try:
            page_cursor.decode(str(cursor), view, "")
        except TraceCursorError as exc:
            if exc.code != "cursor_mismatch":
                raise

    authoritative_objects = {id(item) for item in view.authoritative}
    provisional_objects = {id(item) for item in view.provisional}
    serviceable_objects = set(authoritative_objects)
    if include_provisional:
        serviceable_objects.update(provisional_objects)
    visible_by_id = {
        declaration_id: declaration
        for declaration_id, declaration in compiled.resolved_by_id.items()
        if id(declaration) in serviceable_objects
        if enforced or not declaration.access_policy
    }
    readable_explicit_edge_ids = {
        edge.edge_id
        for edge in compiled.authoritative_explicit_edges
        if edge.source_id in visible_by_id
        if edge.target_id in visible_by_id
        if access_policy_readable(edge.access_policy, view.context)
    }
    safe_diagnostics = list(view.visible_diagnostics())

    def safe_view_envelope():
        envelope = view.envelope(include_diagnostics=False)
        envelope["diagnostic_summary"] = _enforcement_summary(
            safe_diagnostics, [d for d in safe_diagnostics if d in view.blocking_diagnostics])
        return envelope

    if view.blocked:
        return _blocked_page(
            schema_version, safe_view_envelope(),
            {"available_nodes": 0, "available_edges": 0, "returned_nodes": 0, "returned_edges": 0,
             "nodes": [], "tree_edges": [], "back_edges": [], "cross_edges": []},
            surface="Trace", max_bytes=byte_limit)
    canonical_anchors = _resolve_anchors(
        compiled,
        view,
        anchors,
        include_provisional=include_provisional,
        visible_by_id=visible_by_id,
    )

    request_hash = _digest_json({
        "trace_contract": (
            EXPLICIT_EDGE_TRACE_CONTRACT_VERSION
            if compiled.workspace.explicit_edges_enabled
            else TRACE_CONTRACT_VERSION),
        "schema_version": schema_version,
        "source_fingerprint": view.context.source_fingerprint,
        "view_id": view.view_id,
        "anchors": list(canonical_anchors),
        "direction": normalized_direction,
        "relations": list(relation_filter),
        "max_depth": depth_limit,
        "include_provisional": include_provisional,
        "include_quarantined_metadata": include_quarantined_metadata,
    })
    node_offset = 0
    edge_offset = 0
    if cursor:
        node_offset, edge_offset = page_cursor.decode(str(cursor), view, request_hash)

    nodes, edges = _bfs_trace(
        compiled,
        visible_by_id,
        canonical_anchors,
        authoritative_objects=authoritative_objects,
        direction=normalized_direction,
        relations=relation_filter,
        max_depth=depth_limit,
        readable_explicit_edge_ids=readable_explicit_edge_ids,
    )
    if node_offset > len(nodes) or edge_offset > len(edges):
        raise TraceCursorError(
            "invalid_cursor", "cursor offset exceeds the available Trace")

    def payload_for(
        selected_nodes: Sequence[dict],
        selected_edges: Sequence[dict],
    ) -> dict:
        next_node_offset = node_offset + len(selected_nodes)
        next_edge_offset = edge_offset + len(selected_edges)
        has_more = (
            next_node_offset < len(nodes) or next_edge_offset < len(edges))
        next_cursor = (
            page_cursor.encode(view, request_hash, next_node_offset, next_edge_offset)
            if has_more else None
        )
        classified = {"tree_edges": [], "back_edges": [], "cross_edges": []}
        for edge in selected_edges:
            classified[edge["classification"] + "_edges"].append(edge)
        payload = {
            "ok": True,
            "schema_version": schema_version,
            "status": "ok",
            "view": (
                safe_view_envelope()
                if enforced else view.metadata()),
            "diagnostic_summary": (
                safe_view_envelope()["diagnostic_summary"]
                if enforced else diagnostic_summary(safe_diagnostics)),
            "anchors": list(canonical_anchors),
            "direction": normalized_direction,
            "relations": list(relation_filter),
            "max_depth": depth_limit,
            "visibility": {
                "provisional_included": include_provisional,
                "quarantined_metadata_included": bool(
                    enforced and include_quarantined_metadata),
                "quarantined_nodes": len(view.quarantined),
                "access_policy": (
                    "restricted declarations are omitted without ids or counts"
                ),
            },
            "available_nodes": len(nodes),
            "available_edges": len(edges),
            "returned_nodes": len(selected_nodes),
            "returned_edges": len(selected_edges),
            "nodes": list(selected_nodes),
            **classified,
            "truncated": has_more,
            "next_cursor": next_cursor,
            "completeness": "partial" if has_more else "complete",
            "boundary": (
                (
                    "Trace reports legacy node relations plus active, resolved "
                    "first-class explicit Edges and a deterministic BFS projection. "
                    "Connectivity is not proof. Source is runtime authority; review "
                    "and audit state are not compiled non-bypassable authorization."
                )
                if compiled.workspace.explicit_edges_enabled else
                (
                    "Trace reports explicit source relations and a deterministic "
                    "BFS projection. Connectivity is not proof that a natural-"
                    "language conclusion is true; inspect evidence before relying "
                    "on any declaration or edge."
                )
            ),
            "next_actions": [
                "Continue next_cursor with the same anchors, direction, "
                "relations, depth, and provisional setting."
                if has_more else
                "Call memory_explain on relevant node ids before citing them."
            ],
        }
        if enforced and include_quarantined_metadata:
            payload.update(view._quarantine_preview(view.quarantined))
        return payload

    empty = payload_for([], [])
    if _json_bytes(empty) > byte_limit:
        raise ValueError(
            "max_bytes is too small for the Trace envelope; increase the budget")

    full_page_nodes = list(nodes[node_offset: node_offset + node_limit])
    full_page_edges = list(edges[edge_offset: edge_offset + edge_limit])
    if (node_offset + len(full_page_nodes) == len(nodes)
            and edge_offset + len(full_page_edges) == len(edges)):
        complete_page = payload_for(full_page_nodes, full_page_edges)
        if _json_bytes(complete_page) <= byte_limit:
            return complete_page
    selected_nodes = fitting_prefix(
        full_page_nodes, lambda items: _json_bytes(payload_for(items, [])) <= byte_limit)
    selected_edges = fitting_prefix(
        full_page_edges, lambda items: _json_bytes(payload_for(selected_nodes, items)) <= byte_limit)

    if (full_page_nodes or full_page_edges) and not (selected_nodes or selected_edges):
        raise ValueError("max_bytes is too small for a Trace item; increase the budget")
    result = payload_for(selected_nodes, selected_edges)
    if _json_bytes(result) > byte_limit:
        raise AssertionError("Trace byte budget accounting drifted")
    return result


def render_trace_text(payload: dict) -> str:
    """Render a compact human-readable Trace page."""
    lines = [
        "# memory trace",
        (
            f"anchors={','.join(payload.get('anchors', []))} "
            f"direction={payload.get('direction')} "
            f"nodes={payload.get('returned_nodes', 0)}/"
            f"{payload.get('available_nodes', 0)} "
            f"edges={payload.get('returned_edges', 0)}/"
            f"{payload.get('available_edges', 0)} "
            f"completeness={payload.get('completeness')}"
        ),
    ]
    for node in payload.get("nodes", []):
        lines.append(
            f"- node [{node['id']}] depth={node['depth']} lane={node['lane']}")
    for key in ("tree_edges", "back_edges", "cross_edges"):
        for edge in payload.get(key, []):
            lines.append(
                f"- {edge['classification']} [{edge['source_id']}] "
                f"--{edge['relation']}--> [{edge['target_id']}]"
            )
    if payload.get("truncated"):
        lines.append("- more Trace items are available; continue next_cursor")
    lines.append("- Trace connectivity is not proof; inspect source evidence.")
    return "\n".join(lines)


def _resolve_anchors(
    compiled,
    view: ResolvedView,
    anchors: Sequence[str],
    *,
    include_provisional: bool,
    visible_by_id: Dict[str, Declaration],
) -> Tuple[str, ...]:
    raw_anchors = [anchors] if isinstance(anchors, str) else list(anchors or ())
    normalized = []
    authoritative_objects = {id(item) for item in view.authoritative}
    provisional_objects = {id(item) for item in view.provisional}
    for raw in raw_anchors:
        reference = str(raw or "").strip()
        if not reference:
            raise TraceAnchorError(
                "anchor_required", "at least one non-empty anchor is required")
        resolution = compiled.resolve_reference(reference)
        if resolution.status == "ambiguous":
            raise TraceAnchorError(
                "anchor_ambiguous", "anchor does not resolve to one declaration")
        declaration = resolution.declaration
        if declaration is None:
            raise TraceAnchorError(
                "anchor_not_found", "anchor was not found in the current source")
        if view.enforcement_active:
            if any(id(item) == id(declaration) for item in view.unauthorized):
                raise TraceAnchorError(
                    "unauthorized",
                    "anchor is not readable in this Trace context")
            lane = view.lane_for(declaration)
            if lane == "quarantined":
                raise TraceAnchorError(
                    "anchor_quarantined",
                    "anchor is quarantined in this ResolvedView")
            if lane == "excluded":
                raise TraceAnchorError(
                    "anchor_excluded", "anchor is excluded from this ResolvedView")
        elif declaration.access_policy:
            raise TraceAnchorError(
                "unauthorized", "anchor is not readable in this Trace context")
        if id(declaration) in provisional_objects and not include_provisional:
            raise TraceAnchorError(
                "anchor_not_serviceable",
                "provisional anchor requires include_provisional=true",
            )
        if (id(declaration) not in authoritative_objects
                and id(declaration) not in provisional_objects):
            raise TraceAnchorError(
                "anchor_not_serviceable", "anchor is excluded from this View")
        if declaration.id not in visible_by_id:
            raise TraceAnchorError(
                "anchor_not_serviceable", "anchor cannot be resolved safely")
        normalized.append(declaration.id)
    if not normalized:
        raise TraceAnchorError(
            "anchor_required", "at least one non-empty anchor is required")
    return tuple(sorted(set(normalized)))


def _bfs_trace(
    compiled,
    visible_by_id: Dict[str, Declaration],
    anchors: Sequence[str],
    *,
    authoritative_objects: set,
    direction: str,
    relations: Tuple[str, ...],
    max_depth: int,
    readable_explicit_edge_ids: set,
) -> Tuple[List[dict], List[dict]]:
    relation_filter = set(relations)
    depth = {anchor: 0 for anchor in anchors}
    parent = {anchor: None for anchor in anchors}
    parent_edge = {anchor: None for anchor in anchors}
    queue = deque(anchors)
    node_ids = list(anchors)
    edges: List[dict] = []
    seen_edges = set()

    while queue:
        node_id = queue.popleft()
        if depth[node_id] >= max_depth:
            continue
        for traversal_direction, edge_group, neighbor_id in _adjacent_edges(
            compiled,
            node_id,
            direction=direction,
            readable_explicit_edge_ids=readable_explicit_edge_ids,
        ):
            resolved_group = [
                edge for edge in edge_group
                if edge.status == "resolved" and edge.target_id is not None
            ]
            if not resolved_group:
                continue
            edge = next(
                (item for item in resolved_group
                 if getattr(item, "origin", "") == "explicit_edge"),
                resolved_group[0],
            )
            triple = (edge.source_id, edge.relation, edge.target_id)
            seen_key = (
                triple
                if compiled.workspace.explicit_edges_enabled
                else edge.edge_id
            )
            if seen_key in seen_edges:
                continue
            if relation_filter and edge.relation not in relation_filter:
                continue
            if (edge.source_id not in visible_by_id
                    or edge.target_id not in visible_by_id
                    or neighbor_id not in visible_by_id):
                continue
            seen_edges.add(seen_key)
            if neighbor_id not in depth:
                depth[neighbor_id] = depth[node_id] + 1
                parent[neighbor_id] = node_id
                parent_edge[neighbor_id] = edge.edge_id
                queue.append(neighbor_id)
                node_ids.append(neighbor_id)
                classification = "tree"
            elif _is_ancestor(neighbor_id, node_id, parent):
                classification = "back"
            else:
                classification = "cross"
            edges.append({
                "sequence": len(edges),
                "edge_id": edge.edge_id,
                "source_id": edge.source_id,
                "target_id": edge.target_id,
                "relation": edge.relation,
                "traversal_direction": traversal_direction,
                "classification": classification,
                "cycle": classification == "back",
                "provenance": (
                    getattr(edge, "origin", "legacy_node_relation")
                    if compiled.workspace.explicit_edges_enabled else "explicit"),
            })
            if compiled.workspace.explicit_edges_enabled:
                origins = sorted(
                    resolved_group,
                    key=lambda item: (
                        getattr(item, "origin", "legacy_node_relation"),
                        item.edge_id,
                    ),
                )
                edges[-1].update({
                    "origin_ids": [item.edge_id for item in origins],
                    "provenance": [
                        getattr(item, "origin", "legacy_node_relation")
                        for item in origins
                    ],
                })
            if getattr(edge, "origin", "") == "explicit_edge":
                edges[-1].update({
                    "explicit_edge_id": edge.edge_id,
                    "relation_stability": edge.relation_stability,
                    "lifecycle": dict(edge.lifecycle),
                    "evidence": dict(edge.evidence),
                })

    nodes = []
    for sequence, node_id in enumerate(node_ids):
        declaration = visible_by_id[node_id]
        nodes.append({
            "sequence": sequence,
            **_declaration_fields(declaration, "id", "type", "runtime_role", "status"),
            "lane": (
                "authoritative"
                if id(declaration) in authoritative_objects else "provisional"
            ),
            "module": declaration.module,
            "subject": declaration.subject,
            "depth": depth[node_id],
            "parent_id": parent[node_id],
            "parent_edge_id": parent_edge[node_id],
        })
    return nodes, edges


def _adjacent_edges(
    compiled,
    node_id: str,
    *,
    direction: str,
    readable_explicit_edge_ids: set,
) -> list:
    adjacent = []
    for way in ("outgoing", "incoming"):
        if direction not in (way, "both"):
            continue
        legacy = getattr(compiled, way).get(node_id, ())
        explicit = getattr(compiled, "explicit_" + way).get(node_id, ())
        for edge in legacy:
            neighbor = str(edge.target_id or "") if way == "outgoing" else edge.source_id
            adjacent.append((way, edge, neighbor))
        for edge in explicit:
            if edge.edge_id in readable_explicit_edge_ids:
                neighbor = edge.target_id if way == "outgoing" else edge.source_id
                adjacent.append((way, edge, str(neighbor or "")))
    if compiled.workspace.explicit_edges_enabled:
        groups = {}
        for way, edge, neighbor in adjacent:
            key = (way, neighbor, edge.source_id, edge.relation, edge.target_id or edge.target_ref)
            groups.setdefault(key, []).append(edge)
        rows = [(key[0], tuple(edges), key[1]) for key, edges in groups.items()]
    else:
        rows = [(way, (edge,), neighbor) for way, edge, neighbor in adjacent]
    return sorted(rows, key=lambda row: (
        row[0], row[1][0].relation, row[2], tuple(sorted(edge.edge_id for edge in row[1]))))


def _is_ancestor(candidate: str, node_id: str, parent: Dict[str, Optional[str]]) -> bool:
    current = node_id
    while current is not None:
        if current == candidate:
            return True
        current = parent.get(current)
    return False


def _normalized_relations(relations: Optional[Sequence[str]]) -> Tuple[str, ...]:
    if relations is None:
        return ()
    raw = [relations] if isinstance(relations, str) else list(relations)
    normalized = set()
    for value in raw:
        relation = str(value or "").strip()
        if not relation:
            raise ValueError("relations must contain non-empty strings")
        normalized.add(relation)
    return tuple(sorted(normalized))
