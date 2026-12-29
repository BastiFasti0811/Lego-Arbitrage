# Verkaufsweg: kein automatisches Posten

> **Stand 22.12.2026:** Kleinanzeigen stellt ein Mensch ein, siehe [Entscheidung 2026-12-22](#entscheidung-2026-12-22-kein-bot-für-kleinanzeigen). Der Nachtrag vom 26.10.2026 (Browser-Agent) ist überholt. Für eBay gilt der Nachtrag vom 02.11.2026.

Das System stellt nie selbst Anzeigen ein, ändert und löscht keine. Es erzeugt Texte und Preisvorschläge; der Mensch führt aus und pflegt Status und Anzeigen-URL zurück. Damit ist die in [STATUS.md §7](../archive/STATUS-2026-08-16.md) (archiviert) offene Verkaufsweg-Entscheidung getroffen: manuell mit maximaler Vorarbeit.

Gründe: Kleinanzeigen hat keine offizielle API — Automatisierung wäre Browser-Automation gegen die ToS mit Konto-Risiko. Die eBay-Sell-API lohnt den OAuth- und Pflegeaufwand bei privatem Volumen nicht. Und ohne Posting-Automatik entfallen gespeicherte Verkaufs-Credentials komplett (die bisherigen Klartext-Felder in `app_settings` werden entfernt). Folge: Tages-Check und Telegram erinnern, statt zu handeln. (Entschieden 2026-08-29, Nutzervorgabe.)

## Nachtrag 2026-10-26: Kleinanzeigen per Browser (überholt am 22.12.2026)

> **Überholt.** Ersetzt durch die Entscheidung vom 22.12.2026 am Ende dieser Datei. Der Text bleibt als Historie stehen; Service, Befehle und Skill gibt es nicht mehr.

Sebastian hat am 25.10.2026 entschieden, dass Agenten Kleinanzeigen-Inserate „im besten Fall“ selbst einstellen. Für Kleinanzeigen ist der erste Satz oben damit aufgehoben; für eBay gilt er weiter. Das AGB- und Konto-Risiko ist bekannt, Sebastian trägt es. Darum ist der Ablauf auf „fällt möglichst wenig auf“ gebaut:

- **Nur Sebastians echte, eingeloggte Chrome-Sitzung auf victus.** Keine Zugangsdaten in Code, Tickets oder Notizen, kein Login-Skript. Zeigt Kleinanzeigen eine Login-Seite oder ein CAPTCHA, bricht der Agent ab und meldet es.
- **Menschliches Tempo:** höchstens 3 neue Inserate pro Berliner Kalendertag, mindestens 20 Minuten zwischen zwei Inseraten, Pausen zwischen den Formularschritten. Kein Massenbetrieb.
- **Freigabe je Anzeige:** Die ersten 3 Inserate gehen nur nach Sebastians Klick in der App raus. Danach kann er per Einstellung `ka_autopost_without_approval` auf „ohne Freigabe“ schalten; Tageslimit und Abstand bleiben.
- **Löschen nie automatisch.** Es gibt dafür weder Aktion noch Endpunkt noch Befehl.
- **Testlauf:** Formular füllen und bei Kleinanzeigen als Entwurf speichern, nicht veröffentlichen. Braucht keine Freigabe, zählt nicht gegen das Tageslimit. Den Entwurf löscht Sebastian selbst.

Umsetzung: Das Backend hält Auftrag, Freigabe und Leitplanken (`listing_posting_jobs`, `app/services/ka_posting.py`) und erzwingt sie im Code. Den Browser fährt ein Agent über den Skill `kleinanzeigen-einstellen` und die Befehle in `app/tools/ka_posting.py`; er bekommt einen Auftrag nur, wenn Freigabe und Tempo passen. Preis ändern (Preistreppe) und Neu-Einstellen kommen später als eigene Aktionen dazu, mit denselben Grenzen.

## Nachtrag 2026-11-02: eBay per Sell API

Sebastian hat am 25.10.2026 entschieden, eBay über die API anzubinden, „alles wie es am einfachsten ist“. Für eBay ist der erste Satz oben damit ebenfalls aufgehoben; der zweite Absatz („lohnt den OAuth-Aufwand nicht“) gilt nicht mehr. Kleinanzeigen regelt die Entscheidung vom 22.12.2026.

- **Weg:** offizielle Sell API (Inventory, Account, Fulfillment, Media), OAuth Authorization-Code-Flow für Sebastians privates eBay-Konto. Kein Browser, kein Scraping.
- **Zugangsdaten:** Client-ID, Client-Secret und Refresh-Token stehen nur in der Server-`.env` (`backend/.env`, 0600). Nicht in `app_settings`, nicht im Repo, nicht in Tickets oder Notizen. Den Refresh-Token schreibt `python -m app.tools.ebay_setup exchange` direkt in die Datei, ohne ihn anzuzeigen.
- **Einstellen nur auf Klick:** „Auf eBay einstellen“ im Entwurf oder `ebay_setup publish <id>`. Es gibt keinen Zeitplan, der Inserate anlegt. Das Tempo-Limit von Kleinanzeigen braucht es hier nicht, weil die API kein Konto-Risiko durch Automation trägt.
- **Beenden ja, Löschen nein:** „Beenden“ zieht das Angebot zurück (`withdrawOffer`), das Listing bleibt als Historie. Ein eBay-Konto oder Inventar-Artikel wird nicht gelöscht.
- **Rückweg automatisch:** Der Verkaufsabgleich liest Bestellungen (nur lesend) und markiert Verkauftes im Inventar. Kleinanzeigen-Anzeigen desselben Postens werden gemeldet, nicht gelöscht.
- **Reihenfolge:** erst Sandbox, Produktion erst nach Sebastians Consent mit dem echten Konto.
- **Weiter verboten:** Kaufen und Bieten. Die Anbindung hat dafür weder Scope noch Aufruf.

Umsetzung: `app/services/ebay_api.py` (Client), `app/services/ebay_listing.py` (Ablauf, Abgleich), `app/tasks/ebay_sync.py`, `app/tools/ebay_setup.py`; Einrichtung in `docs/ebay.md`.

## Entscheidung 2026-12-22: kein Bot für Kleinanzeigen

Sebastian hat am 22.12.2026 entschieden: Die App bereitet nur vor, veröffentlichen tut ein Mensch. Das ersetzt den Nachtrag vom 26.10.2026. Grund ist das dort beschriebene Risiko: Browser-Automation verstößt gegen die AGB und kann das Konto kosten.

- **Übergabepaket je Entwurf:** Titel (höchstens 65 Zeichen), Text, Preis mit VB/Festpreis, Kategorie-Hinweis, Zustand, Fotos als ZIP und der Direktlink „Anzeige aufgeben“. Fehlt etwas, nennt das Paket die Lücke.
- **Aufgabe „Anzeige einstellen“** im Inventar-Kopf, abgeleitet aus den offenen Kleinanzeigen-Entwürfen. Sebastian trägt danach die Anzeigen-URL ein, damit ist sie erledigt.
- **Kein Code bedient eine Kleinanzeigen-Seite:** kein Browser, kein Formular, kein Login. Die Deal-Suche liest weiter öffentliche Suchergebnisse per HTTP.
- **Verkauf auf eBay:** Offene Kleinanzeigen-Anzeigen bleiben eine Checkliste zum Löschen von Hand.

Umsetzung: `app/services/ka_handover.py`, `app/services/listing_photos.py`, `app/api/routes/ka_handover.py`. Entfernt: Service, Routen und CLI des Einstell-Agenten, die Einstellung `ka_autopost_without_approval`, der Skill `kleinanzeigen-einstellen` und `playwright`. Die Tabelle `listing_posting_jobs` wurde erst stillgelegt und eine Auslieferung später gelöscht (expand/contract, [deploy.md](../deploy.md#deploy)).

## Nachtrag 2026-12-26: Preise auf eBay automatisch senken

Der Delta-Prompt vom 22.12.2026 (#48) sieht eine Preisautomatik vor. Bisher brauchte jeder Schreibzugriff auf eBay eine Bestätigung je Aktion; für Preissenkungen kann ein Schalter sie ersetzen.

- **Ab Werk aus:** Einstellung `auto_pricing`. Sie wirkt erst, wenn Sebastian 20 Senkungsvorschläge einzeln übernommen hat.
- **Nur Preissenkungen nach Regel** (21 Tage, 5 %, einmal pro Woche, nie unter der Kosten-Untergrenze) und nur bei Angeboten, die über die Sell API laufen. Einstellen und Beenden brauchen weiter die Bestätigung je Aktion.
- **`EBAY_DRY_RUN` geht vor:** Im Testmodus bleibt es beim Vorschlag, ebenso wenn eBay ablehnt.
- **Klicks gehen vor:** Direkt vor jedem eBay-Aufruf sperrt der Lauf Posten und Listing, lädt sie neu und prüft die Regel noch einmal. Passt der Vorschlag nicht mehr, entfällt die Senkung.
- **Kleinanzeigen bleibt Handarbeit.**

Umsetzung: `app/services/auto_pricing.py`, aufgerufen vom Tages-Check.
