"""Public parser semantics for string lists, fallback syntax and diagnostics."""
import itertools
import json
import pytest

from memdsl.parser import ParseError, parse_text


@pytest.mark.parametrize("inside", ["normal\nline", "escaped\\\nline", "\\\n\\\n", "\\n", "\\t", "\\\\\n"])
@pytest.mark.parametrize("field", ['"{}"', '["{}"]', '["first", "{}"]'])
def test_source_locations_follow_physical_newlines(inside, field):
    prefix = "fact first { value: " + field.format(inside) + " }\n"
    expected_line = 1 + prefix.count("\n")
    document = parse_text(prefix + "fact next {}", file="fixture.mem")
    assert document.declarations[-1].line == expected_line
    with pytest.raises(ParseError) as error:
        parse_text(prefix + '"unterminated', file="fixture.mem")
    assert (error.value.file, error.value.line) == ("fixture.mem", expected_line)


def outcome(source):
    try:
        return parse_text(source, file="fixture.mem")
    except ParseError as error:
        return error.file, error.line, str(error)


def test_scalar_fields_across_grammar_positions_match_unpacked_input():
    class PlainSource(str):
        pass

    fields = ('key: "amber"', 'key : ""', 'key: "标签"', 'key: "first\nsecond"',
              'key: ["plain", "second"]', 'key: "escaped\\nvalue"', 'key: "unfinished')
    contexts = ("%s", "module %s", "fact %s {}", "fact f { %s }", "fact f { item: [%s] }",
                "fact f { nested { %s } }", "fact f { %s\n\titem: x", "fact f { %s %s }")
    for field, context in itertools.product(fields, contexts):
        source = context.replace("%s", field)
        for end in range(len(source) + 1):
            prefix = source[:end]
            assert outcome(prefix) == outcome(PlainSource(prefix))


def test_literal_lists_match_commented_lists_in_every_grammar_position():
    values = ['plain', 'quoted "value"', '\\line\nbreak', 'tab\t', '中文', '\x01', '🙂']
    contexts = ["fact a { items: %s }\nfact after {}", "fact a { items: [%s, fallback] }",
                "module %s", "%s", "fact %s {}", "fact a { %s }", "fact a { items: %s",
                "fact a { items: %s\n invalid }", 'fact a { items: %s }\n"unterminated']
    for left, right in itertools.product(values, repeat=2):
        strings = ",\n".join(json.dumps(value, ensure_ascii=False) for value in (left, right))
        plain = "[\n" + strings + "\n]"
        commented = "[# ignored\n" + strings + "\n]"
        for context in contexts:
            assert outcome(context % plain) == outcome(context % commented)


def test_json_specific_escapes_keep_dsl_interpretation_and_locations():
    source = r'fact fictional { items: ["\u0041", "\r", "\f", "\b", "\/", "\q"] }'
    doc = parse_text(source + '\nfact after {}')
    assert doc.declarations[0].fields["items"] == ["u0041", "r", "f", "b", "/", "q"]
    assert doc.declarations[1].line == 2


def test_line_numbers_with_a_string_subclass_that_counts_the_whole_buffer():
    class WholeBuffer(str):
        def count(self, sub, *bounds):
            return super().count(sub)

    text = 'fact first { items: ["a\nb"] }\nfact second {}'
    assert parse_text(WholeBuffer(text)).declarations[1].line == 3


def test_parse_text_preserves_string_subclass_character_comparisons():
    class Character(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            if str.__eq__(self, "f") and other == "[":
                raise ValueError("unexpected comparison on declaration keyword")
            return str.__eq__(self, other)

    class Source(str):
        def __getitem__(self, key):
            value = super().__getitem__(key)
            return Character(value) if isinstance(key, int) else value

    source = Source('fact example { items: ["one"] }')
    assert parse_text(source).declarations[0].fields == {"items": ["one"]}


def test_workspace_load_matches_portable_walk_with_nested_and_repeated_roots(tmp_path, monkeypatch):
    import os
    from memdsl import model

    nested = tmp_path / "folder.mem"
    nested.mkdir()
    for parent, name in ((nested, "b.mem"), (tmp_path, "z.mem"), (nested, "a.mem")):
        (parent / name).write_text(f'fact {name[0]} {{ labels: ["one", "two"] }}')
    roots = [str(tmp_path), str(nested)]
    native = model.Workspace.load(roots)
    monkeypatch.setattr(model, "source_directories", lambda root, **kwargs: os.walk(root))
    portable = model.Workspace.load(roots)
    assert native.files == portable.files
    assert native.documents == portable.documents
    assert [item.name for item in native.declarations] == ["z", "a", "b", "a", "b"]
