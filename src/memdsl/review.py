"""Gated write pipeline: proposals, policy routing, approval, and audit.

Without an explicit policy, all proposed writes land in the human review
queue.  A policy may auto-approve only declarations that pass the immutable
safety floor in :mod:`memdsl.policy`; every write still traverses the normal
proposal and approval audit chain.  Proposals are stored as `.mem.proposal`
files (same declaration syntax, different extension so `Workspace.load`
never picks them up) under a staging directory, by default
`<workspace>/.memdsl/`:

    .memdsl/
      proposals/p-20260708-142530-a1b2c3.mem.proposal
      audit.log            # JSONL, append-only

Validation is fail-closed: a proposal must parse to exactly one
declaration and must survive a merged lint against the live workspace
(missing evidence, unresolved symbols, duplicate ids, and bad supersede
targets are all rejected before anything is staged).
"""

from __future__ import annotations

import datetime as _dt
import copy
import errno
import hashlib
import json
import math
import os
import tempfile
import time
import uuid
from contextlib import contextmanager
from functools import partial
from dataclasses import dataclass, field
from typing import Callable, List, Mapping, Optional, Sequence

from memdsl._wire import digest_json as _digest_json
from memdsl._source_paths import SourceBindings, path_label as _fingerprint_label, source_directories
from memdsl.compiler import ensure_compiled
from memdsl.linter import lint
from memdsl.model import ReviewableSource, Workspace
from memdsl.parser import ParseError, _document_items, _source_form, parse_text
from memdsl.policy import (
    EvidenceVerification,
    PolicyError,
    ProposalContext,
    ReviewPolicy,
    RoutingAssessment,
    RoutingDecision,
    _canonical_json,
    _contained,
    _input_snapshot,
    declaration_content_hash,
    requires_human_edge_review,
    verify_workspace_file_quote,
)
from memdsl.schema import RESERVED_EDGE_KINDS, registry_for_paths

PROPOSAL_SUFFIX = ".mem.proposal"
PROPOSAL_FILE_MARKER = "<proposal>"
PROPOSAL_STATUSES = ("pending", "approved", "rejected")
_DRAFT_PREFIX = "p-draft-"
_DRAFT_FIELDS = {"head", "slot_hash", "source_hash", "premises_hash",
                 "workspace_fingerprint", "paths_hash"}

AUDIT_BASE_RESERVED = frozenset({"ts", "action", "proposal_id"})
APPROVE_AUDIT_RESERVED = AUDIT_BASE_RESERVED | frozenset({
    "by", "into", "declaration", "forced", "approved_source", "review_fingerprint",
})
CORE_AUDIT_ACTIONS = frozenset({
    "propose", "route", "approve", "reject", "no_op", "route_fallback",
})
OPERATIONAL_AUDIT_ACTIONS = frozenset({"digest", "post_review"})
AUDIT_ACTIONS = CORE_AUDIT_ACTIONS | OPERATIONAL_AUDIT_ACTIONS
NO_POLICY_HASH = hashlib.sha256(b"memdsl:no-policy:v1").hexdigest()

EvidenceVerifier = Callable[
    [Optional[Mapping[str, object]], Sequence[str]],
    EvidenceVerification,
]

HEADER_END = "# ---"
_PROPOSAL_DETAILS = ("client", "reason", "decided_at", "merged_into", "reject_reason", "routed")


class AuditLogError(ValueError):
    """Raised when strict audit reading encounters corruption."""

    def __init__(self, message: str, *, line: int = 0) -> None:
        self.line = line
        suffix = f" (line {line})" if line else ""
        super().__init__(message + suffix)


class ReviewLockTimeout(TimeoutError):
    """Raised when the cross-process review lock cannot be acquired in time."""

    def __init__(self, path: str, timeout_seconds: float) -> None:
        self.path = os.path.abspath(path)
        self.timeout_seconds = float(timeout_seconds)
        super().__init__(
            f"timed out after {self.timeout_seconds:.3f}s waiting for review "
            f"lock {self.path}")


@dataclass
class Proposal:
    id: str
    status: str
    created_at: str
    client: str
    reason: str
    source: str
    path: str
    decided_at: str = ""
    merged_into: str = ""
    reject_reason: str = ""
    routed: str = ""
    _pending_approval: Optional[dict] = field(default=None, repr=False, compare=False)

    def summary(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "declaration": _declaration_id(self.source, unparseable="(unparseable)"),
            "created_at": self.created_at,
            **{name: getattr(self, name) for name in _PROPOSAL_DETAILS},
        }


@dataclass
class ValidationResult:
    ok: bool
    errors: List[dict] = field(default_factory=list)
    warnings: List[dict] = field(default_factory=list)
    declaration_id: str = ""
    declaration: Optional[ReviewableSource] = field(default=None, repr=False)
    _resolved_supersedes: List[str] = field(default_factory=list, repr=False)


def staging_dir_for(workspace_paths: Sequence[str], staging: Optional[str] = None) -> str:
    """Resolve the staging directory for a workspace.

    Explicit argument wins, then MEMDSL_STAGING, then `.memdsl/` next to
    (or inside) the first workspace path.
    """
    if staging:
        return os.path.abspath(staging)
    env = os.getenv("MEMDSL_STAGING", "")
    if env:
        return os.path.abspath(env)
    if not workspace_paths:
        raise ValueError("cannot derive a staging dir without workspace paths")
    first = os.path.abspath(str(workspace_paths[0]))
    base = first if os.path.isdir(first) else os.path.dirname(first)
    return os.path.join(base, ".memdsl")


class ReviewStore:
    """File-backed proposal queue with an append-only audit log."""

    def __init__(self, staging_dir: str, *, indexed: bool = False,
                 validate_audit_line: Optional[Callable[[bytes], None]] = None) -> None:
        """Opt in to a locally verified audit index for repeated decisions.

        The optional additional line validator runs only on new audit lines.
        It may reject but never relax native validation. Approval policy,
        recovery logic and locking are shared by both modes.
        """
        self.staging_dir = os.path.abspath(staging_dir)
        self.proposals_dir = os.path.join(self.staging_dir, "proposals")
        self.audit_path = os.path.join(self.staging_dir, "audit.log")
        self.lock_path = os.path.join(self.staging_dir, "review.lock")
        self._audit_index = None
        self._inventory = None
        if indexed or validate_audit_line is not None:
            from memdsl.review_index import AuditIndex
            self._audit_index = AuditIndex(self.audit_path, validate_line=validate_audit_line)

    def _validate_automatic_target(
        self, target_path: str, workspace_paths: Sequence[str] = (),
    ) -> None:
        target = os.path.abspath(target_path)
        target_real = os.path.realpath(target)
        paths = _normalized_workspace_paths(workspace_paths)
        if paths:
            first = paths[0]
            root = first if os.path.isdir(first) else os.path.dirname(first)
            root_real = os.path.realpath(root)
            if not _contained(target_real, root_real):
                raise PolicyError(
                    "auto_merge_into resolves outside the workspace root")
            relative_parts = os.path.relpath(
                target, os.path.abspath(root)).replace("\\", "/").split("/")
            if any(part.lower() == ".memdsl" for part in relative_parts):
                raise PolicyError(
                    "auto_merge_into must not target a .memdsl internal directory")
        staging_real = os.path.realpath(self.staging_dir)
        if _contained(target_real, staging_real):
            raise PolicyError(
                "auto_merge_into must not target memdsl staging or internal state")
        if os.path.isdir(target):
            raise PolicyError("auto_merge_into resolves to an existing directory")
        if os.path.lexists(target) and os.path.islink(target):
            raise PolicyError("auto_merge_into must not be a symbolic link")

    def validate_policy_target(
        self, policy: ReviewPolicy, workspace_paths: Sequence[str],
    ) -> str:
        """Resolve and validate a policy target against workspace + staging."""
        if not isinstance(policy, ReviewPolicy):
            raise TypeError("policy must be ReviewPolicy")
        paths = _normalized_workspace_paths(workspace_paths)
        target = policy.resolve_auto_merge_into(paths)
        self._validate_automatic_target(target, paths)
        return target

    # ---- validation ----

    def validate(self, ws: Workspace, source: str) -> ValidationResult:
        """Fail-closed check of one proposed declaration against a workspace."""
        text = _proposal_source(source).strip()
        if not text:
            return ValidationResult(False, errors=[_diag("empty_proposal", "proposal source is empty")])
        try:
            doc = parse_text(text, file=PROPOSAL_FILE_MARKER)
        except ParseError as exc:
            return ValidationResult(False, errors=[_diag("parse_error", str(exc))])
        source_items = _document_items(doc)
        if len(source_items) != 1:
            return ValidationResult(False, errors=[_diag(
                "single_declaration_required",
                f"a proposal must contain exactly one declaration or explicit Edge "
                f"item, got {len(source_items)}",
            )])

        return _validate_review_document(ws, doc, source_items[0].kind)


    def validate_for_target(
        self, ws: Workspace, source: str, target_path: str,
    ) -> ValidationResult:
        """Re-parse an Edge proposal in its final dedicated file context."""
        preliminary = self.validate(ws, source)
        if not preliminary.ok or preliminary.declaration is None:
            return preliminary
        if preliminary.declaration.kind not in RESERVED_EDGE_KINDS:
            return ValidationResult(False, errors=[_diag(
                "edge_target_context_requires_edge",
                "target-context approval is reserved for explicit Edge items",
            )])
        basename = os.path.basename(os.path.abspath(target_path)).lower()
        if basename != "edges.mem" and not basename.endswith(".edges.mem"):
            return ValidationResult(False, errors=[_diag(
                "dedicated_edge_file_required",
                "explicit Edge approval target must be edges.mem or *.edges.mem",
            )])
        current = _read_text(target_path)
        combined = current.rstrip("\n")
        if combined:
            combined += "\n"
        combined += str(source).strip() + "\n"
        try:
            document = parse_text(combined, file=os.path.abspath(target_path))
        except ParseError as exc:
            return ValidationResult(False, errors=[_diag("parse_error", str(exc))])
        if document.declarations:
            return ValidationResult(False, errors=[_diag(
                "edge_target_not_dedicated",
                "dedicated Edge files may contain module/use plus explicit Edge "
                "records/events, not ordinary declarations",
            )])
        return _validate_review_document(ws, document, preliminary.declaration.kind,
                                         replacing=os.path.abspath(target_path))

    # ---- queue operations ----

    def create(self, ws: Workspace, source: str, *, reason: str = "",
               client: str = "") -> dict:
        result = self.validate(ws, source)
        if not result.ok:
            return {
                "ok": False,
                "status": "invalid",
                "errors": result.errors,
                "warnings": result.warnings,
            }
        with _exclusive_file_lock(self.lock_path):
            return self._stage_validated_locked(
                result, source, reason=reason, client=client,
                strict_audit=False)

    def submit(
        self,
        workspace_or_paths,
        source: str,
        *,
        reason: str = "",
        client: str = "",
        policy: Optional[ReviewPolicy] = None,
        context: Optional[ProposalContext] = None,
        workspace_paths: Sequence[str] = (),
        blocking_reasons: Sequence[str] = (),
        write_auto_granted: Optional[bool] = None,
        evidence_verifier: Optional[EvidenceVerifier] = verify_workspace_file_quote,
    ) -> dict:
        """Validate, stage, assess, and optionally approve one proposal.

        Paths passed as the first argument are authoritative; accepting a
        preloaded Workspace plus ``workspace_paths=`` is a compatibility
        overload.  Every valid submission is persisted with ``propose`` and
        ``route`` events.  Missing policy routes to human review.  Automatic
        approval reloads and fingerprints the authoritative paths inside the
        approval lock and never uses ``force``.
        """
        if isinstance(workspace_or_paths, Workspace):
            authoritative_paths = _normalized_workspace_paths(workspace_paths)
            ws = (
                Workspace.load(authoritative_paths)
                if authoritative_paths else workspace_or_paths)
        else:
            if workspace_paths:
                raise TypeError(
                    "workspace_paths must not be supplied twice; pass paths as "
                    "the first argument")
            authoritative_paths = _normalized_workspace_paths(workspace_or_paths)
            ws = Workspace.load(authoritative_paths)

        if policy is None:
            return self._submit_without_policy(
                ws,
                source,
                reason=reason,
                client=client,
                workspace_paths=authoritative_paths,
                write_auto_granted=bool(write_auto_granted),
            )
        if not isinstance(policy, ReviewPolicy):
            raise TypeError("policy must be ReviewPolicy or None")
        if context is not None and not isinstance(context, ProposalContext):
            raise TypeError("context must be ProposalContext or None")
        if evidence_verifier is not None and not callable(evidence_verifier):
            raise TypeError("evidence_verifier must be callable or None")
        deployment_blockers = _validated_reason_codes(blocking_reasons)
        if write_auto_granted is not None and not isinstance(write_auto_granted, bool):
            raise TypeError("write_auto_granted must be a boolean or None")
        effective_write_auto = bool(write_auto_granted)
        if not effective_write_auto and "write_auto_not_granted" not in deployment_blockers:
            deployment_blockers.append("write_auto_not_granted")

        # A damaged ledger cannot safely answer duplicate, quota, or prior
        # decision questions.  Explicit policy use therefore fails before any
        # state mutation; legacy create() remains tolerant for compatibility.
        self.audit_entries(strict=True)

        # A configured rule naming a type that does not exist is a hard policy
        # error, not a quiet queue fallback.
        current_fingerprint = ""
        if authoritative_paths:
            current_fingerprint = workspace_fingerprint(
                authoritative_paths, workspace=ws)
        policy.validate_registry(ws.registry)
        target_path = self.validate_policy_target(policy, authoritative_paths) if authoritative_paths else None

        parsed = _declaration_for_source(ws, source)
        effective_context = context
        if (parsed is not None and effective_context is not None
                and effective_context.evidence_verification is None
                and authoritative_paths):
            effective_context = effective_context.with_evidence(
                _invoke_evidence_verifier(
                    evidence_verifier, parsed.evidence, authoritative_paths))
        effective_client = (
            effective_context.client_id
            if effective_context is not None else _one_line(client))

        on_duplicate = partial(
            self._handle_policy_duplicate_locked, policy=policy, context=effective_context,
            client=effective_context.client_id if effective_context is not None else "",
            reason=reason,
        )
        with self._submission_stage(ws, source, parsed, reason=reason, client=effective_client,
                                    workspace_paths=authoritative_paths, on_duplicate=on_duplicate) as (initial, created):
            if initial is None:
                return created

        runtime_blockers = [] if authoritative_paths else ["workspace_paths_required"]
        with _exclusive_file_lock(self.lock_path):
            assess = partial(
                policy.assess, initial.declaration, warnings_count=len(initial.warnings),
                context=effective_context, auto_approved_today=self._automatic_routes_today(_utc_date()),
                workspace_fingerprint=current_fingerprint, write_auto_granted=effective_write_auto,
            )
            eligible = assess(blocking_reasons=runtime_blockers)
            assessment = assess(blocking_reasons=runtime_blockers + deployment_blockers)
            self._record_route_locked(
                created["proposal_id"], assessment, eligible=eligible)

        if assessment.decision is RoutingDecision.QUEUE:
            return _queued_submit_result(created, assessment, eligible=eligible)

        assert authoritative_paths and target_path is not None
        approval = self.approve(
            created["proposal_id"],
            ws,
            target_path,
            force=False,
            by=f"policy:{assessment.rule}@{policy.source_hash}",
            workspace_paths=authoritative_paths,
            expected_fingerprint=current_fingerprint,
            automatic_daily_limit=policy.max_auto_approve_per_day,
            expected_evidence_verification=(
                effective_context.evidence_verification
                if effective_context is not None else None),
            evidence_verifier=evidence_verifier,
            audit_extra={
                "policy_hash": policy.source_hash,
                "policy_version": policy.version,
                "routing_rule": assessment.rule,
                "routing_reason_codes": list(assessment.reason_codes),
                "routing_input": assessment.input_snapshot,
                "content_hash": assessment.content_hash,
                "assessment_hash": assessment.assessment_hash,
                "tier": assessment.tier,
                "workspace_fingerprint": current_fingerprint,
                "write_auto_granted": effective_write_auto,
            },
        )
        if not approval.get("ok"):
            return self._route_fallback(
                created,
                assessment,
                f"approve_failed:{approval.get('status', 'unknown')}",
                eligible=eligible,
                approval=approval,
            )
        return {
            **approval,
            "status": "auto_approved",
            "route": "auto_approved",
            "decision": assessment.decision.value,
            "rule": assessment.rule,
            "tier": assessment.tier,
            "reason_codes": list(assessment.reason_codes),
            **_assessment_details(assessment, eligible),
        }

    def _submit_without_policy(
        self,
        ws: Workspace,
        source: str,
        *,
        reason: str,
        client: str,
        workspace_paths: Sequence[str],
        write_auto_granted: bool,
        draft_binding: Optional[dict] = None,
    ) -> dict:
        self.audit_entries(strict=True)
        parsed = _declaration_for_source(ws, source)
        assess = partial(_no_policy_assessment, workspace_paths=workspace_paths, workspace=ws,
                         write_auto_granted=write_auto_granted)

        def on_duplicate(duplicate, declaration):
            if draft_binding is not None and (
                    duplicate["existing_status"] != "pending"
                    or self._draft_binding(duplicate["proposal_id"]) != draft_binding):
                raise ValueError("duplicate proposal has a different draft binding")
            return self._write_duplicate_audit_locked(
                duplicate, declaration, base=assess(declaration, warnings_count=0),
                policy_hash=NO_POLICY_HASH, client=client, reason=reason,
            )

        with self._submission_stage(ws, source, parsed, reason=reason, client=client,
                                    workspace_paths=workspace_paths, on_duplicate=on_duplicate,
                                    draft_binding=draft_binding) as (result, created):
            if result is None:
                return created
            assessment = assess(result.declaration, warnings_count=len(result.warnings))
            self._record_route_locked(
                created["proposal_id"], assessment, eligible=assessment)
        return _queued_submit_result(created, assessment, eligible=assessment)

    @contextmanager
    def _submission_stage(self, ws: Workspace, source: str, parsed: Optional[ReviewableSource],
                          *, reason: str, client: str, workspace_paths: Sequence[str], on_duplicate: Callable,
                          draft_binding=None):
        """Yield the validated proposal while its staging lock is held.

        Duplicates bypass validation on retries. A second check after validation
        handles an overlapping submit. Terminal results carry no validation.
        """
        if parsed is not None:
            content_hash = declaration_content_hash(parsed)
            with _exclusive_file_lock(self.lock_path):
                duplicate = self._exact_duplicate_locked(ws, content_hash, workspace_paths)
                if duplicate is not None:
                    yield None, on_duplicate(duplicate, parsed)
                    return
        result = self.validate(ws, source)
        if not result.ok:
            yield None, {"ok": False, "status": "invalid",
                         "errors": result.errors, "warnings": result.warnings}
            return
        assert result.declaration is not None
        with _exclusive_file_lock(self.lock_path):
            if (draft_binding is not None
                    and workspace_fingerprint(workspace_paths) != draft_binding["workspace_fingerprint"]):
                raise ValueError("workspace changed during draft submission")
            duplicate = self._exact_duplicate_locked(
                ws, declaration_content_hash(result.declaration), workspace_paths)
            if duplicate is not None:
                yield None, on_duplicate(duplicate, result.declaration)
                return
            yield result, self._stage_validated_locked(
                result, source, reason=reason, client=client, strict_audit=True,
                draft_binding=draft_binding)

    def _draft_binding(self, proposal_id):
        # A distinct id makes a crash before the propose event fail closed.
        # Client, reason and other editable headers are display fields only.
        if not proposal_id.startswith(_DRAFT_PREFIX):
            return None
        rows = [e for e in self._audit_entries(strict=True)
                if e["action"] == "propose" and e["proposal_id"] == proposal_id]
        if len(rows) != 1 or "draft_binding" not in rows[0]:
            raise AuditLogError("missing or ambiguous draft binding")
        return rows[0]["draft_binding"]

    def _stage_validated_locked(
        self,
        result: ValidationResult,
        source: str,
        *,
        reason: str,
        client: str,
        strict_audit: bool,
        draft_binding=None,
    ) -> dict:
        proposal = Proposal(
            id=(_DRAFT_PREFIX + _new_id()[2:] if draft_binding is not None else _new_id()),
            status="pending",
            created_at=_now_iso(),
            client=_one_line(client),
            reason=_one_line(reason),
            source=_proposal_source(source),
            path="",
        )
        if self._audit_index is not None:
            self._audit_index.refresh()
        os.makedirs(self.proposals_dir, exist_ok=True)
        proposal.path = os.path.join(
            self.proposals_dir, proposal.id + PROPOSAL_SUFFIX)
        _write_proposal(proposal)
        self._audit_once(
            "propose", proposal.id, strict_audit, client=proposal.client,
            declaration=result.declaration_id, reason=proposal.reason, draft_binding=draft_binding)
        return {
            "ok": True,
            "status": "pending_review",
            "proposal_id": proposal.id,
            "declaration_id": result.declaration_id,
            "path": proposal.path,
            "warnings": result.warnings,
        }

    def _exact_duplicate_locked(
        self, ws: Workspace, content_hash: str, workspace_paths: Sequence[str] = (),
    ) -> Optional[dict]:
        current_hashes = None
        for proposal in self.list(status="all"):
            if proposal.status not in ("pending", "approved"):
                continue
            declaration = _declaration_for_source(ws, proposal.source)
            if (declaration is not None
                    and declaration_content_hash(declaration) == content_hash):
                if proposal.status == "approved":
                    if current_hashes is None:
                        # Another submit may have approved this proposal since
                        # the caller loaded its workspace. Check source inside
                        # the same lock as the duplicate decision.
                        if workspace_paths:
                            ws = Workspace.load(workspace_paths)
                        current_hashes = {declaration_content_hash(item) for item in ws.reviewable_sources()}
                    approved = (self._decision(proposal.id) or {}).get("approved_source", {})
                    if (approved.get("proposal_hash", content_hash) != content_hash
                            or approved.get("content_hash", content_hash) not in current_hashes):
                        continue
                return {
                    "proposal_id": proposal.id,
                    "duplicate_of": proposal.id,
                    "existing_status": proposal.status,
                    "path": proposal.path,
                    **self._proposal_route_state(proposal.id),
                }
        # A declaration may have been written directly or imported before the
        # review store existed.  Exact normalized content is still an
        # idempotent no-op, even though there is no proposal file to reference.
        for declaration in ws.reviewable_sources():
            if declaration_content_hash(declaration) == content_hash:
                return {
                    "proposal_id": "",
                    "duplicate_of": declaration.id,
                    "existing_status": "workspace",
                    "path": declaration.file,
                }
        return None

    def _proposal_route_state(self, proposal_id: str) -> dict:
        route: Optional[dict] = None
        fallback_after_route = False
        for entry in self._audit_entries(strict=True):
            if entry.get("proposal_id") != proposal_id:
                continue
            if entry.get("action") == "route":
                route = entry
                fallback_after_route = False
            elif entry.get("action") == "route_fallback" and route is not None:
                fallback_after_route = True
        if route is None:
            return {}
        fields = ("decision", "rule", "policy_hash", "content_hash", "assessment_hash", "eligible_assessment_hash")
        return {**{"routed_" + key: str(route.get(key, "")) for key in fields},
                "route_fallback_recorded": fallback_after_route}

    def _handle_policy_duplicate_locked(
        self,
        duplicate: Mapping[str, object],
        declaration: ReviewableSource,
        *,
        policy: ReviewPolicy,
        context: Optional[ProposalContext],
        client: str,
        reason: str,
    ) -> dict:
        if (duplicate.get("existing_status") == "pending"
                and duplicate.get("routed_decision")
                == RoutingDecision.AUTO_APPROVE.value
                and not duplicate.get("route_fallback_recorded")):
            return self._downgrade_routed_duplicate_locked(
                duplicate, declaration, policy=policy)
        base = policy.assess(
            declaration,
            warnings_count=0,
            context=context,
            auto_approved_today=self._automatic_routes_today(_utc_date()),
        )
        return self._write_duplicate_audit_locked(
            duplicate, declaration, base=base, policy_hash=policy.source_hash,
            client=client, reason=reason)

    def _downgrade_routed_duplicate_locked(
        self,
        duplicate: Mapping[str, object],
        declaration: ReviewableSource,
        *,
        policy: ReviewPolicy,
    ) -> dict:
        proposal_id = str(duplicate.get("proposal_id", ""))
        original_rule = str(duplicate.get("routed_rule", "")) or "unknown"
        policy_hash = (
            str(duplicate.get("routed_policy_hash", "")) or policy.source_hash)
        content_hash = (
            str(duplicate.get("routed_content_hash", ""))
            or declaration_content_hash(declaration))
        assessment_hash = str(
            duplicate.get("routed_assessment_hash", ""))
        eligible_hash = str(
            duplicate.get("routed_eligible_assessment_hash", ""))
        self._set_routed_locked(proposal_id, f"queue:fallback:{original_rule}")
        self._record_fallback_locked(
            proposal_id, original_rule, "retry_after_routed_auto_approve", policy_hash,
            content_hash, assessment_hash, eligible_hash or assessment_hash,
        )
        return {
            "ok": True,
            "status": "pending_review",
            "route": "queued",
            "decision": RoutingDecision.QUEUE.value,
            "proposal_id": proposal_id,
            "duplicate_of": str(duplicate.get("duplicate_of", proposal_id)),
            "existing_status": "pending",
            "declaration_id": declaration.id,
            "path": str(duplicate.get("path", "")),
            "warnings": [],
            "rule": f"fallback:{original_rule}",
            "route_rule": f"fallback:{original_rule}",
            "reason_codes": ["retry_after_routed_auto_approve"],
            "policy_hash": policy_hash,
            "content_hash": content_hash,
            "assessment_hash": assessment_hash,
            "eligible_route": RoutingDecision.AUTO_APPROVE.value,
            "eligible_rule": original_rule,
            "eligible_reason_codes": ["routed_before_interruption"],
            "eligible_assessment_hash": eligible_hash or assessment_hash,
            "recovered": False,
        }

    def _write_duplicate_audit_locked(
        self,
        duplicate: Mapping[str, object],
        declaration: ReviewableSource,
        *,
        base: RoutingAssessment,
        policy_hash: str,
        client: str,
        reason: str,
    ) -> dict:
        assessment = RoutingAssessment(
            decision=RoutingDecision.NO_OP, rule="duplicate", reason_codes=("exact_duplicate",),
            policy_hash=policy_hash, content_hash=base.content_hash,
            input_snapshot=base.input_snapshot,
        )
        proposal_id = str(duplicate.get("proposal_id", ""))
        duplicate_of = str(duplicate.get("duplicate_of", ""))
        existing_status = str(duplicate.get("existing_status", ""))
        attempt_id = f"a-{uuid.uuid4().hex}"
        self._audit(
            "no_op",
            proposal_id,
            attempt_id=attempt_id,
            duplicate_of=duplicate_of,
            existing_status=existing_status,
            declaration=declaration.id,
            client=_one_line(client),
            reason=_one_line(reason),
            policy_hash=assessment.policy_hash,
            **_audit_assessment_fields(assessment),
            assessment=assessment.as_dict(),
        )
        return {
            "ok": True,
            "status": "no_op",
            "route": "no_op",
            "decision": RoutingDecision.NO_OP.value,
            "proposal_id": proposal_id,
            "attempt_id": attempt_id,
            "duplicate_of": duplicate_of,
            "existing_status": existing_status,
            "declaration_id": declaration.id,
            "path": str(duplicate.get("path", "")),
            "warnings": [],
            "rule": assessment.rule,
            "reason_codes": list(assessment.reason_codes),
            **_assessment_details(assessment, assessment),
        }

    def _record_route_locked(
        self,
        proposal_id: str,
        assessment: RoutingAssessment,
        *,
        eligible: RoutingAssessment,
    ) -> None:
        self._set_routed_locked(proposal_id, f"{assessment.decision.value}:{assessment.rule}")
        self._audit_once(
            "route", proposal_id, True,
            policy_hash=assessment.policy_hash,
            decision=assessment.decision.value,
            **_audit_assessment_fields(assessment),
            tier=assessment.tier,
            sample_bucket=assessment.sample_bucket,
            assessment=assessment.as_dict(),
            **_eligible_details(eligible),
            eligible_assessment=eligible.as_dict(),
            workspace_fingerprint=assessment.input_snapshot.get(
                "workspace", {}).get("fingerprint", ""),
            write_auto_granted=assessment.input_snapshot.get(
                "deployment", {}).get("write_auto_granted"),
        )

    def _set_routed_locked(self, proposal_id: str, routed: str) -> None:
        proposal = self.get(proposal_id)
        if proposal is not None:
            proposal.routed = routed
            _write_proposal(proposal)

    def _record_fallback_locked(
        self, proposal_id, rule, reason, policy_hash, content_hash, assessment_hash, eligible_hash,
    ):
        self._audit_once(
            "route_fallback", proposal_id, True, policy_hash=policy_hash, original_rule=rule,
            reason_codes=[reason], content_hash=content_hash, assessment_hash=assessment_hash,
            eligible_assessment_hash=eligible_hash,
        )

    def _route_fallback(
        self,
        created: Mapping[str, object],
        assessment: RoutingAssessment,
        reason_code: str,
        *,
        eligible: RoutingAssessment,
        approval: Optional[Mapping[str, object]] = None,
    ) -> dict:
        proposal_id = str(created["proposal_id"])
        with _exclusive_file_lock(self.lock_path):
            self._set_routed_locked(proposal_id, f"queue:fallback:{assessment.rule}")
            self._record_fallback_locked(
                proposal_id, assessment.rule, reason_code, assessment.policy_hash,
                assessment.content_hash, assessment.assessment_hash, eligible.assessment_hash,
            )
        payload = dict(created)
        payload.update({
            "status": "pending_review",
            "route": "queued",
            "decision": RoutingDecision.QUEUE.value,
            "route_rule": f"fallback:{assessment.rule}",
            "rule": f"fallback:{assessment.rule}",
            "reason_codes": [reason_code],
            **_assessment_details(assessment, eligible),
        })
        if approval is not None:
            payload["approval_error"] = copy.deepcopy(dict(approval))
        return payload

    def list(self, status: str = "pending", *, strict: bool = False,
             workers: int = 1) -> List[Proposal]:
        """Use strict=True for a complete scan of canonical proposal files."""
        if strict:
            if self._inventory is None:
                from memdsl.review_index import ProposalInventory
                self._inventory = ProposalInventory()
            return self._inventory.read(self, status, workers=workers)
        if workers != 1:
            raise ValueError("parallel scans require strict=True")
        if not os.path.isdir(self.proposals_dir):
            return []
        out: List[Proposal] = []
        for name in sorted(os.listdir(self.proposals_dir)):
            if not name.endswith(PROPOSAL_SUFFIX):
                continue
            proposal = _read_proposal(os.path.join(self.proposals_dir, name))
            if proposal is None:
                continue
            if status != "all" and proposal.status != status:
                continue
            out.append(proposal)
        return out

    def get(self, proposal_id: str) -> Optional[Proposal]:
        ref = str(proposal_id or "").strip()
        if not ref:
            return None
        if ref in (".", "..") or any(c in ref for c in "/\\:\0"):
            return None
        path = os.path.join(self.proposals_dir, ref + PROPOSAL_SUFFIX)
        if self._audit_index is not None and os.path.lexists(path):
            from memdsl.review_index import _load_named
            return _load_named(path)
        if os.path.isfile(path):
            return _read_proposal(path)
        return None

    def _pending_proposal(self, proposal_id):
        proposal = self.get(proposal_id)
        if proposal is None:
            return None, {"ok": False, "status": "not_found", "proposal_id": proposal_id}
        if proposal.id != str(proposal_id).strip():
            return None, {"ok": False, "status": "proposal_id_mismatch", "proposal_id": proposal_id}
        if proposal.status != "pending":
            return None, {"ok": False, "status": f"already_{proposal.status}", "proposal_id": proposal.id}
        return proposal, None

    def _finish_approval(self, proposal, details, *, warnings, recovered):
        decision = self._audit_once("approve", proposal.id, True, **details)
        proposal.status = "approved"
        proposal.decided_at = str(decision["ts"])
        proposal.merged_into = details["into"]
        _write_proposal(proposal)
        return {"ok": True, "status": "approved", "proposal_id": proposal.id,
                "declaration_id": details["declaration"], "merged_into": proposal.merged_into,
                "warnings": warnings, "recovered": recovered}

    def approve(
        self,
        proposal_id: str,
        ws: Workspace,
        into: str,
        *,
        force: bool = False,
        by: str = "human",
        audit_extra: Optional[Mapping[str, object]] = None,
        workspace_paths: Sequence[str] = (),
        expected_fingerprint: str = "",
        expected_review_fingerprint: str = "",
        automatic_daily_limit: Optional[int] = None,
        expected_evidence_verification: Optional[EvidenceVerification] = None,
        evidence_verifier: Optional[EvidenceVerifier] = verify_workspace_file_quote,
        target_context: bool = False,
    ) -> dict:
        """Append an approved proposal, or complete an interrupted approval.

        A manual review fingerprint binds the proposal and chosen destination
        as well as the workspace. The existing policy fingerprint retains its
        stricter automatic-target, evidence and quota checks.
        """
        extra = _validated_audit_extra(
            audit_extra, reserved=APPROVE_AUDIT_RESERVED)
        fresh_paths = _normalized_workspace_paths(workspace_paths)
        if expected_fingerprint and expected_review_fingerprint:
            raise ValueError("supply only one approval fingerprint")
        expected_digest = expected_review_fingerprint or expected_fingerprint
        if expected_digest:
            field = "expected_review_fingerprint" if expected_review_fingerprint else "expected_fingerprint"
            if (not isinstance(expected_digest, str)
                    or len(expected_digest) != 64
                    or any(c not in "0123456789abcdef" for c in expected_digest)):
                raise ValueError(
                    f"{field} must be a full lowercase SHA-256 digest")
            if not fresh_paths:
                raise ValueError(f"workspace_paths are required with {field}")
        if automatic_daily_limit is not None:
            if (not isinstance(automatic_daily_limit, int)
                    or isinstance(automatic_daily_limit, bool)
                    or automatic_daily_limit < 0):
                raise ValueError(
                    "automatic_daily_limit must be a non-negative integer or None")
            if not expected_fingerprint:
                raise ValueError(
                    "automatic_daily_limit is only valid for fingerprinted approval")
        if (expected_evidence_verification is not None
                and not expected_fingerprint):
            raise ValueError(
                "expected evidence verification requires fingerprinted approval")
        if (expected_evidence_verification is not None
                and not isinstance(
                    expected_evidence_verification, EvidenceVerification)):
            raise TypeError(
                "expected_evidence_verification must be EvidenceVerification")
        if evidence_verifier is not None and not callable(evidence_verifier):
            raise TypeError("evidence_verifier must be callable or None")
        if not isinstance(target_context, bool):
            raise TypeError("target_context must be a boolean")
        into_path = os.path.abspath(into)
        with _exclusive_file_lock(self.lock_path):
            proposal, error = self._pending_proposal(proposal_id)
            if error:
                return error
            def failure(status, **fields):
                return {"ok": False, "status": status, "proposal_id": proposal.id, **fields}

            draft = self._draft_binding(proposal.id)
            if draft and _digest_json(proposal.source) != draft["source_hash"]:
                return failure("draft_source_changed")
            proposed_item = _declaration_for_source(ws, proposal.source)
            if (
                proposed_item is not None
                and proposed_item.kind in RESERVED_EDGE_KINDS
                and not target_context
            ):
                return failure("edge_target_context_required", hint=(
                    "use the explicit Edge confirmation API/CLI so the "
                    "proposal is recompiled in edges.mem or *.edges.mem"))

            prior = self._decision(proposal.id)
            applied = _applied_target_matches(proposal) if not prior else None
            if applied is False:
                return failure("target_marker_mismatch")
            if prior and prior.get("action") == "reject":
                proposal.status = "rejected"
                proposal.decided_at = str(prior.get("ts", ""))
                proposal.reject_reason = str(prior.get("reason", ""))
                _write_proposal(proposal)
                return failure("already_rejected")
            if prior and prior.get("action") == "approve" and prior.get("into"):
                # Recovery must finish the original target, even if a retry
                # accidentally supplies a different --into path.
                into_path = os.path.abspath(str(prior["into"]))
            elif applied:
                into_path = proposal._pending_approval["audit"]["into"]

            if draft and not applied and not prior:
                if not expected_review_fingerprint or target_context:
                    return failure("draft_review_fingerprint_required")
                if _draft_paths_hash(fresh_paths) != draft["paths_hash"]:
                    return failure("draft_workspace_mismatch")
                if not _draft_destination(into_path, fresh_paths, self.staging_dir):
                    return failure("invalid_draft_target")

            if expected_fingerprint:
                try:
                    self._validate_automatic_target(into_path, fresh_paths)
                except PolicyError as exc:
                    return failure("invalid_auto_merge_target", error=str(exc))
                if (automatic_daily_limit is not None
                        and self._automatic_routes_today(_utc_date())
                        > automatic_daily_limit):
                    return failure("daily_limit_reached")

            if applied:
                return self._finish_approval(proposal, proposal._pending_approval["audit"],
                                             warnings=[], recovered=True)

            current = _read_text(into_path)
            proposed_hash = (
                declaration_content_hash(proposed_item) if proposed_item is not None else "")
            marker_lines = _approval_marker_lines(current, proposal.id)
            marker_present = bool(marker_lines)
            content_present = (
                marker_present
                and _target_contains_exact_declaration(
                    current, proposal.source, ws.registry,
                    approved_source=(prior or {}).get("approved_source")))
            marker_valid = (
                marker_present
                and _approval_marker_valid(marker_lines, proposed_hash))
            if marker_present and not (content_present and marker_valid):
                return failure("target_marker_mismatch")
            already_merged = marker_present and content_present and marker_valid
            if draft and bool(prior) != already_merged:
                return failure("target_marker_mismatch")

            if expected_digest and not already_merged:
                try:
                    fresh_ws = Workspace.load(fresh_paths)
                    actual_fingerprint = (
                        review_fingerprint(fresh_paths, proposal, into_path, workspace=fresh_ws, current=current)
                        if expected_review_fingerprint else
                        workspace_fingerprint(fresh_paths, workspace=fresh_ws)
                    )
                except Exception as exc:
                    return failure("workspace_reload_failed", error=str(exc))
                if actual_fingerprint != expected_digest:
                    return failure("workspace_changed", expected_fingerprint=expected_digest,
                                   actual_fingerprint=actual_fingerprint,
                                   hint="Review the current proposal and workspace before retrying.")
                ws = fresh_ws
                if expected_evidence_verification is not None:
                    fresh_declaration = _declaration_for_source(
                        fresh_ws, proposal.source)
                    if evidence_verifier is None:
                        return failure("evidence_reverification_unavailable")
                    fresh_proof = _invoke_evidence_verifier(
                        evidence_verifier,
                        fresh_declaration.evidence if fresh_declaration else None,
                        fresh_paths,
                    )
                    expected = expected_evidence_verification
                    if not _evidence_verification_matches(expected, fresh_proof):
                        return failure("evidence_changed", reason=fresh_proof.reason)

            # A prior process may have atomically replaced the target and
            # crashed before persisting proposal status.  The source marker
            # makes the operation idempotent and lets us finish the decision.
            if already_merged:
                declaration_id = _declaration_id(proposal.source)
                warnings: List[dict] = []
                forced = False
            else:
                # Re-validate against the *current* workspace: it may have
                # changed since the proposal was staged.
                try:
                    ws, destination = _with_destination(
                        ws, into_path, current, reloaded=bool(expected_digest))
                except (ParseError, ValueError) as exc:
                    return failure("workspace_reload_failed", error=str(exc))
                if ws is None:
                    return failure("workspace_changed")
                if draft:
                    from memdsl.draft_review import _approval_blockers

                    blockers = _approval_blockers(
                        self, ws, proposal.source,
                        os.path.abspath(destination.file) if destination else into_path,
                        current, draft)
                    if blockers:
                        return failure("draft_blocked", blockers=blockers,
                                       hint="Recheck draft premises. " + ", ".join(blockers))
                if proposed_item is not None and proposed_item.module:
                    # A module statement covers the entire document, including
                    # its older declarations. Never relocate them via append.
                    if (len(parse_text(proposal.source).module_statements) > 1
                            or (destination and (destination.module or _document_items(destination)))):
                        return failure("target_module_conflict", hint=(
                            "Choose a new file or submit a declaration without a module statement."))
                if target_context:
                    result = self.validate_for_target(ws, proposal.source, into_path)
                elif destination and destination.module and proposed_item is not None:
                    # Reuse document context for the new declaration without
                    # changing the staged source, its marker or historical rows.
                    doc = parse_text(proposal.source, file=PROPOSAL_FILE_MARKER)
                    doc.module = doc.declarations[0].module = destination.module
                    doc.module_statements = list(destination.module_statements)
                    doc.uses[:0] = destination.uses
                    doc.use_statements[:0] = destination.use_statements
                    result = _validate_review_document(ws, doc, proposed_item.kind)
                else:
                    result = self.validate(ws, proposal.source)
                if not result.ok and (draft or not force):
                    return failure("stale_or_invalid", errors=result.errors, warnings=result.warnings,
                                   hint="fix the workspace or re-propose; --force overrides")
                declaration_id = result.declaration_id
                warnings = result.warnings
                forced = bool(force and not result.ok)

            details = {"by": by, "into": into_path, "declaration": declaration_id, "forced": forced, **extra}
            if not already_merged:
                if expected_review_fingerprint:
                    details["review_fingerprint"] = expected_review_fingerprint
                if proposed_hash and result.declaration is not None:
                    details["approved_source"] = {
                        "proposal_hash": proposed_hash,
                        "content_hash": declaration_content_hash(result.declaration),
                        "supersedes": result._resolved_supersedes,
                    }
                stamp = _now_iso()
                _audit_entry("approve", proposal.id, stamp, details)
                marker = f"# approved from proposal {proposal.id} content {proposed_hash} at {stamp}"
                block = "\n" + marker + "\n" + proposal.source.rstrip("\n") + "\n"
                os.makedirs(os.path.dirname(into_path) or ".", exist_ok=True)
                # Record where to look before replacing the source. A retry
                # can then distinguish an uncommitted intent from an applied one.
                proposal._pending_approval = {"marker": marker, "audit": details}
                _atomic_write(proposal.path, _proposal_text(proposal))
                _atomic_write(into_path, current + block)
            return self._finish_approval(proposal, details, warnings=warnings, recovered=already_merged)

    def reject(self, proposal_id: str, *, reason: str = "", by: str = "human") -> dict:
        with _exclusive_file_lock(self.lock_path):
            proposal, error = self._pending_proposal(proposal_id)
            if error:
                return error
            prior = self._decision(proposal.id)
            if not prior:
                applied = _applied_target_matches(proposal)
                if applied is False:
                    return {"ok": False, "status": "target_marker_mismatch", "proposal_id": proposal.id}
                if applied:
                    self._finish_approval(proposal, proposal._pending_approval["audit"], warnings=[], recovered=True)
                    return {"ok": False, "status": "already_approved", "proposal_id": proposal.id}
            if prior and prior.get("action") == "approve":
                proposal.status = "approved"
                proposal.decided_at = str(prior.get("ts", ""))
                proposal.merged_into = str(prior.get("into", ""))
                _write_proposal(proposal)
                return {"ok": False, "status": "already_approved",
                        "proposal_id": proposal.id}
            proposal.status = "rejected"
            proposal.reject_reason = _one_line(
                str((prior or {}).get("reason") or reason))
            decision = self._audit_once(
                "reject", proposal.id, True, by=by, reason=proposal.reject_reason)
            # The persisted decision is the timestamp authority. Reading the
            # clock again can disagree across a second boundary, including
            # when completing a previously interrupted proposal write.
            proposal.decided_at = str(decision["ts"])
            _write_proposal(proposal)
            return {"ok": True, "status": "rejected", "proposal_id": proposal.id}

    # ---- audit ----

    def audit_entries(self, strict: bool = True) -> List[dict]:
        """Return a defensive copy of readable append-only audit entries."""
        return copy.deepcopy(self._audit_entries(strict=strict))

    def record_audit(self, action: str, proposal_id: str = "", **details) -> dict:
        """Append a non-core operational event such as ``digest``.

        Decision actions are reserved for ReviewStore's gated methods, so a
        reporting caller cannot forge an approval or route record.
        """
        clean_action = _one_line(action)
        clean_proposal = _one_line(proposal_id)
        if not clean_action or clean_action != action:
            raise ValueError("audit action must be a non-empty single line")
        if clean_action in CORE_AUDIT_ACTIONS:
            raise ValueError(f"audit action {clean_action!r} is reserved")
        if clean_action not in OPERATIONAL_AUDIT_ACTIONS:
            raise ValueError(f"unknown audit action {clean_action!r}")
        extra = _validated_audit_extra(details, reserved=AUDIT_BASE_RESERVED)
        with _exclusive_file_lock(self.lock_path):
            self._audit_entries(strict=True)
            self._audit(clean_action, clean_proposal, **extra)
        return {
            "ok": True,
            "action": clean_action,
            "proposal_id": clean_proposal,
        }

    def _audit(self, action: str, proposal_id: str, /, **details) -> dict:
        os.makedirs(self.staging_dir, exist_ok=True)
        entry = _audit_entry(action, proposal_id, _now_iso(), details)
        # A JSON string may contain a lone surrogate. Preserve it as a JSON
        # escape while retaining ordinary UTF-8 text for all encodable input.
        with open(self.audit_path, "a", encoding="utf-8", errors="backslashreplace") as f:
            f.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return entry

    def _audit_once(
        self, action: str, proposal_id: str, strict: bool, /, **details,
    ) -> dict:
        if self._audit_index is not None:
            index = self._audit_index.refresh()
            if action in ("approve", "reject"):
                prior = index.decision(proposal_id)
                if prior and prior["action"] != action:
                    raise AuditLogError("conflicting review decision")
                if not index.first("propose", proposal_id):
                    raise AuditLogError("decision without a proposal")
            entry = index.first(action, proposal_id)
            if entry is not None:
                return entry
        else:
            for entry in self._audit_entries(strict=strict):
                if entry.get("action") == action and entry.get("proposal_id") == proposal_id:
                    return entry
        return self._audit(action, proposal_id, **details)

    def _audit_entries(self, *, strict: bool = False) -> List[dict]:
        if not os.path.lexists(self.audit_path):
            return []
        entries = []
        try:
            with open(self.audit_path, "r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, start=1):
                    try:
                        if strict and not line.endswith("\n"):
                            raise ValueError("partial audit line")
                        entry = _decode_audit_entry(line)
                        entries.append(entry)
                    except (json.JSONDecodeError, ValueError) as exc:
                        if strict:
                            message = (
                                exc.msg
                                if isinstance(exc, json.JSONDecodeError)
                                else str(exc))
                            raise AuditLogError(
                                f"invalid audit JSON: {message}",
                                line=line_number,
                            ) from exc
                        continue
        except (OSError, UnicodeError) as exc:
            if strict:
                raise AuditLogError(f"cannot read audit log: {exc}") from exc
            return []
        return entries

    def _automatic_routes_today(self, day: str) -> int:
        return len(_automatic_route_reservation_ids(self._audit_entries(strict=True), day))

    def _decision(self, proposal_id: str) -> Optional[dict]:
        if self._audit_index is not None:
            index = self._audit_index.refresh()
            if not index.first("propose", proposal_id):
                raise AuditLogError("missing proposal event")
            return index.decision(proposal_id)
        entries = [entry for entry in self._audit_entries(strict=True)
                   if entry.get("proposal_id") == proposal_id
                   and entry.get("action") in ("approve", "reject")]
        if len(entries) > 1:
            raise AuditLogError("duplicate or conflicting decision")
        return entries[0] if entries else None

    def audited_decisions(self) -> dict:
        """Return a defensive copy of all unique terminal decisions."""
        from memdsl.review_index import AuditIndex
        index = self._audit_index or AuditIndex(self.audit_path)
        return index.refresh().decisions()


# ---- proposal file format ----

def _applied_target_matches(proposal: Proposal) -> Optional[bool]:
    """None before replacement, otherwise whether the recorded source block is intact."""
    intent = proposal._pending_approval
    if intent is None:
        return None
    content = _read_text(intent["audit"]["into"])
    markers = _approval_marker_lines(content, proposal.id)
    if not markers:
        return None
    block = intent["marker"] + "\n" + proposal.source.rstrip("\n") + "\n"
    if markers != [intent["marker"]] or "\n" + block not in "\n" + content:
        return False
    approved = intent["audit"].get("approved_source")
    return not approved or _target_contains_exact_declaration(
        content, proposal.source, None, approved_source=approved)


def _write_proposal(proposal: Proposal) -> None:
    _atomic_write(proposal.path, _proposal_text(proposal))


def _proposal_text(proposal: Proposal) -> str:
    lines = [
        "# memdsl:proposal",
        f"# id: {proposal.id}",
        f"# status: {proposal.status}",
        f"# created_at: {proposal.created_at}",
    ]
    for name in _PROPOSAL_DETAILS:
        value = getattr(proposal, name)
        if value:
            lines.append(f"# {name}: {value}")
    if proposal.status == "pending" and proposal._pending_approval is not None:
        lines.append("# pending_approval: " + json.dumps(proposal._pending_approval, allow_nan=False))
    return "\n".join([*lines, HEADER_END, proposal.source])


def _read_proposal(path: str) -> Optional[Proposal]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return None
    return _parse_proposal_text(text, path, strict=False)


def _parse_proposal_text(text: str, path: str, *, strict: bool) -> Optional[Proposal]:
    # Unicode line separators inside quoted claims are literal DSL data.
    lines = iter(text.split("\n"))
    meta = {}
    for line in lines:
        if line.strip() == HEADER_END:
            break
        if line.startswith("# ") and ": " in line:
            key, _, value = line[2:].partition(": ")
            if strict and key.strip() in meta:
                raise ValueError("duplicate proposal header")
            meta[key.strip()] = value.strip()
    else:
        return None
    if "id" not in meta:
        return None
    pending = None
    if "pending_approval" in meta:
        pending = _strict_json(meta["pending_approval"]) if strict else json.loads(meta["pending_approval"])
        if strict and not isinstance(pending, dict):
            raise ValueError("invalid pending approval")
    proposal = Proposal(
        id=meta["id"], status=meta.get("status", "pending"), created_at=meta.get("created_at", ""),
        source="\n".join(lines).strip() + "\n", path=path,
        _pending_approval=pending,
        **{name: meta.get(name, "") for name in _PROPOSAL_DETAILS},
    )
    if strict and (not proposal.id or not proposal.created_at or not proposal.source.strip()
                   or proposal.status not in PROPOSAL_STATUSES or _proposal_text(proposal) != text):
        raise ValueError("non-canonical proposal")
    return proposal


def _proposal_source(source: str) -> str:
    """Match parse_file's universal newlines before validation and hashing."""
    return str(source or "").replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"


def _new_id() -> str:
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"p-{stamp}-{uuid.uuid4().hex[:6]}"


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _one_line(text: str) -> str:
    return " ".join(str(text or "").split())


def _diag(code: str, message: str) -> dict:
    return {"code": code, "severity": "error", "message": message, "line": 0}


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""


def _validation_workspace(ws: Workspace, *, replacing: str = "") -> Workspace:
    """Make independent source lists while sharing the existing registry and declarations."""
    def retain(items, *, paths=False):
        if not replacing:
            return list(items)
        return [item for item in items
                if os.path.abspath(item if paths else item.file) != replacing]

    return Workspace(
        declarations=retain(ws.declarations), explicit_edges=retain(ws.explicit_edges),
        edge_events=retain(ws.edge_events), files=retain(ws.files, paths=True),
        registry=ws.registry, documents=retain(ws.documents), schema_version=ws.schema_version,
        linking_visibility=ws.linking_visibility, enforcement_mode=ws.enforcement_mode,
        explicit_edges_enabled=ws.explicit_edges_enabled,
    )


def _with_destination(ws, into_path, current, *, reloaded):
    """Include a destination omitted by file-list or in-memory callers.

    A legacy workspace has no path-backed fingerprint. If its loaded target
    has since changed, ask for a new snapshot instead of validating stale data.
    """
    target = os.path.normcase(into_path)
    for doc in ws.documents:
        if os.path.normcase(os.path.abspath(doc.file)) == target:
            if not reloaded and parse_text(current, file=doc.file) != doc:
                return None, None
            return ws, doc
    doc = None
    if current:
        ws = _validation_workspace(ws)
        doc = parse_text(current, file=into_path)
        ws.add_document(doc)
    return ws, doc


def _validate_review_document(ws, document, kind, *, replacing=""):
    merged = _validation_workspace(ws, replacing=replacing)
    merged.add_document(document)
    collection, _, _ = _source_form(kind)
    item = getattr(merged, collection)[-1]

    def same_file(diagnostic):
        if replacing:
            return os.path.abspath(diagnostic.file) == replacing
        return diagnostic.file == PROPOSAL_FILE_MARKER

    compiled = ensure_compiled(merged)
    diagnostics = (d for d in lint(compiled) if same_file(d))
    result = _validation_result(item, diagnostics)
    # Persist the target identity at decision time. A later declaration can
    # make a formerly unambiguous short name ambiguous, or vice versa.
    if compiled.resolved_by_id.get(item.id) is item:
        result._resolved_supersedes = sorted({
            edge.target_id for edge in compiled.outgoing.get(item.id, ())
            if edge.relation == "supersedes" and edge.status == "resolved" and edge.target_id
        })
    return result


def _validation_result(item, diagnostics):
    errors, warnings = [], []
    for d in diagnostics:
        entry = {"code": d.code, "severity": d.severity, "message": d.message, "line": d.line}
        (errors if d.severity == "error" else warnings).append(entry)
    return ValidationResult(
        not errors, errors=errors, warnings=warnings, declaration_id=item.id, declaration=item)


def _declaration_id(source: str, *, unparseable: str = "", single: bool = False) -> str:
    try:
        doc = parse_text(source, file=PROPOSAL_FILE_MARKER)
    except ParseError:
        return unparseable
    items = _document_items(doc)
    if not items or (single and len(items) != 1):
        return ""
    item = items[0]
    _, _, canonical_kind = _source_form(item.kind)
    return f"{canonical_kind}:{item.name}"


def _declaration_for_source(
    ws: Workspace, source: str,
) -> Optional[ReviewableSource]:
    try:
        doc = parse_text(_proposal_source(source), file=PROPOSAL_FILE_MARKER)
    except ParseError:
        return None
    if len(_document_items(doc)) != 1:
        return None
    probe = Workspace(
        registry=ws.registry,
        schema_version=ws.schema_version,
        linking_visibility=ws.linking_visibility,
        enforcement_mode=ws.enforcement_mode,
        explicit_edges_enabled=ws.explicit_edges_enabled,
    )
    probe.add_document(doc)
    reviewable = probe.reviewable_sources()
    return reviewable[0] if len(reviewable) == 1 else None


def _approval_marker_lines(text: str, proposal_id: str) -> List[str]:
    prefix = f"# approved from proposal {proposal_id} "
    return [line for line in text.split("\n") if line.startswith(prefix)]


def _approval_marker_valid(lines: Sequence[str], content_hash: str) -> bool:
    if not content_hash:
        return False
    for line in lines:
        if f" content {content_hash} at " in line:
            return True
        # Backward-compatible v0.5 marker.  Recovery still requires exact
        # normalized declaration content, so this predictable comment alone
        # is never sufficient.
        if " content " not in line and " at " in line:
            return True
    return False


def _target_contains_exact_declaration(
    target_text: str, proposal_source: str, registry, *, approved_source=None,
) -> bool:
    # A retry after the source write may arrive through reject(), which
    # has no registry. Normalized hashes use only the literal source fields.
    probe = Workspace(explicit_edges_enabled=True) if registry is None else Workspace(
        registry=registry,
        schema_version=registry.workspace_schema_version,
        linking_visibility=registry.linking_visibility,
        enforcement_mode=registry.enforcement_mode,
        explicit_edges_enabled=registry.explicit_edges_enabled,
    )
    proposal = _declaration_for_source(probe, proposal_source)
    if proposal is None:
        return False
    expected = declaration_content_hash(proposal)
    if approved_source:
        # Never infer an original module from the current file on recovery.
        # Older decisions must still match the original proposal hash exactly.
        merged = approved_source.get("content_hash")
        if approved_source.get("proposal_hash", merged) != expected:
            return False
        expected = merged
    try:
        document = parse_text(target_text, file="<approval-target>")
    except ParseError:
        return False
    probe.add_document(document)
    return any(
        declaration.id == proposal.id and declaration_content_hash(declaration) == expected
        for declaration in probe.reviewable_sources())


def _audit_assessment_fields(assessment: RoutingAssessment) -> dict:
    return {
        "rule": assessment.rule,
        "reason_codes": list(assessment.reason_codes),
        "input_snapshot": assessment.input_snapshot,
        "content_hash": assessment.content_hash,
        "assessment_hash": assessment.assessment_hash,
    }


def _eligible_details(eligible: RoutingAssessment) -> dict:
    return {
        "eligible_route": eligible.decision.value,
        "eligible_rule": eligible.rule,
        "eligible_reason_codes": list(eligible.reason_codes),
        "eligible_assessment_hash": eligible.assessment_hash,
    }


def _assessment_details(assessment: RoutingAssessment, eligible: RoutingAssessment) -> dict:
    return {
        "policy_hash": assessment.policy_hash,
        "content_hash": assessment.content_hash,
        "assessment_hash": assessment.assessment_hash,
        "assessment": assessment.as_dict(),
        **_eligible_details(eligible),
    }


def _queued_submit_result(
    created: Mapping[str, object],
    assessment: RoutingAssessment,
    *,
    eligible: RoutingAssessment,
) -> dict:
    payload = dict(created)
    payload.update({
        "status": "pending_review",
        "route": "queued",
        "decision": assessment.decision.value,
        "route_rule": assessment.rule,
        "rule": assessment.rule,
        "tier": assessment.tier,
        "reason_codes": list(assessment.reason_codes),
        **_assessment_details(assessment, eligible),
    })
    return payload


def _no_policy_assessment(
    declaration: ReviewableSource,
    *,
    warnings_count: int,
    workspace_paths: Sequence[str],
    workspace: Workspace,
    write_auto_granted: bool,
) -> RoutingAssessment:
    fingerprint = ""
    if workspace_paths:
        try:
            fingerprint = workspace_fingerprint(
                workspace_paths, workspace=workspace)
        except Exception:
            fingerprint = ""
    content_hash = declaration_content_hash(declaration)
    snapshot = _input_snapshot(
        declaration, content_hash=content_hash, warnings_count=warnings_count,
        context=None, policy_version="", policy_hash=NO_POLICY_HASH, daily_limit=0,
        auto_approved_today=0, workspace_fingerprint=fingerprint,
        write_auto_granted=write_auto_granted,
    )
    edge_floor = requires_human_edge_review(declaration)
    return RoutingAssessment(
        decision=RoutingDecision.QUEUE,
        rule="floor:explicit_edge_human_review_required" if edge_floor else "no_policy",
        reason_codes=("explicit_edge_human_review_required", "policy_missing") if edge_floor else ("policy_missing",),
        policy_hash=NO_POLICY_HASH,
        content_hash=content_hash,
        input_snapshot=snapshot,
    )


def _validated_audit_extra(
    value: Optional[Mapping[str, object]], *, reserved: frozenset,
) -> dict:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError("audit metadata must be a mapping")
    invalid_keys = [
        key for key in value
        if not isinstance(key, str) or not key or key != _one_line(key)
    ]
    if invalid_keys:
        raise ValueError("audit metadata keys must be non-empty single-line strings")
    overlap = reserved & set(value)
    if overlap:
        raise ValueError(
            "audit metadata cannot override reserved field(s): "
            + ", ".join(sorted(overlap)))
    try:
        encoded = json.dumps(
            dict(value), ensure_ascii=False, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"audit metadata must be JSON-serializable: {exc}") from exc
    return json.loads(encoded)


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


def _strict_json(text):
    return json.loads(text, object_pairs_hook=_strict_audit_object,
                      parse_constant=_reject_audit_constant, parse_float=_finite_float)


def _decode_audit_entry(line):
    entry = _strict_json(line)
    _validate_audit_entry(entry)
    return entry


def _strict_audit_object(pairs) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate audit key {key!r}")
        result[key] = value
    return result


def _reject_audit_constant(value: str):
    raise ValueError(f"non-standard JSON constant {value!r}")


_AUDIT_STRING_FIELDS = {
    "propose": ("declaration",),
    "route": ("policy_hash", "decision", "rule", "content_hash",
              "assessment_hash"),
    "approve": ("by", "into", "declaration"),
    "reject": ("by",),
    "no_op": ("attempt_id", "duplicate_of", "existing_status",
              "declaration", "policy_hash", "rule", "content_hash",
              "assessment_hash"),
    "route_fallback": ("policy_hash", "original_rule", "content_hash",
                       "assessment_hash", "eligible_assessment_hash"),
    "digest": ("cursor_source",),
    "post_review": ("by", "verdict", "assessment_hash"),
}
_AUDIT_OTHER_FIELDS = {
    "route": ("reason_codes", "assessment"),
    "no_op": ("reason_codes", "assessment"),
    "approve": ("forced",),
    "route_fallback": ("reason_codes",),
    "digest": ("counts",),
}
_AUDIT_REQUIRED_FIELDS = {
    action: frozenset(names).union(_AUDIT_OTHER_FIELDS.get(action, ()))
    for action, names in _AUDIT_STRING_FIELDS.items()
}


def _audit_entry(action, proposal_id, stamp, details):
    overlap = AUDIT_BASE_RESERVED.intersection(details)
    if overlap:
        raise ValueError("audit details cannot override reserved field(s): " + ", ".join(sorted(overlap)))
    entry = {"ts": stamp, "action": action, "proposal_id": proposal_id}
    entry.update({k: v for k, v in details.items() if v not in ("", None)})
    _validate_audit_entry(entry)
    return entry


def _validate_audit_entry(entry: object) -> None:
    if not isinstance(entry, dict):
        raise ValueError("audit entry must be an object")
    missing = {"ts", "action", "proposal_id"} - set(entry)
    if missing:
        raise ValueError(
            "audit entry is missing field(s): " + ", ".join(sorted(missing)))
    if any(not isinstance(entry[key], str) for key in ("ts", "action", "proposal_id")):
        raise ValueError("audit ts, action, and proposal_id must be strings")
    if not entry["ts"] or not _one_line(entry["action"]):
        raise ValueError("audit ts and action must be non-empty")
    try:
        stamp = _dt.datetime.fromisoformat(entry["ts"])
    except ValueError as exc:
        raise ValueError("audit ts must be an ISO-8601 datetime") from exc
    if stamp.tzinfo is None:
        raise ValueError("audit ts must include a timezone")
    action = entry["action"]
    if action not in AUDIT_ACTIONS:
        raise ValueError(f"unknown audit action {action!r}")

    string_fields = _AUDIT_STRING_FIELDS[action]
    required = _AUDIT_REQUIRED_FIELDS[action]
    missing_action = required - set(entry)
    if missing_action:
        raise ValueError(
            f"{action} audit is missing field(s): "
            + ", ".join(sorted(missing_action)))

    if action not in ("digest", "no_op") and not entry["proposal_id"]:
        raise ValueError(f"{action} audit requires a proposal_id")
    for field_name in string_fields:
        value = entry.get(field_name)
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"{action} audit field {field_name!r} must be a non-empty string")

    if action == "propose" and entry["proposal_id"].startswith(_DRAFT_PREFIX):
        binding = entry.get("draft_binding")
        if not isinstance(binding, dict) or set(binding) != _DRAFT_FIELDS:
            raise ValueError("propose audit requires a complete draft binding")
        for key in binding:
            _require_sha256(binding[key], action, f"draft_binding.{key}")
    if action in {"route", "no_op", "route_fallback"}:
        for field_name in ("policy_hash", "content_hash", "assessment_hash"):
            _require_sha256(entry[field_name], action, field_name)
    if action == "route_fallback":
        _require_sha256(
            entry["eligible_assessment_hash"], action,
            "eligible_assessment_hash")
    if action == "post_review":
        _require_sha256(entry["assessment_hash"], action, "assessment_hash")
        if entry["verdict"] not in {"confirm", "flag"}:
            raise ValueError("post_review audit verdict must be 'confirm' or 'flag'")
    if action in {"route", "no_op", "route_fallback"}:
        _require_string_list(entry["reason_codes"], action, "reason_codes", allow_empty=(action == "route"))
    if action == "route":
        if entry["decision"] not in {"auto_approve", "queue"}:
            raise ValueError("route audit decision must be auto_approve or queue")
    if action in {"route", "no_op"}:
        if not isinstance(entry["assessment"], dict):
            raise ValueError(f"{action} audit assessment must be an object")
        _validate_assessment_binding(
            entry, entry["assessment"], action=action,
            allowed_decisions={"no_op"} if action == "no_op" else {"auto_approve", "queue"})
    if action == "route":
        eligible_core = {
            "eligible_route", "eligible_assessment_hash", "eligible_assessment",
        }
        present_eligible = eligible_core & set(entry)
        if present_eligible and present_eligible != eligible_core:
            raise ValueError(
                "route audit eligible fields must be present as a complete group")
        if present_eligible:
            if entry["eligible_route"] not in {"auto_approve", "queue"}:
                raise ValueError(
                    "route audit eligible_route must be auto_approve or queue")
            _require_sha256(
                entry["eligible_assessment_hash"], action,
                "eligible_assessment_hash")
            if not isinstance(entry["eligible_assessment"], dict):
                raise ValueError("route audit eligible_assessment must be an object")
            _validate_assessment_binding(
                entry,
                entry["eligible_assessment"],
                action="route eligible",
                allowed_decisions={"auto_approve", "queue"},
                envelope_prefix="eligible_",
            )
        if ("eligible_rule" in entry
                and (not isinstance(entry["eligible_rule"], str)
                     or not entry["eligible_rule"])):
            raise ValueError(
                "route audit eligible_rule must be a non-empty string")
        if "eligible_reason_codes" in entry:
            _require_string_list(
                entry["eligible_reason_codes"], action,
                "eligible_reason_codes", allow_empty=True)
    if action == "approve":
        if not isinstance(entry["forced"], bool):
            raise ValueError("approve audit forced must be a boolean")
        if "review_fingerprint" in entry:
            _require_sha256(entry["review_fingerprint"], action, "review_fingerprint")
        if "approved_source" in entry:
            approved = entry["approved_source"]
            if not isinstance(approved, dict):
                raise ValueError("approve audit approved_source must be an object")
            _require_sha256(approved.get("content_hash"), action, "approved_source.content_hash")
            if "proposal_hash" in approved:
                _require_sha256(approved["proposal_hash"], action, "approved_source.proposal_hash")
            _require_string_list(approved.get("supersedes"), action, "approved_source.supersedes",
                                 allow_empty=True)
    if action == "digest" and not isinstance(entry["counts"], dict):
        raise ValueError("digest audit counts must be an object")


def _require_sha256(value: object, action: str, field_name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise ValueError(
            f"{action} audit field {field_name!r} must be a full SHA-256")


def _validate_assessment_binding(
    envelope: Mapping[str, object],
    assessment: Mapping[str, object],
    *,
    action: str,
    allowed_decisions: set,
    envelope_prefix: str = "",
) -> None:
    required = {
        "decision", "rule", "reason_codes", "policy_hash", "content_hash",
        "input_snapshot",
    }
    allowed_fields = required | {"tier", "sample_bucket", "assessment_hash"}
    unknown = sorted(set(assessment) - allowed_fields)
    if unknown:
        raise ValueError(
            f"{action} assessment has unknown field(s): {', '.join(unknown)}")
    missing = sorted(required - set(assessment))
    if missing:
        raise ValueError(
            f"{action} assessment is missing field(s): {', '.join(missing)}")
    if assessment["decision"] not in allowed_decisions:
        raise ValueError(f"{action} assessment has an invalid decision")
    if not isinstance(assessment["rule"], str) or not assessment["rule"]:
        raise ValueError(f"{action} assessment rule must be a non-empty string")
    _require_string_list(
        assessment["reason_codes"], action, "assessment.reason_codes",
        allow_empty=(action.startswith("route")))
    for key in ("policy_hash", "content_hash"):
        _require_sha256(assessment[key], action, "assessment." + key)
    if not isinstance(assessment["input_snapshot"], dict):
        raise ValueError(f"{action} assessment input_snapshot must be an object")
    if ("tier" in assessment
            and (not isinstance(assessment["tier"], str)
                 or not assessment["tier"])):
        raise ValueError(f"{action} assessment tier must be a non-empty string")
    if "sample_bucket" in assessment:
        bucket = assessment["sample_bucket"]
        if (not isinstance(bucket, int) or isinstance(bucket, bool)
                or not 0 <= bucket <= 99):
            raise ValueError(
                f"{action} assessment sample_bucket must be an integer 0..99")

    calculated = _canonical_assessment_hash(assessment)
    hash_field = envelope_prefix + "assessment_hash"
    if envelope.get(hash_field) != calculated:
        raise ValueError(
            f"{action} envelope {hash_field} does not match assessment content")

    field_pairs = {
        envelope_prefix + "route": "decision",
        envelope_prefix + "rule": "rule",
        envelope_prefix + "reason_codes": "reason_codes",
    }
    if not envelope_prefix:
        field_pairs.update((key, key) for key in ("decision", "policy_hash", "content_hash"))
    for envelope_field, assessment_field in field_pairs.items():
        if (envelope_field in envelope
                and envelope[envelope_field] != assessment[assessment_field]):
            raise ValueError(
                f"{action} envelope {envelope_field} does not match assessment")
    if envelope_prefix:
        for key in ("policy_hash", "content_hash"):
            if assessment[key] != envelope.get(key):
                raise ValueError(f"{action} assessment {key} does not match route envelope")
    else:
        if "input_snapshot" in envelope and envelope["input_snapshot"] != assessment["input_snapshot"]:
            raise ValueError(f"{action} envelope input_snapshot does not match assessment")
        for key in ("tier", "sample_bucket"):
            if envelope.get(key) != assessment.get(key):
                raise ValueError(f"{action} envelope {key} does not match assessment")


def _canonical_assessment_hash(assessment: Mapping[str, object]) -> str:
    embedded = assessment.get("assessment_hash")
    if embedded is not None:
        _require_sha256(embedded, "assessment", "assessment_hash")
    base = {
        key: value for key, value in assessment.items()
        if key != "assessment_hash"
    }
    canonical = _canonical_json(base, subject="assessment")
    calculated = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if embedded is not None and embedded != calculated:
        raise ValueError(
            "assessment embedded assessment_hash does not match assessment content")
    return calculated


def _require_string_list(
    value: object,
    action: str,
    field_name: str,
    *,
    allow_empty: bool = False,
) -> None:
    if (not isinstance(value, list) or (not allow_empty and not value)
            or any(not isinstance(item, str) or not item for item in value)):
        raise ValueError(
            f"{action} audit field {field_name!r} must be a non-empty string list")


def _utc_date() -> str:
    return _dt.datetime.now(_dt.timezone.utc).date().isoformat()


def _invoke_evidence_verifier(
    verifier: Optional[EvidenceVerifier],
    evidence: Optional[Mapping[str, object]],
    workspace_paths: Sequence[str],
) -> EvidenceVerification:
    """Call a host verifier without allowing failures to become trust."""
    if verifier is None:
        return EvidenceVerification.unverified(
            "evidence_verifier_unavailable", evidence=evidence)
    return _verification_result(
        evidence, lambda: verifier(evidence, workspace_paths), lambda: _callable_name(verifier))


def _verification_result(evidence, invoke, verifier_name):
    """Convert a failed or invalid host callback to an unverified attestation."""
    def unverified(reason):
        return EvidenceVerification.unverified(reason, verifier=verifier_name(), evidence=evidence)

    try:
        proof = invoke()
    except Exception:
        return unverified("evidence_verifier_exception")
    if not isinstance(proof, EvidenceVerification):
        return unverified("evidence_verifier_invalid_result")
    return proof


def _evidence_verification_matches(
    expected: EvidenceVerification,
    actual: EvidenceVerification,
) -> bool:
    return bool(
        expected.verified
        and actual.verified
        and actual.verifier == expected.verifier
        and actual.source_digest == expected.source_digest
        and actual.quote_digest == expected.quote_digest
        and actual.evidence_digest == expected.evidence_digest
    )


def _automatic_route_reservation_ids(
    entries: Sequence[dict], day: str,
) -> set:
    """Replay the same route reservations used by ReviewStore's daily quota."""
    return {
        str(entry.get("proposal_id", ""))
        for entry in entries
        if str(entry.get("ts", ""))[:10] == day
        and entry.get("action") == "route"
        and entry.get("decision") == "auto_approve"
        and entry.get("proposal_id")
    }


def _callable_name(value: object) -> str:
    name = getattr(value, "__name__", "")
    return " ".join(name.split()) if isinstance(name, str) else ""


def _normalized_workspace_paths(value) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (str, os.PathLike)):
        items = [value]
    else:
        try:
            items = list(value)
        except TypeError as exc:
            raise TypeError("workspace paths must be a path or sequence of paths") from exc
    paths: List[str] = []
    for raw in items:
        try:
            text = os.fspath(raw)
        except TypeError as exc:
            raise TypeError("workspace paths must contain only path-like values") from exc
        if not isinstance(text, str) or not text.strip():
            raise ValueError("workspace paths must not contain empty values")
        absolute = os.path.abspath(text)
        if absolute not in paths:
            paths.append(absolute)
    return paths


def _validated_reason_codes(value: Sequence[str]) -> List[str]:
    if isinstance(value, str):
        raise TypeError("blocking_reasons must be a sequence, not a string")
    result: List[str] = []
    for raw in value:
        if not isinstance(raw, str) or not raw or raw != _one_line(raw):
            raise ValueError(
                "blocking_reasons must contain non-empty single-line strings")
        if raw not in result:
            result.append(raw)
    return result


def _draft_paths_hash(paths):
    """Bind the local source roots separately from portable content digests."""
    return _digest_json([(os.path.normcase(p), os.path.normcase(os.path.realpath(p)))
                         for p in paths])


def _draft_destination(target, paths, staging):
    """A draft must land in a loaded source, never a detached or staging file."""
    real = os.path.realpath(target)
    if (not target.endswith(".mem") or os.path.islink(target)
            or _contained(real, os.path.realpath(staging))):
        return False
    for path in paths:
        if not os.path.isdir(path):
            if os.path.normcase(path) == os.path.normcase(target):
                return True
            continue
        if not _contained(target, path):
            continue
        relative = os.path.relpath(target, path)
        if ".memdsl" in relative.lower().split(os.sep):
            continue
        # os.walk does not follow directory symlinks.
        expected = os.path.join(os.path.realpath(path), relative)
        if os.path.normcase(real) == os.path.normcase(expected):
            return True
    return False


def review_fingerprint(
    workspace_paths: Sequence[str], proposal: Proposal, into: str, *,
    workspace: Optional[Workspace] = None, current: Optional[str] = None,
) -> str:
    """Bind a manual review to the observed source, proposal and destination.

    An explicit destination need not be among the input files. Include it even
    for a single-file workspace. Only the digest is persisted in the audit.
    """
    paths = _normalized_workspace_paths(workspace_paths)
    if workspace is None:
        # Collect schema inputs without parsing memory twice before approval.
        workspace = Workspace(registry=registry_for_paths(paths))
    return _digest_json({
        "workspace": workspace_fingerprint(paths, workspace=workspace),
        "proposal_id": proposal.id,
        "source": proposal.source,
        "into": os.path.normcase(os.path.abspath(into)),
        "destination": os.path.normcase(os.path.realpath(into)),
        "current": _read_text(into) if current is None else current,
    })


def workspace_fingerprint(
    workspace_paths: Sequence[str], *, workspace: Optional[Workspace] = None,
) -> str:
    """Hash every loaded memory, manifest, and registry schema input.

    Entries use root-relative labels plus full content digests, making the
    aggregate stable without writing machine-specific absolute paths to audit.
    """
    paths = _normalized_workspace_paths(workspace_paths)
    if not paths:
        raise ValueError("workspace fingerprint requires at least one path")
    ws = workspace or Workspace.load(paths)
    roots: List[str] = []
    files = set()
    bindings = SourceBindings()
    for path in paths:
        root = path if os.path.isdir(path) else os.path.dirname(path)
        root_real = os.path.realpath(root)
        if root_real not in roots:
            roots.append(root_real)
        if os.path.isdir(path):
            for current_root, _dirs, names in source_directories(path, parallel_reads=os.name == "nt"):
                for name in names:
                    if name.endswith(".mem"):
                        files.add(bindings.resolve(os.path.join(current_root, name)))
        else:
            files.add(bindings.resolve(path))
        manifest = os.path.join(root, "memdsl.json")
        if os.path.isfile(manifest):
            files.add(bindings.resolve(manifest))
    for schema_path in ws.registry.schema_files:
        files.add(bindings.resolve(schema_path))

    entries = []
    for path in sorted(files, key=lambda item: os.path.normcase(item)):
        if not os.path.isfile(path):
            raise OSError(f"workspace fingerprint input is missing: {path}")
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        entries.append({
            "path": _fingerprint_label(path, roots),
            "sha256": digest,
        })
    entries.extend(bindings.entries(paths))
    return _digest_json(entries)


def _atomic_write(path: str, text: str) -> None:
    """Replace one text file atomically and durably on the same filesystem."""
    with _atomic_output(path, prefix=".memdsl-") as handle:
        handle.write(text)


def _replace_windows(source: str, destination: str) -> None:
    """Retry only a denied rename while both filesystem entries are unchanged.

    A short-lived reader without delete sharing can temporarily block a
    replacement. Never repeat validation, a write, an audit event or approval.
    The caller retains its ordinary transaction lock.
    """
    def entry(path):
        try:
            value = os.lstat(path)
        except FileNotFoundError:
            return None
        return (value.st_dev, value.st_ino, value.st_mode, value.st_size,
                value.st_mtime_ns, value.st_ctime_ns)

    staged, prior = entry(source), entry(destination)
    if staged is None:
        raise FileNotFoundError(source)
    delays = iter((0.01, 0.025, 0.05, 0.1, 0.2))
    while True:
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            delay = next(delays, None)
            if delay is None:
                raise
            time.sleep(delay)
            if entry(source) != staged or entry(destination) != prior:
                raise


@contextmanager
def _atomic_output(path: str, **temporary_options):
    """Flush and replace only after the caller has written the complete new file."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(suffix=".tmp", dir=directory, **temporary_options)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "nt":
            _replace_windows(temp_path, path)
        else:
            os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


@contextmanager
def _exclusive_file_lock(
    path: str,
    *,
    timeout_seconds: float = 10.0,
    poll_interval: float = 0.05,
):
    """Cross-platform process lock with a bounded, structured timeout."""
    if (not isinstance(timeout_seconds, (int, float))
            or isinstance(timeout_seconds, bool) or timeout_seconds < 0):
        raise ValueError("timeout_seconds must be a non-negative number")
    if (not isinstance(poll_interval, (int, float))
            or isinstance(poll_interval, bool) or poll_interval <= 0):
        raise ValueError("poll_interval must be a positive number")
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    handle = open(path, "a+b")
    acquired = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + float(timeout_seconds)
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except (BlockingIOError, OSError) as exc:
                if isinstance(exc, OSError) and exc.errno not in {
                        errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReviewLockTimeout(path, float(timeout_seconds)) from exc
                time.sleep(min(float(poll_interval), remaining))
        try:
            yield
        finally:
            if acquired:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()
