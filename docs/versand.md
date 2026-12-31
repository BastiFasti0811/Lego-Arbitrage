# Versandkosten: Vergleich und Preistabelle

Tickets #52 und #38 (Kleinanzeigen-Versand). Code: `backend/app/domain/shipping.py` (Regeln), `backend/app/services/shipping_tariffs.py` (Vorgabe der Preistabelle), `backend/app/services/shipping.py` (Paketmaße je Artikel), `backend/app/services/dhl_label.py` (Versandschein, nur Mock). Oberfläche: Seite „Versand“ und Abschnitt „Versand“ im Listing-Dialog.

## Preise ändern, ohne Deploy

Seite „Versand“, Abschnitt „Preistabelle“:

- **Neuer Preis** für eine Preiserhöhung: legt eine zweite Zeile mit neuem „Gültig ab“ an und beendet die alte am Tag davor. Der Preis wechselt dann von selbst.
- **Bearbeiten** für Tippfehler, **Löschen** für Klassen, die es nicht mehr gibt.
- **Auf Vorgabe zurücksetzen** verwirft alle Änderungen und nimmt wieder die Werte aus dem Code.

Der bearbeitete Stand liegt als JSON in `app_settings` (`shipping_tariffs`) und ersetzt die Vorgabe **vollständig**. Wer die Vorgabe im Code ändert, ändert damit nichts, solange eine Bearbeitung gespeichert ist.

Seit #38 enthält jede gespeicherte Zeile das Feld `channel`. Code von vor #38 lehnt eine solche Tabelle ab und fällt auf seine Vorgabe zurück. Nach einem Rollback gilt also wieder die alte Vorgabe, bis wieder neuer Code läuft.

## Quellen, abgelesen am 25.12.2026

Inland, Privatkunde, online bezahlt, Abgabe im Shop. Abholung, Inselzuschläge und Sperrgut fehlen. Ausnahme: Das Hermes XL-Paket (28,99 €) gibt es nur mit Abholung, sie ist wie der Sperrgutzuschlag im Preis enthalten.

| Anbieter | Gültig | Quelle |
|---|---|---|
| DHL 2026 | 01.07.2025 (Stand der Preisliste) bis 31.12.2026 | [dhl.de](https://www.dhl.de/de/privatkunden/pakete-versenden/deutschlandweit-versenden/preise-national.html) |
| DHL 2027 | ab 01.01.2027 | [deutschepost.de](https://www.deutschepost.de/de/a/aenderungen2027.html), „vorbehaltlich der abschließenden Genehmigung durch die Bundesnetzagentur“ |
| Hermes | ab 02.03.2026 | [myhermes.de](https://www.myhermes.de/preise/paeckchen-paket/) |
| DPD | Beginn nennt die Seite nicht, eingetragen ist der Abruftag | [dpd.com](https://www.dpd.com/de/de/versenden/preise/), Haftung 520 € laut my.dpd.de |
| GLS | Beginn nennt die Seite nicht, eingetragen ist der Abruftag | [gls-pakete.de](https://www.gls-pakete.de/privat-versenden/preisuebersicht), Haftung 750 € laut [Versandleitfaden](https://www.gls-pakete.de/downloads/Leitfaden_Paketversand_sporadische_Versender_A4_DE-de_2025-02.pdf) (Seite 2, Stand 01/2025) |

GLS verlinkt den Versandleitfaden am 25.12.2026 unter [Downloads](https://www.gls-pakete.de/glossar/downloads). Er gilt für den Versand über gls-pakete.de und die PaketShops. Ersetzt wird höchstens der Einkaufspreis, bei Gebrauchtem der Zeitwert. Seite 3 schließt „Sammlergegenstände“ und „sonstige wertvolle Güter“ über 500 € vom Transport aus. Ob GLS ein teures oder vergriffenes Set dazu zählt, steht dort nicht; der Vergleich berücksichtigt den Ausschluss nicht.

Hermes XXL (33,99 €, ebenfalls nur mit Abholung) ist nicht erfasst. DPD Classic XL ist mit den engeren Grenzen für die Abgabe im Paketshop eingetragen (20 kg, 100 cm, Gurtmaß 250 cm).

## Kleinanzeigen-Versand (#38), abgelesen am 30.12.2026

Quelle: [Kleinanzeigen-Hilfe, „Wie viel kostet die Lieferung …“](https://hilfe.kleinanzeigen.de/hc/de/articles/17212925050780-Wie-viel-kostet-die-Lieferung-und-was-sind-die-Lieferzeiten-bei-Sicher-bezahlen). Die Zeilen tragen den Kanal „Über Kleinanzeigen“ und stehen in der Preistabelle unter einem eigenen Reiter.

- **DHL:** nur Pakete, kein Päckchen. S 6,19 € (2 kg, 60 × 30 × 15 cm), M 7,69 € (5 kg), L 10,49 € (10 kg), XL 18,99 € (31,5 kg). Bei M und L steht neben 120 × 60 × 60 cm ein Sternchen ohne Text auf der Seite. Wir lesen es wie bei DHL selbst als Gurtmaß 300 cm.
- **Hermes:** Päckchen, S-, M- und L-Paket, jeweils bis 25 kg. Zustellung in den PaketShop 3,70 €, 4,50 €, 5,90 € oder 9,90 €. An die Haustür gilt der Online-Preis, weil das Label online in Kleinanzeigen entsteht: 4,89 €, 5,49 €, 6,99 € oder 10,99 €.
- **Haftung:** Die Seite nennt keine. Eingetragen ist die des Direktversands (Hermes-Päckchen 50 €, sonst 500 €). Das ist eine Annahme, der Vergleich kennzeichnet sie mit „(angenommen)“. Der Hinweis im Listing-Dialog nennt die günstigste Klasse mit Verfolgung und genug Haftung für den Artikelwert (höchstens 500 € gefordert). Bei einem 300-€-Set ist das das S-Paket für 4,50 €, nicht das Päckchen.
- **Wer zahlt:** Bei „Sicher bezahlen“ trägt laut Kleinanzeigen immer der Käufer den Versand. Deshalb zählen diese Preise nicht für Empfehlung, Untergrenze und Schmerzgrenze. Sie stehen getrennt im Vergleich und im Listing-Dialog („Über Kleinanzeigen ab …“), als Wert für den Anzeigentext.
- **Nicht erfasst:** die [reduzierte Hermes-Aktion](https://themen.kleinanzeigen.de/reduzierter-hermes-versand/). Sie gilt nur in vier Kategorien ohne Spielzeug, und laut Teilnahmebedingungen lief sie bis 31.01.2026.
- Ob Kleinanzeigen die DHL-Preise zum 01.01.2027 anhebt, nennt die Seite nicht. Eine Änderung trägt man über „Neuer Preis“ im Reiter „Kleinanzeigen“ ein.

## So rechnet der Vergleich

- **Klasse:** Eine Zeile passt, wenn Gewicht und jede eingetragene Grenze eingehalten sind. „Längste + kürzeste“ ist das Maß von Hermes, DPD und GLS, Gurtmaß ist längste Seite + 2 × Breite + 2 × Höhe. Die Lage des Pakets spielt keine Rolle. Teurere Klassen desselben Anbieters ohne Mehrleistung werden ausgeblendet.
- **Empfehlung:** DHL plus die zwei günstigsten anderen Anbieter. Nur Haustür, nur mit Sendungsverfolgung, Haftung mindestens in Höhe des Artikelwerts (gefordert werden höchstens 500 €). Liegt der Wert über jeder Haftung, steht ein Hinweis dabei.
- **Paketmaße**, in dieser Reihenfolge: von Hand am Artikel (fertiges Paket), `lego_sets.box_dimensions` und `weight_kg`, eingebaute Schachtelmaße für 42055, 75192 und 75251 (BrickLink, 25.12.2026). Zu Schachtelmaßen kommen für den Umkarton 4 cm auf Länge, Breite und Höhe (2 cm Polster ringsum) und 0,4 kg. Diese Zuschläge sind geschätzt, nicht gemessen.
- Rebrickable liefert keine Maße. Für alle anderen Sets sind sie einmal von Hand einzutragen.

## Schmerzgrenze

Vorschlag = Kosten-Untergrenze (#48): Einkauf + 10 % Marge + günstigste Empfehlung + Gebühren. Ohne Paketmaße gilt die Pauschale von 6,99 €. Eine eigene Schmerzgrenze gilt, solange sie höher ist. Regel im Einzelnen: `CONTEXT.md`, „Kosten-Untergrenze“.

Auf eBay zahlt der Käufer laut Versand-Richtlinie 6,99 € (`ebay_shipping_cost`). Der Vorschlag rechnet das nicht gegen und liegt dort eher zu hoch.

## DHL-Versandschein per API

Vorbereitet ist nur die Schnittstelle mit Mock. Nichts in der App ruft sie auf, es gibt keinen Zugang und keinen Vertrag. Stand der DHL-Seiten: 25.12.2026.

| | [Private Shipping](https://developer.dhl.com/api-reference/dhl-parcel-de-private-shipping-post-parcel-germany) | [Parcel DE Shipping v2](https://developer.dhl.com/api-reference/parcel-de-shipping-post-parcel-germany-v2) |
|---|---|---|
| Für wen | Privatkundenversand über die Online-Frankierung | Geschäftskunden, typisch über 200 Sendungen im Jahr |
| Voraussetzung | Konto und App im Developer Portal, Freischaltung durch DHL | Geschäftskundenvertrag, Zugang zum Geschäftskundenportal, Abrechnungsnummer |
| Bezahlen | je Warenkorb auf der DHL-Seite | auf Rechnung |
| Haken | DHL meldet die Zahlung an eine angemeldete, von außen erreichbare Adresse. Prod steht im Heimnetz | Vertrag |

Empfehlung: Private Shipping, falls überhaupt. Die Entscheidung liegt bei Sebastian.
