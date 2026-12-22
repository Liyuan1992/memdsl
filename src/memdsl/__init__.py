"""memdsl: agent memory as normative source code.

A lintable, queryable memory DSL for LLM agents. Memory is written as
`.mem` source files with named, schema-typed, scoped declarations backed by
evidence -- then linted like code and queried into layered evidence packs
(MUST / SHOULD / CONTEXT / PROVISIONAL / CONFLICT / MISSING) that an LLM can
follow. Executable constraint guards can also preflight proposed actions into
CompliancePacks (ALLOW / BLOCK / NEEDS_REVIEW), while host-attested review
policies may auto-approve only narrowly scoped candidate assertions.
"""

from memdsl.parser import parse_file, parse_text, ParseError
from memdsl.compiler import CompiledWorkspace, compile_workspace
from memdsl.model import (
    Declaration,
    EdgeLifecycleEvent,
    ExplicitEdge,
    Workspace,
)
from memdsl.linter import lint
from memdsl.query import (
    EVIDENCE_PACK_SCHEMA,
    RESOLVED_EVIDENCE_PACK_SCHEMA,
    EvidencePack,
    build_evidence_pack,
    build_resolved_evidence_pack,
    build_memory_map,
    render_memory_map_text,
    workspace_vocabulary,
)
from memdsl.compliance import check_compliance, CompliancePack
from memdsl.navigation import (
    CATALOG_SCHEMA,
    CATALOG_SCHEMA_V2,
    CatalogCursorError,
    build_memory_catalog,
)
from memdsl.graph import (
    TRACE_SCHEMA,
    TRACE_SCHEMA_V2,
    TraceAnchorError,
    TraceCursorError,
    trace_memory,
)
from memdsl.edge import (
    EDGE_CATALOG_SCHEMA,
    EDGE_EXPLAIN_SCHEMA,
    build_edge_transition_source,
    build_explicit_edge_catalog,
    confirm_edge_proposal,
    explain_explicit_edge,
    propose_edge_transition,
)
from memdsl.policy import (
    AUTO_APPROVABLE_CAPABILITY,
    POLICY_VERSION,
    EvidenceVerification,
    PolicyError,
    PolicyRule,
    ProposalContext,
    ReviewPolicy,
    RoutingAssessment,
    RoutingDecision,
    declaration_content_hash,
    load_policy,
    verify_workspace_file_quote,
)
from memdsl.review import (
    AuditLogError,
    Proposal,
    ReviewStore,
    ValidationResult,
    staging_dir_for,
    workspace_fingerprint,
)
from memdsl.review_reporting import (
    proposal_review_metadata,
    record_post_review,
    review_digest,
    review_stats,
)
from memdsl.schema import (
    EdgeRelationDescriptor,
    SchemaError,
    TypeDescriptor,
    TypeRegistry,
)
from memdsl.serving import (
    CHECK_SCHEMA,
    EXPLAIN_SCHEMA,
    LIST_SCHEMA,
    QUERY_SCHEMA,
    ResolvedCursorError,
    build_resolved_check,
    build_resolved_explain,
    build_resolved_list,
    build_resolved_query,
)
from memdsl.view import (
    ENFORCEMENT_TABLE,
    RESOLVED_VIEW_SCHEMA,
    ResolvedView,
    ViewContext,
    resolve_view,
)

from memdsl.audit import audit_workspace, declaration_impact
from memdsl.retrieval_eval import evaluate_retrieval

__version__ = "0.11.0"

__all__ = [
    "audit_workspace",
    "declaration_impact",
    "evaluate_retrieval",
    "parse_file",
    "parse_text",
    "ParseError",
    "CompiledWorkspace",
    "compile_workspace",
    "Workspace",
    "Declaration",
    "ExplicitEdge",
    "EdgeLifecycleEvent",
    "lint",
    "build_evidence_pack",
    "build_resolved_evidence_pack",
    "build_memory_map",
    "render_memory_map_text",
    "workspace_vocabulary",
    "build_memory_catalog",
    "TRACE_SCHEMA",
    "TRACE_SCHEMA_V2",
    "TraceAnchorError",
    "TraceCursorError",
    "trace_memory",
    "EDGE_CATALOG_SCHEMA",
    "EDGE_EXPLAIN_SCHEMA",
    "build_explicit_edge_catalog",
    "explain_explicit_edge",
    "build_edge_transition_source",
    "propose_edge_transition",
    "confirm_edge_proposal",
    "CATALOG_SCHEMA",
    "CATALOG_SCHEMA_V2",
    "CatalogCursorError",
    "EvidencePack",
    "EVIDENCE_PACK_SCHEMA",
    "RESOLVED_EVIDENCE_PACK_SCHEMA",
    "check_compliance",
    "CompliancePack",
    "SchemaError",
    "TypeDescriptor",
    "TypeRegistry",
    "EdgeRelationDescriptor",
    "ViewContext",
    "ResolvedView",
    "RESOLVED_VIEW_SCHEMA",
    "ENFORCEMENT_TABLE",
    "resolve_view",
    "QUERY_SCHEMA",
    "LIST_SCHEMA",
    "EXPLAIN_SCHEMA",
    "CHECK_SCHEMA",
    "ResolvedCursorError",
    "build_resolved_query",
    "build_resolved_list",
    "build_resolved_explain",
    "build_resolved_check",
    "Proposal",
    "ReviewStore",
    "ValidationResult",
    "staging_dir_for",
    "AuditLogError",
    "PolicyError",
    "EvidenceVerification",
    "ProposalContext",
    "PolicyRule",
    "ReviewPolicy",
    "RoutingAssessment",
    "RoutingDecision",
    "POLICY_VERSION",
    "AUTO_APPROVABLE_CAPABILITY",
    "load_policy",
    "verify_workspace_file_quote",
    "declaration_content_hash",
    "workspace_fingerprint",
    "proposal_review_metadata",
    "record_post_review",
    "review_digest",
    "review_stats",
    "__version__",
]
