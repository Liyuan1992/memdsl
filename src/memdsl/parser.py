"""Parser for `.mem` source files.

Grammar (v0.4):

    document    := (module_stmt | use_stmt | declaration)*
    module_stmt := 'module' DOTTED_NAME
    use_stmt    := 'use' DOTTED_NAME
    declaration := KIND NAME block
    block       := '{' entry* '}'
    entry       := FIELD ':' value | FIELD block
    value       := STRING | ATOM | list
    list        := '[' (value (',' value)*)? ']'

ATOM covers bare identifiers, dotted symbols, numbers, dates
(2026-06-15), and call-like scope forms such as project("Aurora"),
which are kept verbatim as strings.

Comments start with '#' and run to end of line.

In a workspace-v3 consumer, the reserved kinds ``relation_edge`` /
``explicit_edge`` and their ``*_event`` lifecycle records are classified into
dedicated Document collections. Workspace loading, not tokenization, enforces
the v3 feature gate so v1/v2 remain fail-closed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any, List, Optional, Tuple


EXPLICIT_EDGE_KINDS = frozenset({"relation_edge", "explicit_edge"})
EDGE_EVENT_KINDS = frozenset({"relation_edge_event", "explicit_edge_event"})


class ParseError(Exception):
    def __init__(self, message: str, file: str = "<text>", line: int = 0):
        self.file = file
        self.line = line
        super().__init__(f"{file}:{line}: {message}")


@dataclass
class Token:
    kind: str  # 'atom' | 'string' | 'punct'
    value: str
    line: int


@dataclass
class _StringList(Token):
    items: List[str]


@dataclass
class _PackedField(Token):
    item: Any
    item_kind: str = "string"


_PUNCT = frozenset("{}[]:,")
_AUTHORITY_FIELDS = frozenset({"lifecycle", "status", "as_of", "valid_until", "evidence"})
_ATOM = re.compile(r'[^ \t\r\n#{}\[\]:,"(]+')
# Pack simple string and atom fields. A bare atom must end at a token
# boundary (never before a call's opening parenthesis or within its name).
_ATOM_OR_FIELD = re.compile(
    r'([^ \t\r\n#{}\[\]:,"(]+)(?:[ \t]*:[ \t]*'
    r'(?:"([^"\\\r\n]*)"|([^ \t\r\n#{}\[\]:,"(]+)(?=[ \t\r\n#{}\[\]:,"]|\Z))?)?')
_QUOTED = re.compile(r'"([^"\\]*(?:\\[\s\S][^"\\]*)*)"')
_ESCAPED = re.compile(r'\\([\s\S])')
_ESCAPES = {"n": "\n", "t": "\t"}
# This grammar admits only literal lists whose escapes have identical DSL
# and JSON meanings. Other DSL values continue through the regular parser.
_JSON_STRING = r'"[^"\\]*(?:\\["\\/nt][^"\\]*)*"'
_GAP = r"[ \t\r\n]*"
_STRING_LIST = re.compile(r"\[" + _GAP + _JSON_STRING + "(?:" + _GAP + "," +
                          _GAP + _JSON_STRING + ")*" + _GAP + r"\]")
_ARRAY_READER = json.JSONDecoder(strict=False)


def _pack_list(tokens, text, start, line, key=None):
    value, end = _ARRAY_READER.raw_decode(text, start)
    if key is None:
        tokens.append(_StringList("punct", "[", line, value))
    else:
        tokens.append(_PackedField("atom", key, line, value, "list"))
    line += text.count("\n", start, end)
    tokens.append(Token("punct", "]", line))
    return end, line


def _tokenize(text: str, file: str, *, pack_fields: bool = False) -> List[Token]:
    tokens: List[Token] = []
    i, line = 0, 1
    n = len(text)
    pack_string_lists = type(text) is str
    while i < n:
        ch = text[i]
        start = i
        start_line = line
        if ch in " \t\r\n":
            line += ch == "\n"
            i += 1
            continue
        if ch == "#":
            newline = text.find("\n", i)
            i = n if newline < 0 else newline
            continue
        if pack_string_lists and ch == "[" and _STRING_LIST.match(text, i):
            i, line = _pack_list(tokens, text, i, line)
            continue
        if ch in _PUNCT:
            tokens.append(Token("punct", ch, line))
            i += 1
            continue
        if ch == '"':
            quoted = _QUOTED.match(text, i)
            if quoted is None:
                raise ParseError("unterminated string", file, start_line)
            value = quoted[1]
            line += value.count("\n")
            if "\\" in value:
                value = _ESCAPED.sub(lambda m: _ESCAPES.get(m[1], m[1]), value)
            tokens.append(Token("string", value, start_line))
            i = quoted.end()
            continue
        if ch != "(":
            field = (_ATOM_OR_FIELD if pack_fields else _ATOM).match(text, i)
            i = field.end()
            if pack_fields and i > field.end(1):
                if field[2] is not None:
                    tokens.append(_PackedField("atom", field[1], line, field[2]))
                elif field[3] is not None:
                    tokens.append(_PackedField("atom", field[1], line, field[3], "atom"))
                elif i < n and text[i] == "[" and _STRING_LIST.match(text, i):
                    i, line = _pack_list(tokens, text, i, line, field[1])
                else:
                    tokens.append(Token("atom", field[1], line))
                    tokens.append(Token("punct", ":", line))
                continue
        if text.startswith("(", i):
            # A call-like atom includes its balanced parentheses verbatim.
            i += 1
            depth = 1
            while i < n and depth:
                ch = text[i]
                depth += (ch == "(") - (ch == ")")
                line += ch == "\n"
                i += 1
        tokens.append(Token("atom", text[start:i], start_line))
    return tokens


@dataclass
class _RawSource:
    kind: str
    name: str
    fields: dict  # str -> str | list | dict (nested block)
    file: str
    line: int
    module: Optional[str] = None


class RawDeclaration(_RawSource):
    """One memory declaration before type resolution."""


class RawExplicitEdge(_RawSource):
    """One first-class explicit Edge source declaration."""


class RawEdgeLifecycleEvent(_RawSource):
    """One append-only lifecycle event for a stable explicit Edge id."""


def _source_form(kind):
    """Collection, raw constructor, and canonical kind for one source spelling."""
    if kind in EXPLICIT_EDGE_KINDS:
        return "explicit_edges", RawExplicitEdge, "relation_edge"
    if kind in EDGE_EVENT_KINDS:
        return "edge_events", RawEdgeLifecycleEvent, "relation_edge_event"
    return "declarations", RawDeclaration, kind


def _document_items(doc):
    return [*doc.declarations, *doc.explicit_edges, *doc.edge_events]


@dataclass(frozen=True)
class SourceStatement:
    """One document-level module/use statement with source location."""

    value: str
    line: int


@dataclass
class Document:
    module: Optional[str]
    uses: List[str] = field(default_factory=list)
    declarations: List[RawDeclaration] = field(default_factory=list)
    explicit_edges: List[RawExplicitEdge] = field(default_factory=list)
    edge_events: List[RawEdgeLifecycleEvent] = field(default_factory=list)
    file: str = "<text>"
    module_statements: List[SourceStatement] = field(default_factory=list)
    use_statements: List[SourceStatement] = field(default_factory=list)


class _Parser:
    def __init__(self, tokens: List[Token], file: str):
        self.tokens = tokens
        self.file = file
        self.pos = 0
        self.end = len(tokens)

    def _peek(self) -> Optional[Token]:
        return self.tokens[self.pos] if self.pos < self.end else None

    def _next(self) -> Token:
        if self.pos == self.end:
            last_line = self.tokens[-1].line if self.tokens else 0
            raise ParseError("unexpected end of file", self.file, last_line)
        tok = self.tokens[self.pos]
        if isinstance(tok, _PackedField):
            # A field-shaped sequence outside a block still has the original
            # three-token grammar and diagnostics.
            value = (_StringList("punct", "[", tok.line, tok.item)
                     if tok.item_kind == "list" else Token(tok.item_kind, tok.item, tok.line))
            self.tokens[self.pos:self.pos + 1] = (
                Token("atom", tok.value, tok.line), Token("punct", ":", tok.line),
                value)
            self.end += 2
            tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def _expect_punct(self, ch: str) -> Token:
        tok = self._next()
        if tok.kind != "punct" or tok.value != ch:
            raise ParseError(f"expected '{ch}', got '{tok.value}'", self.file, tok.line)
        return tok

    def parse_document(self) -> Document:
        doc = Document(module=None, file=self.file)
        while self._peek() is not None:
            tok = self._next()
            if tok.kind != "atom":
                raise ParseError(f"expected keyword or kind, got '{tok.value}'", self.file, tok.line)
            name = self._next()
            kind = tok.value
            if name.kind != "atom":
                expected = {"module": "expected module name", "use": "expected symbol after 'use'"}
                raise ParseError(expected.get(kind, f"expected declaration name after '{kind}'"),
                                 self.file, name.line)
            if kind == "module":
                doc.module = name.value
                doc.module_statements.append(SourceStatement(name.value, tok.line))
            elif kind == "use":
                doc.uses.append(name.value)
                doc.use_statements.append(SourceStatement(name.value, tok.line))
            else:
                fields = self._parse_block()
                collection, raw_type, _ = _source_form(kind)
                getattr(doc, collection).append(raw_type(
                    kind=kind, name=name.value, fields=fields, file=self.file, line=tok.line))
        for item in _document_items(doc):
            item.module = doc.module
        return doc

    def _parse_block(self, parent=None) -> dict:
        self._expect_punct("{")
        fields: dict = {}
        while True:
            tok = self._peek()
            if tok is None:
                raise ParseError("unterminated block", self.file, self.tokens[-1].line)
            if tok.kind == "punct" and tok.value == "}":
                self._next()
                return fields
            if isinstance(tok, _PackedField):
                # Packed lists retain their closing bracket for diagnostics.
                self.pos += 2 if tok.item_kind == "list" else 1
                value = tok.item
            else:
                self._next()
                if tok.kind != "atom":
                    raise ParseError(f"expected field name, got '{tok.value}'", self.file, tok.line)
                sep = self._peek()
                if sep is not None and sep.kind == "punct" and sep.value == ":":
                    self._next()
                    value = self._parse_value()
                elif sep is not None and sep.kind == "punct" and sep.value == "{":
                    value = self._parse_block(tok.value)
                else:
                    got = sep.value if sep else "end of file"
                    raise ParseError(f"expected ':' or '{{' after '{tok.value}', got '{got}'",
                                     self.file, tok.line)
            key = tok.value
            if (key in fields and fields[key] != value and (
                    (parent in (None, "lifecycle") and key in _AUTHORITY_FIELDS)
                    or (parent == "evidence" and key in {"source", "quote"}))):
                raise ParseError(f"conflicting values for '{key}'", self.file, tok.line)
            fields[key] = value

    def _parse_value(self) -> Any:
        tok = self._peek()
        if tok is None:
            raise ParseError("expected value", self.file, self.tokens[-1].line)
        if tok.kind == "punct" and tok.value == "[":
            return self._parse_list()
        tok = self._next()
        if tok.kind in ("string", "atom"):
            return tok.value
        raise ParseError(f"unexpected value '{tok.value}'", self.file, tok.line)

    def _parse_list(self) -> List[Any]:
        opening = self._expect_punct("[")
        if isinstance(opening, _StringList):
            self.pos += 1  # the closing bracket is the next token
            return opening.items
        items: List[Any] = []
        while True:
            tok = self._peek()
            if tok is None:
                raise ParseError("unterminated list", self.file, self.tokens[-1].line)
            if tok.kind == "punct" and tok.value == "]":
                self._next()
                return items
            items.append(self._parse_value())
            tok = self._peek()
            if tok is not None and tok.kind == "punct" and tok.value == ",":
                self._next()


def parse_text(text: str, file: str = "<text>") -> Document:
    """Parse `.mem` source text into a Document."""
    return _Parser(_tokenize(text, file, pack_fields=type(text) is str), file).parse_document()


def parse_file(path: str) -> Document:
    """Parse a `.mem` file into a Document."""
    with open(path, "r", encoding="utf-8") as f:
        return parse_text(f.read(), file=path)


def _copy_container(value):
    if type(value) is list:
        return [v if type(v) is str else _copy_container(v) for v in value]
    return {k: v if type(v) is str else _copy_container(v) for k, v in value.items()}


def _copy_document(doc):
    # Never share mutable source records or nested fields across compiles.
    # SourceStatement objects are frozen and contain only immutable scalars.
    def copy_records(records):
        return [type(r)(r.kind, r.name, _copy_container(r.fields), r.file, r.line, r.module)
                for r in records]

    return Document(doc.module, doc.uses.copy(), copy_records(doc.declarations),
                    copy_records(doc.explicit_edges), copy_records(doc.edge_events),
                    doc.file, doc.module_statements.copy(), doc.use_statements.copy())


class _SyntaxCache:
    """One load attempt. Only publish entries after a stable compile."""

    def __init__(self, previous):
        self.previous = previous
        self.entries = {}
        self.remaining = 16 * 1024 * 1024  # budget in UTF-8 source bytes

    def read(self, path):
        with open(path, "r", encoding="utf-8") as stream:
            text = stream.read()
        if len(text) > self.remaining or len(self.entries) >= 1024:
            return parse_text(text, file=path)
        encoded = text.encode("utf-8")
        if len(encoded) > self.remaining:
            return parse_text(text, file=path)
        self.remaining -= len(encoded)
        digest = hashlib.sha256(encoded).digest()
        entry = self.previous.get(path)
        if entry is None or entry[0] != digest:
            entry = (digest, parse_text(text, file=path))
        self.entries[path] = entry
        return _copy_document(entry[1])
