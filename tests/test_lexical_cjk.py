from memdsl.lexical import query_terms
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.query import build_evidence_pack


def test_chinese_and_mixed_terms():
    assert '咖啡' in query_terms('我喝咖啡不加糖')
    assert 'python' in query_terms('Python项目')
    assert '项目' in query_terms('Python项目')


def test_chinese_index_query_agreement():
    ws = Workspace()
    ws.add_document(parse_text('''module fictional
preference drink {
  claim: "用户喝咖啡拿铁不加糖，使用Python项目。"
  scope: personal
  status: active
  evidence { source: chat quote: "咖啡不加糖" }
}
'''))
    for query in ['咖啡', '拿铁', '不加糖', 'Python项目']:
        pack = build_evidence_pack(ws, query)
        assert not pack.missing, (query, pack.as_dict())
    assert build_evidence_pack(ws, '火星航天').missing
    assert build_evidence_pack(Workspace([]), '咖啡').missing
