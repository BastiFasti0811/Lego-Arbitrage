"""Verkaufsmodus privat/gewerblich (#51): Umschalten aendert Gebuehren und Texte."""

import time
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app.ai import AIProviderError, ListingText
from app.ai.claude_provider import _listing_system
from app.api.routes.ka_handover import get_handover
from app.api.routes.listings import ListingPrepareRequest, due_adjustments, prepare_listing
from app.api.routes.settings import SettingUpdate, sales_modes, update_settings
from app.config import settings
from app.models.inventory import InventoryPhoto
from app.models.settings import AppSetting
from app.services import ebay_listing, listing_prepare
from app.services.ebay_api import EbayClient, EbayError, EbayInputError
from app.services.ka_handover import build_handover, missing_parts
from app.services.listing_rules import KA_BODY_MAX, cost_floor
from app.services.official_image import split_image_note, with_image_note
from app.services.pricing_rules import PricingRules, load_rules
from app.services.sales_cockpit import load_cockpit
from app.services.sales_mode import (
    COMMERCIAL_NOTE,
    FEES,
    PRIVATE_NOTE,
    SalesMode,
    text_problem,
    with_sales_note,
)
from app.tools.ebay_setup import ensure_setup
from tests.test_ebay_listing import CONFIG, FakeEbay, _draft, _fresh_token_cache, _published, client, db, photo_root

__all__ = ["_fresh_token_cache", "client", "db", "photo_root"]  # Fixtures

PRIVATE, COMMERCIAL = SalesMode.PRIVATE, SalesMode.COMMERCIAL
VETTED = "Gewerblicher Anbieter\nWIDERRUF-GEPRUEFT\nIMPRESSUM-GEPRUEFT"


@pytest.fixture
def fake():
    return FakeEbay()


async def _switch(db, mode):
    await update_settings([SettingUpdate(key="sales_mode", value=mode)], session=db)


# ── Gebuehren ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("mode", "platform", "expected"),
    [
        (PRIVATE, "EBAY", 116.0),  # 100 € + 10 % + 6 € Versand
        (PRIVATE, "KLEINANZEIGEN", 116.0),
        (COMMERCIAL, "EBAY", 132.33),  # (116 + 0,45) / 0,88
        (COMMERCIAL, "KLEINANZEIGEN", 120.49),  # 116 + 4,49
    ],
)
def test_fees_of_the_mode_reach_the_cost_floor(mode, platform, expected):
    item = SimpleNamespace(buy_price=100.0, buy_shipping=0.0)
    assert cost_floor(item, platform, 6.0, PricingRules(sales_mode=mode)) == expected


@pytest.mark.parametrize("costs", [5.0, 116.0, 870.0, 871.0, 2000.0])
def test_ebay_business_fee_leaves_exactly_the_costs_on_both_tiers(costs):
    price = FEES[COMMERCIAL, "EBAY"].price_covering(costs)
    fee = 0.12 * min(price, 990) + 0.03 * max(0, price - 990) + 0.45
    assert price - fee == pytest.approx(costs)


def test_every_fee_names_source_and_date():
    assert set(FEES) == {(mode, platform) for mode in SalesMode for platform in ("EBAY", "KLEINANZEIGEN")}
    for fee in FEES.values():
        assert fee.source.startswith("https://") and fee.read_on >= date(2026, 12, 26)


def test_unknown_platform_does_not_crash():
    assert cost_floor(SimpleNamespace(buy_price=10.0, buy_shipping=0), "HOOD", 1.0) == 12.0


# ── Textbaustein ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("sentence", "rest"),
    [  # Wortlaut der Entwuerfe auf Prod, 26.12.2026
        ("Privatverkauf, keine Garantie/Rücknahme.", ""),
        ("Privatverkauf, keine Garantie und keine Rücknahme.", " Nur Abholung."),
        ("Privatverkauf, daher keine Garantie und keine Rücknahme.", " Abholung oder versicherter Versand möglich."),
        ("Keine Rücknahme, da Privatverkauf.", ""),
    ],
)
def test_existing_private_sentences_stay_private_and_leave_for_commercial(sentence, rest):
    body = f"LEGO 75192, vollständig.\n\n{sentence}{rest}"
    assert with_sales_note(body, PRIVATE) == body
    commercial = with_sales_note(body, COMMERCIAL)
    assert "Privatverkauf" not in commercial and "Garantie" not in commercial
    assert commercial.startswith("LEGO 75192, vollständig.") and rest.strip() in commercial
    assert commercial.endswith(COMMERCIAL_NOTE)
    assert "\n " not in commercial and "\n\n\n" not in commercial


@pytest.mark.parametrize("mode", SalesMode)
def test_note_is_added_once_and_the_round_trip_is_stable(mode):
    once = with_sales_note("Text.", mode)
    assert with_sales_note(once, mode) == once
    other = PRIVATE if mode is COMMERCIAL else COMMERCIAL
    assert with_sales_note(with_sales_note(once, other), mode) == once
    assert with_sales_note(None, mode) is None and with_sales_note(" ", mode) == " "


def test_commercial_note_contains_no_legal_text_only_label_and_placeholders():
    label, *rest = COMMERCIAL_NOTE.split("\n")
    assert label == "Gewerblicher Anbieter"
    assert len(rest) == 2 and all(line.startswith("[PLATZHALTER ") and line.endswith("]") for line in rest)
    assert PRIVATE_NOTE == "Privatverkauf, keine Garantie/Rücknahme."


def test_a_hint_inside_another_sentence_is_not_cut_out_but_blocked():
    body = "LEGO 75192 neu im Privatverkauf ohne Garantie"
    commercial = with_sales_note(body, COMMERCIAL)
    assert commercial.startswith(body)
    assert "Privatverkauf" in text_problem(commercial.replace(COMMERCIAL_NOTE, VETTED), COMMERCIAL)


@pytest.mark.parametrize(
    "body",
    [
        "Privatverkauf, keine Rücknahme, Abholung z.B. in Köln möglich.",
        "Privatverkauf, keine Garantie, Versand 6.19 € möglich.",
        "Privatverkauf, keine Garantie, Preis inkl. Versand.",
        "Privatverkauf, keine Rücknahme, Gewicht ca. 2 kg.",
        "Keine Raucherwohnung, Privatverkauf ohne Rücknahme.",
        "Privatverkauf, keine Garantie/Rücknahme/Gewährleistung.",  # der Baustein nennt sie nicht
        "Privatverkauf, keine Garantie/Rücknahme\nund kein Umtausch.",  # Satz geht weiter
        "Abholung bzw. Privatverkauf, keine Garantie.",
        "Dies ist ein\nPrivatverkauf, keine Garantie.",
        "Privatverkauf, keine Garantie, Abholung z.B. Köln.\n\nPrivatverkauf, keine Garantie/Rücknahme.",
    ],
)
@pytest.mark.parametrize("frame", ["{}", "LEGO 75192, ca. 7.500 Teile.\n\n\n  - inkl. OVP\n\n{}\n\nGruß"])
def test_a_sentence_that_cannot_be_replaced_safely_stays_and_is_blocked(frame, body):
    body = frame.format(body)
    commercial = with_sales_note(body, COMMERCIAL)
    assert commercial == f"{body}\n\n{COMMERCIAL_NOTE}"
    assert with_sales_note(commercial, COMMERCIAL) == commercial
    assert "Privatverkauf" in text_problem(commercial.replace(COMMERCIAL_NOTE, VETTED), COMMERCIAL)
    assert with_sales_note(commercial, PRIVATE) == body


@pytest.mark.parametrize(
    "sentence", [PRIVATE_NOTE, "Keine Rücknahme, da Privatverkauf.", "Privatverkauf ohne Garantie"]
)
def test_round_trip_keeps_everything_around_a_replaced_sentence(sentence):
    text = "Maße z.B. 30 cm, inkl. OVP, ca. 2 kg, Versand 6.19 €.\n\n\n  - Keine Raucherwohnung."
    commercial = with_sales_note(f"{text}\n\n{sentence}\n\nAbholung z.B. in Köln.", COMMERCIAL)
    assert commercial == f"{text}\n\nAbholung z.B. in Köln.\n\n{COMMERCIAL_NOTE}"
    assert with_sales_note(commercial, PRIVATE) == f"{text}\n\nAbholung z.B. in Köln.\n\n{PRIVATE_NOTE}"


@pytest.mark.parametrize(
    "phrase",
    [
        # Aufzaehlung aus dem Review zu PR #78
        "Verkauf unter Ausschluss jeglicher Gewährleistung.",
        "Ausschluss jeglicher Gewährleistung",
        "Die Gewährleistung ist ausgeschlossen.",
        "Gewährleistung ist ausgeschlossen",
        "Keine gesetzliche Gewährleistung.",
        "Garantie und Rücknahme sind ausgeschlossen.",
        "Rücknahme ausgeschlossen.",
        "Keinerlei Garantie und Rücknahme.",
        "Privater Verkauf.",
        "Verkauf von privat.",
        "Keine Garantie.",
        "Keine Garantie oder Rücknahme.",
        # naheliegende Varianten
        "VERKAUF UNTER AUSSCHLUß DER GEWAEHRLEISTUNG",
        "Gewährleistungsausschluss",
        "Ausgeschlossen sind Garantie und Rücknahme.",
        "Ich schließe jegliche Gewährleistung aus.",
        "Die Gewährleistung schließe ich hiermit aus.",
        "Die Gewährleistung, auch die gesetzliche, ist ausgeschlossen.",
        "Rücknahme nicht möglich.",
        "Keine Haftung, Garantie oder Rücknahme.",
        "Weder Garantie noch Umtausch.",
        "Ohne jede Sachmängelhaftung.",
        "Verkauf erfolgt von privat.",
        "Von privat an privat.",
        "Privatperson",
        # grossgeschriebenes Wort dazwischen (#91)
        "Keine Gesetzliche Gewährleistung.",
        "KEINE Gesetzliche Gewährleistung",
        "KEINE GESETZLICHE GEWÄHRLEISTUNG",
        "Keine Gesetzliche oder Freiwillige Garantie.",
        "Ohne Jede Weitere Garantie.",
        "KEINE HAFTUNG ODER GARANTIE",
        # Zeilenumbruch im Satz
        "Die Gewährleistung\nist ausgeschlossen.",
        "Die Gewährleistung\r\nist ausgeschlossen.",
        "- Die Gewährleistung\n  ist ausgeschlossen.",
        "die gewährleistung\nist ausgeschlossen",
        "Verkauf unter Ausschluss\nder Gewährleistung.",
        "Verkauf unter Ausschluss jeglicher\nGewährleistung.",
        "Garantie und\nRücknahme sind\nausgeschlossen.",
        "Ausgeschlossen sind\nGarantie und Rücknahme.",
        "DIE GEWÄHRLEISTUNG\nIST AUSGESCHLOSSEN",
        "GARANTIE UND RÜCKNAHME\nSIND AUSGESCHLOSSEN",
        # Abkuerzung im Satz
        "Ausschluss jegl. Gewährleistung",
        "Ausschluss jegl.\nGewährleistung",
        "Keine gesetzl. Gewährleistung.",
        "Die Gewährleistung gem. § 437 Nr. 1 BGB ist ausgeschlossen.",
        "Rücknahme z. B. bei Nichtgefallen ausgeschlossen.",
        "Garantie, Rücknahme usw. ausgeschlossen.",
        "Keine Gewährl.",
        # "inkl." gehoert zum Ausschluss (#93)
        "Gewährleistung inkl. gesetzlicher Ansprüche ausgeschlossen.",
        "Gewährleistung inkl.\nAnsprüche aus Mängeln ausgeschlossen",
        "Rücknahme inkl. Versandkosten ausgeschlossen.",
        "Garantie inkl. Versand ins Ausland ist ausgeschlossen.",
        "Garantie ausgeschlossen inkl. Versand ins Ausland",
        "Garantie inkl. Versand ins Ausland und Rücknahme ausgeschlossen",
        # Verb vor "inkl." (#97)
        "Die Gewährleistung ist inkl. Selbstabholung ausgeschlossen",
        "Garantie wird inkl. Versand ins Ausland ausgeschlossen",
        "Gewährleistung inkl. Selbstabholung bleibt ausgeschlossen",
        "Gewährleistung inkl. Versand nach Zahlungseingang ausgeschlossen",
        "Hiermit wird die Gewährleistung inkl. Selbstabholung ausgeschlossen",
        "Die Gewährleistung ist inkl.\nSelbstabholung ausgeschlossen",
        "Rücknahme wird inkl. Versand ins Ausland nicht angeboten",
        "Garantie inkl. Selbstabholung ausgeschlossen ist hier üblich",
        # weitere Verben und "entfällt" (#100)
        "Gewährleistung wurde inkl. Selbstabholung ausgeschlossen",
        "Gewährleistung gilt inkl. Selbstabholung als ausgeschlossen",
        "Gewährleistung haben wir inkl. Selbstabholung ausgeschlossen",
        "Rücknahme inkl. Selbstabholung entfällt",
        "Gewährleistung sei inkl. Selbstabholung ausgeschlossen",
        "Wurde die Gewährleistung inkl. Selbstabholung ausgeschlossen",
        "DIE GEWÄHRLEISTUNG INKL. SELBSTABHOLUNG\nBLEIBT AUSGESCHLOSSEN",
        "die gewährleistung inkl. selbstabholung\nwurde ausgeschlossen",
        # Verbzeile nach kleingeschriebenem Anfang: die naechste Zeile gehoert noch dazu (#100)
        "neu und ungeöffnet\nHabe die Gewährleistung\nhiermit ausgeschlossen",
        "inkl. OVP und Anleitung\nHaben Gewährleistung und Rücknahme\nausgeschlossen",
        "lego 75192 neu\nWar nie aufgebaut, Rücknahme\nausgeschlossen",
        "lego 75192 neu\nGilt als Neuware, Gewährleistung\nausgeschlossen",
    ],
)
def test_commercial_text_with_an_exclusion_is_blocked(phrase):
    problem = text_problem(f"LEGO 75192.\n\n{phrase}\n\n{VETTED}", COMMERCIAL)
    assert problem is not None and "schließt Garantie/Rücknahme aus" in problem
    assert text_problem(f"LEGO 75192.\n\n{phrase}", PRIVATE) is None


@pytest.mark.parametrize(
    "phrase",
    [
        "Keine Raucherwohnung.",
        "Keine Raucherwohnung, Rücknahme möglich.",
        "Keine Kratzer. Garantie 12 Monate.",
        "Ohne Garantiekarte.",
        "Aus privater Sammlung, von privat gekauft.",
        "Raucherfreier Privathaushalt.",
        "Es gilt die gesetzliche Gewährleistung.",
        "Die Gewährleistung ist nicht ausgeschlossen.",
        "Rücknahme ausschließlich innerhalb von 14 Tagen.",
        "Rücknahme 14 Tage, Versand ins Ausland ausgeschlossen.",
        "Rücknahme 14 Tage\nVersand ins Ausland ausgeschlossen",
        "Wir übernehmen keine Haftung für externe Links.",
        # grossgeschriebenes Wort dazwischen (#91)
        "KEINE KRATZER, RÜCKNAHME MÖGLICH",
        "Ohne Versandkosten Rückgabe möglich.",
        "Keine Kosten bei Rückgabe.",
        "Keine Zusätzlichen Kosten, Rückgabe möglich.",
        "KEINE EINSCHRÄNKUNG DER GESETZLICHEN GEWÄHRLEISTUNG",
        # Zeilenumbruch
        "Keine Kratzer\nGarantie 12 Monate",
        "Rücknahme ist möglich\nVersand ins Ausland ausgeschlossen",
        "Rücknahme 14 Tage\n\nversand ins Ausland ausgeschlossen",
        "rücknahme 14 tage\nversand ins ausland ausgeschlossen",
        "- Rücknahme 14 Tage\n- versand ins Ausland ausgeschlossen",
        "Rücknahme 14 Tage.\nversand ins Ausland ausgeschlossen",
        "Die gesetzlichen Gewährleistungsrechte\nbleiben unberührt.",
        # Abkuerzung
        "Garantie ca. 12 Monate. Auslandsversand ausgeschlossen.",
        "Garantie, Rechnung usw. Versand ins Ausland ausgeschlossen.",
        "neu ohne karton inkl. Garantie",
        "Garantie inkl.\nVersand ins Ausland ausgeschlossen",
        "Garantie bis 2028 lt. Rechnung inkl. Selbstabholung ausgeschlossen",
        "GARANTIE INKL.\nVERSAND INS AUSLAND NICHT MÖGLICH",
        # Lieferzusatz mit Zielort (#97)
        "Garantie inkl. Versand nach Österreich ausgeschlossen",
        "Garantie inkl. Versand ins EU-Ausland ausgeschlossen",
        "Die Garantie ist noch gültig. Versand ins Ausland ausgeschlossen",
        "Angaben ohne Gewähr.",
        "Die Gewährleistung wurde inkl. Selbstabholung nicht ausgeschlossen",
    ],
)
def test_harmless_commercial_text_is_not_blocked(phrase):
    assert text_problem(f"LEGO 75192.\n\n{phrase}\n\n{VETTED}", COMMERCIAL) is None


def test_exclusion_check_stays_fast_on_long_texts():
    text = "Keine Garantie" + "karte, keine Rücknahm, Gewährleistung, ausschluss " * 80
    started = time.perf_counter()
    text_problem(f"{VETTED}\n{text}", COMMERCIAL)
    assert time.perf_counter() - started < 1


@pytest.mark.parametrize("body", ["x" + " " * 24_000 + "x", "x" * 24_000, "privatverkauf " * 1_700])
def test_notes_are_found_fast_in_long_texts(body):
    started = time.perf_counter()
    with_sales_note(body, PRIVATE)
    split_image_note(body)
    assert time.perf_counter() - started < 0.05


@pytest.mark.parametrize(
    "body",
    [
        "Falke. Dies ist ein Privatverkauf ohne Garantie",
        "Falke.\nKeine Rücknahme, da Privatverkauf.",
        "Privatverkauf: keine Gewährleistung",
    ],
)
def test_private_note_is_found_anywhere_in_the_text(body):
    assert with_sales_note(body, PRIVATE) == body


def test_private_note_needs_both_words_in_one_sentence():
    assert with_sales_note("Privatverkauf. Keine Garantie", PRIVATE).endswith(PRIVATE_NOTE)


def test_vetted_legal_text_is_never_deleted():
    body = f"LEGO 75192.\n\n{VETTED}"
    assert text_problem(body, COMMERCIAL) is None
    assert with_sales_note(body, COMMERCIAL) == body
    assert with_sales_note(body, PRIVATE) == body  # bleibt stehen …
    assert "gewerblich gekennzeichnet" in text_problem(body, PRIVATE)  # … geht privat aber nicht online


# ── Umschalten ───────────────────────────────────────────────────────


async def test_switching_changes_draft_text_and_floor_and_back(db, photo_root):
    draft, item = _draft(db, photo_root)
    before = draft.body
    assert (await load_rules(db)).sales_mode is PRIVATE

    await _switch(db, "commercial")
    assert draft.body == f"{before}\n\n{COMMERCIAL_NOTE}"
    rules = await load_rules(db)
    assert cost_floor(item, "EBAY", 6.99, rules) == 633.46  # (550 + 6,99 + 0,45) / 0,88

    await _switch(db, "private")
    assert draft.body == f"{before}\n\n{PRIVATE_NOTE}"
    assert cost_floor(item, "EBAY", 6.99, await load_rules(db)) == 556.99


async def test_switching_never_shortens_a_long_draft_with_image_note(db, photo_root):
    draft, item = _draft(db, photo_root, platform="KLEINANZEIGEN")
    item.photos.append(InventoryPhoto(kind="official", source="Rebrickable", sort_order=9, filename="b.jpg"))
    text = ("Wort " * 1000)[: KA_BODY_MAX - 180].rstrip()
    before = draft.body = with_image_note(with_sales_note(text, PRIVATE), item, "KLEINANZEIGEN")
    await db.commit()
    assert before.startswith(f"{text}\n\n{PRIVATE_NOTE}\n\nHinweis: ")
    await _switch(db, "commercial")
    assert draft.body.startswith(f"{text}\n\n{COMMERCIAL_NOTE}\n\nHinweis: ") and len(draft.body) > KA_BODY_MAX
    await _switch(db, "private")
    assert draft.body == before


@pytest.mark.parametrize("own_legal_text", [False, True])
async def test_prepare_never_shortens_a_long_draft_after_the_switch(db, photo_root, own_legal_text):
    draft, item = _draft(db, photo_root, platform="KLEINANZEIGEN")
    item.photos.append(InventoryPhoto(kind="official", source="Rebrickable", sort_order=9, filename="b.jpg"))
    text = ("Wort " * 1000)[: KA_BODY_MAX - 172] + " SCHLUSSWORT"
    before = draft.body = with_image_note(with_sales_note(text, PRIVATE), item, "KLEINANZEIGEN")
    await db.commit()
    assert len(before) <= KA_BODY_MAX
    assert missing_parts(draft, item, PRIVATE) == []

    await _switch(db, "commercial")
    if own_legal_text:
        draft.body = draft.body.replace(COMMERCIAL_NOTE, VETTED)
    note = VETTED if own_legal_text else COMMERCIAL_NOTE
    prepared = await prepare_listing(item.id, ListingPrepareRequest(platform="KLEINANZEIGEN"), session=db)
    assert prepared.listing.body.startswith(f"{text}\n\n{note}\n\nHinweis: ")
    assert "zu lang" in prepared.warning and ("Platzhalter" in prepared.warning) is not own_legal_text
    handover = build_handover(draft, item, COMMERCIAL)
    assert "zu lang" in handover.missing[-1] and handover.body == draft.body

    await _switch(db, "private")
    await prepare_listing(item.id, ListingPrepareRequest(platform="KLEINANZEIGEN"), session=db)
    assert draft.body == (before if not own_legal_text else before.replace(PRIVATE_NOTE, VETTED))


async def test_running_ads_keep_their_text_and_are_counted(db, photo_root, fake):
    listing, _item = await _published(db, fake, photo_root)
    text = listing.body
    assert (await sales_modes(session=db)).running_mismatches == 0
    await _switch(db, "commercial")
    overview = await sales_modes(session=db)
    assert listing.body == text
    assert (overview.current, overview.running_mismatches) == (COMMERCIAL, 1)
    assert {(m.mode, len(m.fees)) for m in overview.modes} == {(PRIVATE, 2), (COMMERCIAL, 2)}


async def test_switching_moves_the_floor_in_the_due_overview(db, photo_root, fake):
    listing, item = await _published(db, fake, photo_root)
    listing.min_price = None
    listing.suggested_price, listing.suggestion_at = 640.0, datetime.now(UTC)
    listing.listed_at = date.today() - timedelta(days=30)
    db._session.commit()
    assert (await due_adjustments(session=db)).suggestions[0].floor == 560.99  # 75192: Paketmasse bekannt, 10,99 €
    await _switch(db, "commercial")
    assert (await due_adjustments(session=db)).suggestions[0].floor == 638.0


async def test_saving_other_settings_leaves_drafts_alone(db, photo_root):
    draft, _item = _draft(db, photo_root)
    before = draft.body
    await update_settings([SettingUpdate(key="pricing_max_drops", value="4")], session=db)
    await _switch(db, "private")  # galt schon
    assert draft.body == before


@pytest.mark.parametrize("value", ["", None, "gewerblich", "PRIVATE"])
async def test_invalid_mode_is_rejected(db, value):
    with pytest.raises(HTTPException) as error:
        await _switch(db, value)
    assert error.value.status_code == 400


async def test_broken_value_in_the_database_means_private(db):
    db.add(AppSetting(key="sales_mode", value="kaputt", category="sales"))
    await db.flush()
    assert (await load_rules(db)).sales_mode is PRIVATE


# ── Neue Texte ───────────────────────────────────────────────────────


@pytest.mark.parametrize("ai_works", [True, False])
@pytest.mark.parametrize(("mode", "note"), [("private", PRIVATE_NOTE), ("commercial", COMMERCIAL_NOTE)])
async def test_new_drafts_carry_the_note_of_the_mode(db, photo_root, monkeypatch, ai_works, mode, note):
    seen = []

    class _Provider:
        async def write_listing(self, **kwargs):
            seen.append(kwargs["sales_mode"])
            if not ai_works:
                raise AIProviderError("aus")
            return ListingText(title="Titel", body="Schönes Set.", platform_category="")

    monkeypatch.setattr(listing_prepare, "get_provider", _Provider)
    _listing, item = _draft(db, photo_root)
    await _switch(db, mode)
    prepared = await prepare_listing(item.id, ListingPrepareRequest(platform="KLEINANZEIGEN", price=700), session=db)
    assert prepared.listing.body.endswith(f"\n\n{note}")
    assert seen == [mode]
    assert ("Platzhalter" in (prepared.warning or "")) is (mode == "commercial")


async def test_a_new_text_over_the_limit_comes_with_a_warning(db, photo_root, monkeypatch):
    class _Provider:
        async def write_listing(self, **kwargs):
            return ListingText(title="Titel", body="x" * KA_BODY_MAX, platform_category="")

    monkeypatch.setattr(listing_prepare, "get_provider", _Provider)
    _listing, item = _draft(db, photo_root)
    prepared = await prepare_listing(item.id, ListingPrepareRequest(platform="KLEINANZEIGEN", price=700), session=db)
    assert prepared.listing.body == f"{'x' * KA_BODY_MAX}\n\n{PRIVATE_NOTE}"
    assert "zu lang" in prepared.warning


async def test_prepare_fixes_a_draft_imported_with_the_other_text(db, photo_root):
    await _switch(db, "commercial")
    draft, item = _draft(db, photo_root)
    draft.body = f"LEGO 75192.\n\n{PRIVATE_NOTE}"
    await db.commit()
    prepared = await prepare_listing(item.id, ListingPrepareRequest(platform="EBAY"), session=db)
    assert prepared.text_source == "ENTWURF"
    assert prepared.listing.body == f"LEGO 75192.\n\n{COMMERCIAL_NOTE}"


@pytest.mark.parametrize(("mode", "seller"), [(PRIVATE, "Privatverkaeufe"), (COMMERCIAL, "gewerblichen Anbieter")])
def test_ai_is_told_to_leave_legal_text_to_the_app(mode, seller):
    prompt = _listing_system(mode)
    assert seller in prompt and "Schreibe nichts zu" in prompt and "Widerruf" in prompt


# ── Einstellen ───────────────────────────────────────────────────────


async def test_placeholders_never_go_online(db, photo_root, fake, client):
    ebay, item = _draft(db, photo_root)
    ka, ka_item = _draft(db, photo_root, platform="KLEINANZEIGEN")
    await _switch(db, "commercial")
    rules = await load_rules(db)
    async with client:
        with pytest.raises(EbayInputError, match="Platzhalter"):
            await ebay_listing.publish_listing(ebay, item, client, photo_root=photo_root, rules=rules)
    # Ueber die Routen: Paket und Cockpit lesen den Modus aus den Einstellungen.
    assert "Platzhalter" in (await get_handover(ka_item.id, ka.id, session=db)).missing[0]
    [task] = (await load_cockpit(db)).posting_tasks
    assert "Platzhalter" in task.missing[0]
    assert fake.calls == []


async def test_commercial_publish_needs_its_own_return_policy(db, photo_root, fake, client, monkeypatch):
    monkeypatch.setattr(settings, "ebay_return_policy_id", "PRIVAT-OHNE-RUECKNAHME")
    listing, item = _draft(db, photo_root)
    listing.body = f"LEGO 75192.\n\n{VETTED}"
    rules = PricingRules(sales_mode=COMMERCIAL)
    async with client:
        with pytest.raises(EbayError, match="Lego-Arbitrage gewerblich"):
            await ebay_listing.publish_listing(listing, item, client, photo_root=photo_root, rules=rules)
        assert fake.offers == {}
        fake.policies["return"].append({"returnPolicyId": "R-GEW", "name": "Lego-Arbitrage gewerblich"})
        await ebay_listing.publish_listing(listing, item, client, photo_root=photo_root, rules=rules)
    offer = next(iter(fake.offers.values()))
    assert offer["listingPolicies"]["returnPolicyId"] == "R-GEW"
    assert "IMPRESSUM-GEPRUEFT" in offer["listingDescription"]
    assert listing.min_price == 633.46


async def test_commercial_setup_creates_no_return_policy(monkeypatch, fake):
    monkeypatch.setattr(settings, "ebay_location_postal_code", "10115")
    monkeypatch.setattr(settings, "ebay_location_city", "Berlin")
    fake.policies = {"fulfillment": [], "payment": [], "return": []}
    lines = []
    async with EbayClient(CONFIG, confirmed=True, transport=httpx.MockTransport(fake.handler)) as client:
        await ensure_setup(client, out=lines.append, sales_mode=COMMERCIAL)
    assert fake.policies["return"] == [] and len(fake.policies["fulfillment"]) == 1
    assert "Lego-Arbitrage gewerblich" in lines[0]

