"""Canonical wire bytes and checked cursors shared by bounded read APIs."""

import base64
import hashlib
import json
from operator import attrgetter as _attrgetter
from typing import NamedTuple


_DIAGNOSTIC_FIELDS = ("code", "severity", "message", "file", "line", "decl_id")
_diagnostic_values = _attrgetter(*_DIAGNOSTIC_FIELDS)


def _diagnostic_fields(item):
    return dict(zip(_DIAGNOSTIC_FIELDS, _diagnostic_values(item)))


def clip_text(text: "str", max_chars: "int") -> "str":
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "…"


def canonical_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def json_size(value: object) -> int:
    return len(canonical_bytes(value))


def digest_json(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def fitting_prefix(items, fits):
    """Find the longest prefix when positive partial-page sizes are monotone.

    Callers check the final page separately if its cursor disappears.
    Doubling before bisection keeps tiny budgets cheap on large inputs.
    """
    low, high = 0, 1
    while high < len(items) and fits(items[:high]):
        low, high = high, high * 2
    high = min(high, len(items))
    while low < high:
        mid = (low + high + 1) // 2
        if fits(items[:mid]):
            low = mid
        else:
            high = mid - 1
    return items[:low]


def _blocked_page(schema, view, counts, *, surface, max_bytes):
    payload = {
        "ok": False, "schema_version": schema, "status": "compiler_error", "view": view,
        **counts,
        "truncated": False, "next_cursor": None, "completeness": "blocked",
        "next_actions": ["Run lint and repair blocking identity/source diagnostics."],
    }
    if json_size(payload) > max_bytes:
        raise ValueError(f"max_bytes is too small for the {surface} error envelope")
    return payload


def bounded_integer(value, name: str, *, minimum: int, maximum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _checksum(contract: str, body: str) -> str:
    return hashlib.sha256((contract + ":" + body).encode("ascii")).hexdigest()[:24]


def encode_page(payload: dict, contract: str) -> str:
    body = base64.urlsafe_b64encode(canonical_bytes(payload)).decode("ascii").rstrip("=")
    return body + "." + _checksum(contract, body)


def decode_page(token, *, contract, version, source, view, request, error, mismatch):
    try:
        body, checksum = token.split(".", 1)
        if checksum != _checksum(contract, body):
            raise ValueError("checksum")
        padded = body + "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except ValueError as exc:
        raise error("invalid_cursor", "cursor is malformed or has invalid integrity") from exc
    if not isinstance(payload, dict) or payload.get("v") != version:
        raise error("invalid_cursor", "cursor version is unsupported")
    if payload.get("s") != source or payload.get("w") != view:
        raise error("cursor_stale", "source fingerprint or view id changed")
    if payload.get("r") != request:
        raise error("cursor_mismatch", mismatch)
    return payload

class PageCursor(NamedTuple):
    contract: str
    version: int
    error: type
    mismatch: str
    offsets: tuple
    invalid_offset: str

    def encode(self, view, request_hash, *positions):
        payload = {
            "v": self.version,
            "s": view.context.source_fingerprint,
            "w": view.view_id,
            "r": request_hash,
            **dict(zip(self.offsets, positions)),
        }
        return encode_page(payload, self.contract)

    def decode(self, token, view, request_hash):
        payload = decode_page(
            token, contract=self.contract, version=self.version,
            source=view.context.source_fingerprint, view=view.view_id,
            request=request_hash, error=self.error, mismatch=self.mismatch,
        )
        positions = tuple(payload.get(key) for key in self.offsets)
        if any(type(value) is not int or value < 0 for value in positions):
            raise self.error("invalid_cursor", self.invalid_offset)
        return positions
