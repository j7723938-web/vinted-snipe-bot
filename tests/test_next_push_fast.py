"""next_push_chunks muss genau das liefern, was der alte (langsame) Regex lieferte."""
import json

from scraper.vinted_client import _NEXT_PUSH_RE, extract_item_details, next_push_chunks


def _old(html: str) -> list[str]:
    out = []
    for m in _NEXT_PUSH_RE.finditer(html):
        try:
            out.append(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def _push(n: int, text: str) -> str:
    return f'<script>self.__next_f.push([{n}, {json.dumps(text)}])</script>'


def test_same_as_regex():
    html = ("<html>" + _push(1, 'a "quoted" \\ back') + _push(2, "ü€ \n zeile")
            + "<script>self.__next_f.push([3])</script>"  # kein Text -> ignoriert
            + '<script>self.__next_f.push([4,"kaputt\\x"])</script>'  # ungültig -> ignoriert
            + _push(5, "x" * 200_000) + "</html>")
    assert next_push_chunks(html) == _old(html)
    assert len(next_push_chunks(html)) == 3


def test_item_details_still_parsed():
    payload = json.dumps({"plugins": [{"name": "description", "data": {"description": "Tolle Jacke"}}]}, separators=(",", ":"))
    html = _push(1, payload[:20]) + _push(1, payload[20:])
    assert extract_item_details(html)["description"] == "Tolle Jacke"
