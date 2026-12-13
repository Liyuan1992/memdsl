"""Bounded, deterministic Catalog navigation for Phase 2.

The Catalog is a rebuildable projection over the internal report-only View.
It summarizes modules and indexed dimensions without enumerating every
declaration, and it measures ``max_bytes`` as canonical compact UTF-8 JSON.
Map v1 remains a separate compatibility surface.
"""

from __future__ import annotations

from collections import Counter
import hashlib
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

from memdsl._wire import (
    _blocked_page, PageCursor, bounded_integer as _validated_int,
    decode_page, digest_json as _digest_json,
    encode_page, fitting_prefix, json_size as _json_bytes,
)
from memdsl.compiler import WorkspaceInput, ensure_compiled
from memdsl.model import Declaration
from memdsl.view import ResolvedView, resolve_view


CATALOG_SCHEMA = "memdsl.catalog.v1"
MCP_CATALOG_SCHEMA = "memdsl.mcp.catalog.v1"
CATALOG_SCHEMA_V2 = "memdsl.catalog.v2"
MCP_CATALOG_SCHEMA_V2 = "memdsl.mcp.catalog.v2"
CATALOG_CONTRACT_VERSION = "memdsl.catalog.phase2.v1"
CATALOG_CURSOR_VERSION = 1
CATALOG_DEFAULT_LIMIT = 20
CATALOG_DEFAULT_MAX_BYTES = 8192
CATALOG_MIN_MAX_BYTES = 1024
CATALOG_MAX_MAX_BYTES = 1024 * 1024
CATALOG_MAX_LIMIT = 100

_DIMENSION_LIMIT = 6
_VOCABULARY_LIMIT = 8
_LABEL_MAX_BYTES = 160
_FILTER_MAX_VALUES = 64
_FILTER_VALUE_MAX_BYTES = 512


class CatalogCursorError(ValueError):
    """A Catalog cursor is invalid, stale, or bound to another request."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


CatalogSource = Union[WorkspaceInput, ResolvedView]


def build_memory_catalog(
    source: CatalogSource,
    *,
    module: Optional[str] = None,
    types: Optional[Sequence[str]] = None,
    subject: Optional[str] = None,
    scope: Optional[str] = None,
    statuses: Optional[Sequence[str]] = None,
    limit: int = CATALOG_DEFAULT_LIMIT,
    max_bytes: int = CATALOG_DEFAULT_MAX_BYTES,
    cursor: Optional[str] = None,
    order: str = "asc",
    representation: str = "structured",
) -> dict:
    """Build one hard-bounded Catalog page.

    Cursors are opaque and bind the source fingerprint, report-only view id,
    normalized filters, order, and representation.  A cursor from another
    source revision raises ``CatalogCursorError(code='cursor_stale')``.
    """
    return _build_memory_catalog(
        source,
        schemas=(CATALOG_SCHEMA, CATALOG_SCHEMA_V2),
        module=module,
        types=types,
        subject=subject,
        scope=scope,
        statuses=statuses,
        limit=limit,
        max_bytes=max_bytes,
        cursor=cursor,
        order=order,
        representation=representation,
    )


def _build_memory_catalog(
    source: CatalogSource,
    *,
    schemas: Tuple[str, str],
    module: Optional[str],
    types: Optional[Sequence[str]],
    subject: Optional[str],
    scope: Optional[str] = None,
    statuses: Optional[Sequence[str]],
    limit: int,
    max_bytes: int,
    cursor: Optional[str],
    order: str,
    representation: str,
) -> dict:
    legacy_schema, enforced_schema = schemas
    schema_version = enforced_schema if isinstance(source, ResolvedView) and source.enforcement_active else legacy_schema
    page_limit = _validated_int(
        limit, "limit", minimum=1, maximum=CATALOG_MAX_LIMIT)
    byte_limit = _validated_int(
        max_bytes,
        "max_bytes",
        minimum=CATALOG_MIN_MAX_BYTES,
        maximum=CATALOG_MAX_MAX_BYTES,
    )
    normalized_order = str(order or "").strip().lower()
    if normalized_order not in {"asc", "desc"}:
        raise ValueError("order must be 'asc' or 'desc'")
    normalized_representation = str(representation or "").strip().lower()
    if normalized_representation not in {"structured", "text"}:
        raise ValueError("representation must be 'structured' or 'text'")

    module_filter = _normalize_filter_value(module, "module", allow_none=True)
    if module_filter == "(none)":
        module_filter = ""
    subject_filter = _normalize_filter_value(subject, "subject", allow_none=True)
    if scope is not None and _normalize_filter_value(scope, "scope", allow_none=False) != scope:
        raise ValueError("scope must not contain outer whitespace")
    type_filter = _normalize_filter_values(types, "types")
    status_filter = _normalize_filter_values(statuses, "statuses")

    if isinstance(source, ResolvedView):
        view = source
    else:
        view = resolve_view(ensure_compiled(source))
    enforced = view.enforcement_active
    if view.blocked:
        return _blocked_page(schema_version, view.envelope(include_diagnostics=False, include_quarantined=scope is None),
                             {"summary": view.public_counts(), "returned_items": 0,
                              "available_items": 0, "items": []},
                             surface="Catalog", max_bytes=byte_limit)
    authoritative_objects = {id(item) for item in view.authoritative}
    serviceable = tuple(view.authoritative) + tuple(view.provisional)
    filtered = tuple(
        declaration for declaration in serviceable
        if module_filter is None or (declaration.module or "") == module_filter
        if not type_filter or declaration.kind in type_filter
        if subject_filter is None or declaration.subject == subject_filter
        if scope is None or declaration.scope == scope
        if not status_filter or declaration.status in status_filter
    )

    grouped: Dict[str, List[Declaration]] = {}
    for declaration in filtered:
        grouped.setdefault(declaration.module or "", []).append(declaration)
    module_names = sorted(grouped, reverse=normalized_order == "desc")
    items = [
        _module_item(name, grouped[name], authoritative_objects)
        for name in module_names
    ]

    filters = {
        "module": module_filter,
        "types": list(type_filter),
        "subject": subject_filter,
        **({"scope": scope} if scope is not None else {}),
        "statuses": list(status_filter),
    }
    request_hash = _digest_json({
        "catalog_contract": CATALOG_CONTRACT_VERSION,
        "schema_version": schema_version,
        "source_fingerprint": view.context.source_fingerprint,
        "view_id": view.view_id,
        "filters": filters,
        "order": normalized_order,
        "representation": normalized_representation,
    })
    page_cursor = PageCursor(
        CATALOG_CONTRACT_VERSION, CATALOG_CURSOR_VERSION, CatalogCursorError,
        "cursor filters, order, or representation changed", ("o",), "cursor offset is invalid",
    )
    offset = 0
    if cursor:
        offset, = page_cursor.decode(str(cursor), view, request_hash)
        if offset > len(items):
            raise CatalogCursorError(
                "invalid_cursor", "cursor offset exceeds the available Catalog")

    authoritative_count = sum(
        1 for declaration in filtered if id(declaration) in authoritative_objects)
    quarantined = tuple(item for item in view.quarantined if scope is None or item.scope == scope)
    summary = {
        "modules_total": len(items),
        "declarations_matched": len(filtered),
        "declarations_authoritative": authoritative_count,
        "declarations_provisional": len(filtered) - authoritative_count,
        "declarations_quarantined": len(quarantined),
        "totals": "exact",
    }
    if enforced:
        summary["declarations_excluded"] = (
            view.public_counts()["excluded"] if scope is None else
            sum(d.scope == scope and "unauthorized" not in view.reasons_for(d) for d in view.excluded))
    vocabulary = _catalog_vocabulary(filtered)
    view_metadata = view.envelope(
        include_diagnostics=False, include_quarantined=scope is None) if enforced else view.metadata()
    diagnostic_summary = (
        view.envelope(include_diagnostics=False, include_quarantined=False)["diagnostic_summary"]
        if enforced else view.diagnostic_summary()
    )

    def payload_for(
        selected: Sequence[dict],
        *,
        vocabulary_payload: dict,
        has_more: bool,
    ) -> dict:
        next_offset = offset + len(selected)
        next_cursor = (
            page_cursor.encode(view, request_hash, next_offset)
            if has_more else None
        )
        next_actions = [
            "Filter Catalog further or query with its module/type/subject vocabulary."
        ]
        if has_more and not selected:
            next_actions.insert(
                0,
                "No Catalog item fit this byte budget; increase max_bytes or narrow filters.",
            )
        payload = {
            "ok": True,
            "schema_version": schema_version,
            "status": "ok",
            "view": view_metadata,
            "diagnostic_summary": diagnostic_summary,
            "filters": filters,
            "order": normalized_order,
            "representation": normalized_representation,
            "summary": summary,
            "vocabulary": vocabulary_payload,
            "returned_items": len(selected),
            "available_items": len(items),
            "truncated": has_more,
            "next_cursor": next_cursor,
            "completeness": "partial" if has_more else "complete",
            "boundary": (
                "Catalog is bounded navigation, not citation evidence. "
                "Use query/explain/source before relying on a declaration."
            ),
            "next_actions": next_actions,
        }
        if enforced:
            payload.update(view._quarantine_preview(quarantined))
        if normalized_representation == "structured":
            payload["items"] = list(selected)
        else:
            payload["rendered_text"] = _render_catalog_text(payload, selected)
        return payload

    vocabulary_payload = vocabulary
    remaining = offset < len(items)
    empty = payload_for(
        (), vocabulary_payload=vocabulary_payload, has_more=remaining)
    if _json_bytes(empty) > byte_limit:
        vocabulary_payload = {
            key: value for key, value in vocabulary.items()
            if key.endswith(("_total", "_truncated"))
        }
        empty = payload_for(
            (), vocabulary_payload=vocabulary_payload, has_more=remaining)
    if _json_bytes(empty) > byte_limit:
        raise ValueError(
            "max_bytes is too small for the Catalog envelope; increase the budget")

    page = items[offset:offset + page_limit]
    final = bool(page) and offset + len(page) == len(items)

    def partial(selected):
        return payload_for(selected, vocabulary_payload=vocabulary_payload, has_more=True)

    # Match the v1 first-overflow rule. Only the last item can remove
    # the cursor, so every preceding nonempty prefix grows monotonically.
    selected = fitting_prefix(
        page[:-1] if final else page,
        lambda prefix: _json_bytes(partial(prefix)) <= byte_limit)
    if final and len(selected) + 1 == len(page):
        complete = payload_for(page, vocabulary_payload=vocabulary_payload, has_more=False)
        if _json_bytes(complete) <= byte_limit:
            return complete
    return partial(selected) if selected else empty


def _module_item(
    module_name: str,
    declarations: Sequence[Declaration],
    authoritative_objects: set,
) -> dict:
    type_counts = Counter(item.kind for item in declarations)
    role_counts = Counter(item.runtime_role for item in declarations)
    status_counts = Counter(item.status for item in declarations)
    subjects = sorted({item.subject for item in declarations if item.subject})
    authoritative = sum(
        1 for item in declarations if id(item) in authoritative_objects)
    item = {
        "module": _bounded_label(module_name or "(none)"),
        "declarations": len(declarations),
        "authoritative": authoritative,
        "provisional": len(declarations) - authoritative,
    }
    item.update(_bounded_counts("type", type_counts))
    item.update(_bounded_counts("runtime_role", role_counts))
    item.update(_bounded_counts("status", status_counts))
    item.update(_bounded_values("subjects", subjects, _DIMENSION_LIMIT))
    return item


def _bounded_counts(prefix: str, counts: Counter) -> dict:
    names = sorted(counts)
    selected = names[:_DIMENSION_LIMIT]
    return {
        f"{prefix}_counts": {
            _bounded_label(name): counts[name] for name in selected
        },
        f"{prefix}_values_total": len(names),
        f"{prefix}_counts_truncated": len(selected) < len(names),
    }


def _bounded_values(prefix: str, values: Iterable[str], limit: int) -> dict:
    ordered = sorted(set(values))
    selected = ordered[:limit]
    return {
        prefix: [_bounded_label(value) for value in selected],
        f"{prefix}_total": len(ordered),
        f"{prefix}_truncated": len(selected) < len(ordered),
    }


def _catalog_vocabulary(declarations: Sequence[Declaration]) -> dict:
    dimensions = {
        "modules": (item.module or "(none)" for item in declarations),
        "types": (item.kind for item in declarations),
        "runtime_roles": (item.runtime_role for item in declarations),
        "statuses": (item.status for item in declarations),
        "subjects": (item.subject for item in declarations if item.subject),
    }
    vocabulary = {}
    for name, values in dimensions.items():
        vocabulary.update(_bounded_values(name, values, _VOCABULARY_LIMIT))
    return vocabulary


def _render_catalog_text(payload: dict, items: Sequence[dict]) -> str:
    summary = payload["summary"]
    lines = [
        "# memory catalog",
        (
            f"modules={summary['modules_total']} "
            f"declarations={summary['declarations_matched']} "
            f"returned={len(items)} completeness={payload['completeness']}"
        ),
    ]
    for item in items:
        types = ", ".join(
            f"{name}({count})" for name, count in item["type_counts"].items())
        statuses = ", ".join(
            f"{name}({count})" for name, count in item["status_counts"].items())
        lines.append(
            f"- {item['module']}: {item['declarations']} declaration(s); "
            f"types={types or '-'}; statuses={statuses or '-'}"
        )
    if payload["truncated"]:
        lines.append("- more modules are available; continue with next_cursor")
    return "\n".join(lines)


def _normalize_filter_values(
    values: Optional[Sequence[str]],
    name: str,
) -> Tuple[str, ...]:
    if values is None:
        return ()
    raw_values = [values] if isinstance(values, str) else list(values)
    if len(raw_values) > _FILTER_MAX_VALUES:
        raise ValueError(f"{name} accepts at most {_FILTER_MAX_VALUES} values")
    normalized = {
        _normalize_filter_value(value, name, allow_none=False)
        for value in raw_values
    }
    return tuple(sorted(value for value in normalized if value is not None))


def _normalize_filter_value(
    value: Optional[str],
    name: str,
    *,
    allow_none: bool,
) -> Optional[str]:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} values must be strings")
    normalized = value.strip() if value is not None else ""
    if not normalized:
        if allow_none:
            return None
        raise ValueError(f"{name} values must be non-empty strings")
    if len(normalized.encode("utf-8")) > _FILTER_VALUE_MAX_BYTES:
        raise ValueError(
            f"{name} values must be at most {_FILTER_VALUE_MAX_BYTES} UTF-8 bytes")
    return normalized


def _bounded_label(value: str) -> str:
    text = str(value)
    encoded = text.encode("utf-8")
    if len(encoded) <= _LABEL_MAX_BYTES:
        return text
    digest = hashlib.sha256(encoded).hexdigest()[:10]
    suffix = ("…#" + digest).encode("utf-8")
    room = _LABEL_MAX_BYTES - len(suffix)
    # The source is valid UTF-8, so only a split trailing code point can be lost.
    return encoded[:room].decode("utf-8", errors="ignore") + "…#" + digest
