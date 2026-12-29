# Lego-Arbitrage — Glossar

Ein System, das Lego-Deals findet und den eigenen Bestand — Lego wie Nicht-Lego — inventarisiert, bewertet und beim Verkauf über Kleinanzeigen und eBay begleitet.

## Language

**Artikel** (`InventoryItem`):
Ein physischer Gegenstand oder Posten gleicher Gegenstände im eigenen Bestand — Lego-Set (`item_type=LEGO`) oder beliebiger anderer Gegenstand (`GENERIC`).
_Avoid_: Item, Produkt, Sache

**Warengruppe** (`product_group`):
Grobe Einteilung des Bestands für Auswertung und Filter (z. B. Lego, Elektronik, Kleidung). Lego-Artikel tragen automatisch „Lego".
_Avoid_: Kategorie (allein), Typ

**Listing**:
Die eigene Anzeige eines Artikels auf genau einer Plattform, mit eigenem Preis, eigener Laufzeit und eigenem Status. Entsteht als Entwurf (DRAFT) mit dem generierten Text und wird beim Einstellen ACTIVE; „nicht eingestellt" heißt: keine Zeile oder nur DRAFT. Beendete Zeilen bleiben als Historie stehen.
_Avoid_: Inserat, Anzeige (im Code), Angebot

**Inserat vorbereiten** (`POST /inventory/{id}/listings/prepare`):
Der einzige Textweg zum Listing: legt den Entwurf mit KI-Text und Preisvorschlag an oder nimmt den vorhandenen. Fällt die KI aus, steht ein Vorlagentext mit Warnung drin. Nach dem Einstellen von Hand genügt die Anzeigen-URL (`…/activate`), dann ist das Listing ACTIVE mit Datum. Als „inseriert" zählt ein Artikel, sobald eines seiner Listings je ein Einstell-Datum hatte.

**SKU** (`inventory_items.sku`):
Interne Nummer `L-0042`, aus der Posten-ID beim Anlegen vergeben, danach unveränderlich und nie neu vergeben. Ein abgeteilter Posten bekommt eine eigene. Die eBay-SKU leitet sich davon ab (`L-0042-P-17`). Etiketten: Inventar → „Etiketten" (Druckliste mit Code 39).

**Lagerort** (`location_box`, `location_slot`):
Kiste (`B03`) und optional Beutel/Fach. Ohne SKU und Kiste kein neues Listing (`check_item_can_be_listed`); laufende Anzeigen bleiben bedienbar. `storage_location` ist der frühere Freitext und nur noch Hinweis, solange die Kiste fehlt.

**Pickzeile** (`pick_requested_at`, `shipped_at`):
„SKU, Set, Kiste/Fach" im Inventar-Kopf, offen vom Verkauf (eBay-Abgleich oder von Hand) bis „Verschickt". Der Versand gibt den Lagerort frei.

**Offizielles Bild** (`inventory_photos.kind = official`):
Das Produktbild des Sets aus dem Katalog (Rebrickable), mit Quelle gespeichert, höchstens eines je Artikel (docs/rebrickable.md). Ein Zusatzbild: Es steht hinter allen eigenen Fotos (`kind = own`), kann nicht Titelbild sein und zählt nirgends als Foto des Artikels. Der Anzeigentext weist darauf hin. Bei gebrauchten Artikeln geht es nicht an eBay.
_Avoid_: Foto (für das offizielle Bild)

**Katalog** (`app.services.catalog`):
Quelle für Set-Stammdaten (Name, Thema, Jahr, Teile, Minifiguren, Bild). Mit `REBRICKABLE_API_KEY` die Rebrickable-API, sonst ein Mock mit drei Sets.

**eBay-Angebot (API)** (`listings.ebay_sku`, `ebay_offer_id`, `ebay_listing_id`):
Ein eBay-Listing, das die App über die Sell API eingestellt hat (Nachtrag ADR 0002 vom 02.11.2026, docs/ebay.md). Entsteht nur auf Klick „Auf eBay einstellen" im Entwurf, als Festpreisangebot. Schreibzugriffe gehen nur mit `EBAY_DRY_RUN=false` und nach Bestätigung raus; im Testmodus (Standard) baut und loggt die App nur die Daten. Übernommene Preisvorschläge gehen sofort an eBay; „Beenden" zieht das Angebot zurück und gleicht seine Bestellungen sofort ab. Der Verkaufsabgleich (alle 30 min) markiert auf eBay Verkauftes im Inventar und meldet offene Anzeigen anderer Kanäle; ist ein Posten anderswo verkauft, meldet er das laufende eBay-Angebot, und Sebastian beendet es. Von Hand eingestellte eBay-Anzeigen haben keine SKU und bleiben außen vor.

**Übergabepaket** (`GET /inventory/{id}/listings/{id}/handover` und `…/handover.zip`):
Alles, was ein Mensch zum Einstellen auf Kleinanzeigen braucht: gekürzter Titel, Text, ganzer Europreis mit VB/Festpreis, Kategorie-Hinweis, Zustand, Direktlink und die aufbereiteten Fotos als ZIP. Fehlt etwas (z. B. Fotos), nennt das Paket die Lücke. Die App ruft Kleinanzeigen dafür nicht auf (ADR 0002).

**Aufgabe „Anzeige einstellen"** (`posting_tasks` in `GET /inventory/cockpit`):
Jeder Kleinanzeigen-Entwurf eines Postens im Bestand ohne laufende Anzeige. Eine Regel für Cockpit und Startseite: Gelistet wird sie nur auf der Startseite als Aufgabe (`tasks`), das Cockpit zeigt die Zahl und verlinkt dorthin. Erledigt, sobald die Anzeigen-URL eingetragen und das Listing ACTIVE ist.

**Montags-Paket** (`app.tasks.listing_pack`):
Montags 08:00 bereitet das System fünf nicht inserierte Lego-Artikel als Kleinanzeigen-Entwurf vor (Fotos zuerst, dann höchster Preisvorschlag) und schickt Fotos, Titel und Text per Telegram. Eingestellt wird weiter von Hand (ADR 0002).

**Geprüfter Deal**:
Was der Zielzähler als Deal zählt (Ziel: 3 pro Woche): ein Offer mit GO oder GO_STAR (die Engine vergibt beides nur bei mindestens zwei Preisquellen) oder ein Auktionslos mit Gebotsfreigabe (`auction_deals`, nie NEEDS_REVIEW, nie allein auf BrickMerge). CHECK-Fälle zählen nicht und werden nur im Wochen-Digest als Zahl genannt.
_Avoid_: Treffer, Alert

**Wochen-Digest** (`app.tasks.goal_digest`):
Montags 07:50, vor dem Montags-Paket: geprüfte Deals der abgeschlossenen Kalenderwoche (Berlin) gegen die Woche davor, dazu Lego-Artikel inseriert/verkauft gegen das Ziel (30 inseriert, 15 verkauft bis 1.12.2026). Dieselben Zahlen zeigt der Inventar-Kopf (`GET /api/goals/progress`); das Laufprotokoll holt sie mit `python -m app.tools.goal_progress`.

**Offer** (`offers`-Tabelle):
Ein fremdes Verkaufsangebot, das die Arbitrage-Pipeline beobachtet. Nie das eigene — das ist ein Listing.
_Avoid_: Listing (für Fremdes), Deal

**Plattform**:
Externer Marktplatz, auf dem ein Listing lebt (Kleinanzeigen, eBay).
_Avoid_: Portal, Kanal

**Plattform-Kategorie**:
Die Einordnung, die eine Plattform beim Einstellen verlangt (z. B. Kleinanzeigen: „Elektronik > Audio & Hifi"). Teil des KI-Entwurfs; keine Auswertungs-Dimension — das ist die Warengruppe.
_Avoid_: Kategorie (allein)

**Anpassungsvorschlag**:
Vom Tages-Check erzeugter Vorschlag, Preis (und auf Wunsch Text) eines laufenden Listings zu ändern. Wird vom Menschen übernommen, verschoben oder verworfen. Automatisch ausgeführt wird er nur auf eBay und nur mit der Preisautomatik.
_Avoid_: Alert, Trigger, Sell-Signal

**Sell-Signal** (`sell_signal_active`):
Bestehender Hinweis am Artikel: „Jetzt lohnt sich das Einstellen" — Marktlage **vor** dem Listing. Abzugrenzen vom Anpassungsvorschlag, der ein **laufendes** Listing betrifft.

**Schmerzgrenze** (`min_price`):
Mindestpreis je Listing. Kein Anpassungsvorschlag unterschreitet ihn. Vorbelegt mit der Kosten-Untergrenze; leer, wenn der Einkaufspreis fehlt oder der Startpreis unter den Kosten liegt.
_Avoid_: Limit, Floor, Mindestgebot

**Kosten-Untergrenze** (`listing_rules.cost_floor`):
Einkauf samt Einkaufsversand + Mindestmarge (10 %) + Versand + Gebühren, je Stück und bei jedem Check frisch gerechnet. Ohne Paketmaße gilt die Versandpauschale 6,99 €. Welche Gebühren zählen, bestimmt der Verkaufsmodus. Es gilt immer die höhere aus Schmerzgrenze und Kosten-Untergrenze. Ohne Einkaufspreis gibt es sie nicht und damit auch keine Senkung.

**Verkaufsmodus** (`app_settings.sales_mode`, docs/verkaufsmodus.md):
`private` (Vorgabe) oder `commercial`. Bestimmt die Gebühren in der Kosten-Untergrenze und den Textbaustein samt Kennzeichnung am Ende jedes Anzeigentexts. Umschalten stellt alle Entwürfe um; laufende Anzeigen bleiben unverändert. Gewerblich stehen Widerrufsbelehrung und Impressum nur als Platzhalter im Text, und solange einer drinsteht, stellt die App nichts ein. Welcher Modus richtig ist, entscheidet Sebastian mit dem Steuerberater.

**Startpreis** (`listing_prepare.start_price`):
Median aus mindestens 5 eBay-Verkäufen (höchstens 7 Tage alt, nach Zustand) minus 5 %. Angebots- und Händlerpreise zählen nicht als Verkäufe. Reicht die Stichprobe nicht, steht ein Schätzwert mit dem Vermerk „Zu wenig Daten“ am Entwurf (`price_note`). Der Vermerk verschwindet, sobald der Preis von Hand gesetzt oder die Anzeige eingestellt ist.

**Versandvergleich** (`app.services.shipping`, docs/versand.md):
Die passenden Paketklassen von DHL, Hermes, DPD und GLS zu Paketmaßen und Gewicht, günstigste zuerst. Empfohlen werden DHL und die zwei günstigsten anderen, mit Haustürzustellung, Verfolgung und Haftung für den Artikelwert. Die günstigste Empfehlung ist der Versandpreis in der Kosten-Untergrenze.

**Preistabelle** (`app_settings.shipping_tariffs`):
Tarifzeilen mit Gültigkeit, Quelle und Stand (Tag des Ablesens). In der App unter „Versand“ änderbar; ohne Bearbeitung gilt die Vorgabe im Code.

**Tages-Check** (`app.tasks.listing_check`, täglich 08:05):
Täglicher Celery-Lauf, der fällige Listings prüft und Anpassungsvorschläge erzeugt. Es gibt kein häufigeres Scanning für Listings. Fällig ist ein ACTIVE-Listing, dessen `next_check_at` erreicht ist und das keinen offenen Vorschlag hat. Telegram bekommt eine Sammelnachricht nur, wenn etwas offen ist; die App zeigt dasselbe unter „Anpassungen“ (`GET /api/listings/due`).

**Senkungsregel** (`listing_rules.evaluate_drop`):
Frühestens 21 Tage nach dem Einstellen, 5 % je Senkung, höchstens eine pro Woche (jede Preisänderung zählt) und höchstens 6 je Anzeige. Aufgerundet auf volle Euro, damit nie mehr als 5 % wegfallen. Keine Senkung ohne Einkaufspreis, an der Untergrenze oder wenn Aufrufe oder Beobachter eingetragen sind (`view_count`, `watcher_count`; noch füllt sie nichts automatisch). Parameter stehen in den Einstellungen unter „Preisregeln“, Tage und Prozent zusätzlich je Listing. Jede Preisänderung steht mit altem und neuem Preis, Grund und Herkunft in `listing_price_changes`. Antworten: Übernommen (Preis + Historie, neu planen), Später (3 Tage), Verwerfen (neu planen).

**Preisautomatik** (`auto_pricing`, ab Werk aus):
Mit dem Schalter senkt der Tages-Check neue Vorschläge auf eBay selbst, sobald Sebastian 20 Senkungsvorschläge einzeln übernommen hat. Kleinanzeigen bleibt beim Vorschlag.
_Avoid_: Auto-Reduzierung
_Avoid_: Scan, Monitoring

**Startseite** (`/start`, `GET /api/dashboard`):
Offene Aufgaben mit Direktlink, 90-Tage-Liste, neue Posten (14 Tage), aktive Anzeigen und Pipeline-Fehler.

**Aufgabe** (`tasks`-Tabelle, `app.services.work_tasks`):
Ein Handgriff für Sebastian: Anzeige einstellen oder löschen, eBay-Angebot beenden, Preis bestätigen, Nachricht ansehen, 90-Tage-Prüfung. Aufgaben folgen aus dem Bestand: Der Abgleich (alle 30 min und beim Öffnen der Startseite) legt fehlende an und schließt erledigte. Von Hand schließen lassen sich nur Nachricht und 90-Tage-Prüfung. Käufernachrichten zeigt die App nur an, beantwortet sie nie; eine Datenquelle dafür fehlt noch. Doppelverkauf, Teilverkauf und späte eBay-Bestellungen meldet weiter nur der Verkaufsabgleich per Telegram.
_Avoid_: Task (das ist ein Celery-Lauf, `app.tasks`)

**90-Tage-Prüfung** (`pruefung_90d`):
Aufgabe „neu bewerten“, sobald ein Artikel 90 Tage nach seiner ersten Anzeige noch im Bestand ist. Neu-Einstellen setzt die Frist nicht zurück; nie inserierte Artikel zählen nicht, ein abgeteilter Posten zählt ab seiner eigenen ersten Anzeige. Antworten: weiter warten, bündeln, anderes Portal. Die App hält die Antwort fest und fragt nach 90 Tagen wieder; sie verkauft, bündelt und inseriert nichts.

**Audit-Ereignis** (`events`-Tabelle, `app.models.audit_event`):
Wer (`human`: Klick in der App, `system`: Celery oder Werkzeug) hat wann was an einem Artikel oder Listing geändert, mit altem und neuem Wert. Ein Hook an der Datenbank-Session schreibt es in derselben Transaktion, deshalb Artikel und Listings nie per `update()` oder rohem SQL ändern. Bleibt beim Löschen erhalten.
