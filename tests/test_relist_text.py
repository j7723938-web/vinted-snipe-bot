"""Relist: Beschreibung muss anders sein (sonst "doppeltes Angebot"), Fakten müssen bleiben."""
import asyncio

from scraper import relist_text as rt

LEVIS = ("Levi’s 501 Straight Leg in W32 L32.\nSehr guter Zustand, keine Flecken, keine Löcher.\n"
         "Bundweite 41 cm, Länge 106 cm.\nVersand mit DHL, bei Fragen gerne schreiben.\n#levis #501 #vintage")


def test_rearrange_keeps_all_facts_and_differs():
    best = min((rt.rearrange(LEVIS, seed) for seed in range(12)), key=lambda c: rt.similarity(LEVIS, c))
    assert rt.facts_kept(LEVIS, best, "Levi’s")
    assert "#levis" in best
    assert rt.similarity(LEVIS, best) < 0.9
    assert best != LEVIS


def test_facts_check_rejects_changed_numbers_or_lost_hashtags():
    assert not rt.facts_kept(LEVIS, LEVIS.replace("41 cm", "42 cm"))
    assert not rt.facts_kept(LEVIS, LEVIS.replace("#vintage", ""))
    assert not rt.facts_kept("Nike Hoodie", "Hoodie in grau", "Nike")


class FakeAI:
    enabled = True

    def __init__(self, answers):
        self.answers = list(answers)

    async def generate_text(self, prompt, **kw):
        return self.answers.pop(0) if self.answers else None


def test_ai_rewrite_used_when_facts_kept():
    good = ("Straight-Leg-Jeans von Levi’s, Modell 501, Größe W32 L32. Gut erhalten - ohne Flecken und ohne Löcher. "
            "Maße: Bund 41 cm, Länge 106 cm. Verschickt wird per DHL, schreib mir bei Fragen.\n#levis #501 #vintage")
    text, how = asyncio.run(rt.fresh_description(LEVIS, title="Levi's 501", brand="Levi’s", ai=FakeAI([good])))
    assert how == "ki" and text == good


def test_ai_rewrite_with_invented_numbers_falls_back():
    bad = "Levi’s 501 W32 L34, Bundweite 40 cm, Länge 106 cm. Top Zustand. Versand DHL. #levis #501 #vintage"
    text, how = asyncio.run(rt.fresh_description(LEVIS, brand="Levi’s", ai=FakeAI([bad, bad])))
    assert how == "umgestellt" and rt.facts_kept(LEVIS, text, "Levi’s")


def test_no_ai_still_changes_text():
    text, how = asyncio.run(rt.fresh_description(LEVIS, brand="Levi’s", ai=None))
    assert how == "umgestellt" and text != LEVIS


def test_numbers_from_title_are_allowed():
    assert rt.facts_kept("Jeans W32 L32", "Levi's 501 Jeans W32 L32", title="Levi's 501")
    assert not rt.facts_kept("Jeans W32 L32", "Jeans W32 L34", title="Levi's 501")


def test_rearrange_keeps_detail_block_together():
    text = "Schöne Jeans.\n\n📏 Details:\n- Fit: Straight\n- Farbe: Blau\n\nVersand in 24-48h.\n\n#y2k #vintage"
    for seed in range(5):
        out = rt.rearrange(text, seed)
        block = out[out.index("Details") if "Details" in out else out.index("Infos"):]
        assert "Fit: Straight" in block.split("\n\n")[0] and out.rstrip().endswith("#vintage")


def test_title_changes_minimally_and_keeps_facts():
    for title, brand in [("Levi's 501 Jeans W32 L32", "Levi's"), ("Nike Hoodie Größe M", "Nike"),
                         ("Carhartt Jacke - schwarz", "Carhartt"), ("Stone Island Pullover", "Stone Island"),
                         ("Adidas Shirt", "Adidas")]:
        new = rt.fresh_title(title, brand)
        assert new != title, title
        assert sorted(rt._numbers(new)) == sorted(rt._numbers(title))
        assert brand.lower() in new.lower()
        assert rt.similarity(title, new) > 0.7          # nur minimal anders
        assert rt.fresh_title(title, brand) == new      # gleiche Vorschau wie beim Hochladen


def test_title_single_word_stays():
    assert rt.fresh_title("Nike", "Nike") == "Nike"
