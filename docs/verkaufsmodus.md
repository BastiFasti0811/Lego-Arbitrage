# Verkaufsmodus privat/gewerblich (#51)

Ob privat oder gewerblich verkauft wird, entscheidet Sebastian mit dem Steuerberater. Die App bereitet beide Modi vor und gibt keine Rechtsberatung. Umschalten: Einstellungen → „Verkaufsmodus“ (`app_settings.sales_mode`, `private` oder `commercial`, Vorgabe `private`).

## Was der Schalter ändert

| | Privat | Gewerblich |
|---|---|---|
| Baustein am Textende | „Privatverkauf, keine Garantie/Rücknahme.“ | „Gewerblicher Anbieter“, dazu je ein Platzhalter für Widerrufsbelehrung und Impressum |
| eBay-Gebühr in der Untergrenze | 0 € | 12 % bis 990 €, darüber 3 %, plus 0,45 € |
| Kleinanzeigen-Gebühr in der Untergrenze | 0 € | 4,49 € je Anzeige |
| eBay-Rücknahme-Richtlinie | „Lego-Arbitrage“ (keine Rücknahme) | „Lego-Arbitrage gewerblich“, legt Sebastian selbst in eBay an |

- Alle Entwürfe werden beim Umschalten umgestellt. Offene Einstell-Aufträge sperren den Wechsel, weil genau dieser Text freigegeben ist.
- Laufende Anzeigen ändert die App nicht. Die Einstellungsseite zählt, wie viele nicht zum Modus passen.
- Solange ein Platzhalter im Text steht oder die Kennzeichnung nicht passt, stellt die App den Entwurf nicht ein (eBay-API und Einstell-Auftrag). Von Hand kopieren geht weiter.
- Beim Wechsel auf gewerblich entfernt die App nur einen vollständig bekannten Satz am Anfang eines Absatzes („Privatverkauf, keine Garantie/Rücknahme.“ und die Varianten aus den Entwürfen). Steht der Hinweis in einem anderen Satz, geht der Satz weiter („…, Abholung z.B. in Köln“) oder nennt er die Gewährleistung, bleibt der ganze Text stehen und ist gesperrt, bis er von Hand angepasst ist.
- Gewerblich gesperrt sind gängige Hinweise auf Privatverkauf („Privater Verkauf“, „Verkauf von privat“) und gängige Ausschlüsse von Garantie, Gewährleistung, Mängelhaftung, Rücknahme, Rückgabe und Umtausch („keine …“, „ohne …“, „Ausschluss …“, „… ausgeschlossen“, „… nicht möglich“). Groß geschriebene Adjektive („Keine Gesetzliche Gewährleistung“), Zeilenumbrüche im Satz und Abkürzungen („jegl.“, „gem. § 437 Nr. 1 BGB“) zählen mit. Das ist eine Wortliste (`_PRIVATE_HINT`), keine Rechtsprüfung: Anders formulierte Ausschlüsse („Gekauft wie gesehen“, „Garantie: keine“, „Privat-Verkauf“) erkennt sie nicht.
- Die App kürzt keinen Anzeigentext, in keinem Modus: weder beim Wechsel noch bei „Inserat vorbereiten“, Fotoänderungen oder der Übergabe an den Einstell-Agenten. Am Textende stehen Kennzeichnung und Rechtstexte. Ist ein Kleinanzeigen-Text samt Baustein und Bildhinweis länger als 4000 Zeichen, warnt „Inserat vorbereiten“ mit der Zeichenzahl, und der Einstell-Auftrag lehnt ihn ab.
- Wer die Platzhalter durch geprüfte Texte ersetzt hat, behält sie: Ein Wechsel auf privat löscht sie nicht, sondern sperrt den Entwurf, bis der Text angepasst ist.

## Woher die Texte kommen

- **Privat:** wörtlich aus Entwürfen, die am 26.12.2026 auf Prod lagen. Der Satz nennt Garantie und Rücknahme, nicht die gesetzliche Gewährleistung. Ob er als Ausschluss reicht, ist nicht geprüft.
- **Gewerblich:** kein Rechtstext, nur Platzhalter. Geprüfte Texte gehören nach `COMMERCIAL_NOTE` in `backend/app/services/sales_mode.py` oder von Hand in den Entwurf.
- Die KI bekommt die Anweisung, nichts zu Garantie, Gewährleistung, Rücknahme, Widerruf oder Impressum zu schreiben.

## Gebühren und Quellen (gelesen am 26.12.2026)

| Plattform | Modus | Satz | Quelle |
|---|---|---|---|
| eBay.de | privat | Verkauf innerhalb Deutschlands kostenlos | [eBay: Gebühren für private Verkäufer](https://www.ebay.de/help/selling/fees-credits-invoices/gebuhren-fur-private-verkaufer?id=4822) |
| eBay.de | gewerblich | Spielzeug (Kategorie 220): 12 % bis 990 €, 3 % auf den Teil darüber, 0,45 € je Bestellung (bis 10 €: 0,35 €), ohne MwSt. | [eBay: Gebühren für gewerbliche Verkäufer](https://www.ebay.de/help/selling/fees-credits-invoices/gebuhren-fur-gewerbliche-verkaufer?id=4809) |
| Kleinanzeigen | privat | grundsätzlich kostenlos | [Kleinanzeigen: Gebühren für gewerbliche Nutzer](https://themen.kleinanzeigen.de/gebuehren-kleinanzeigen-gewerbliche-nutzer/) (nennt auch private) |
| Kleinanzeigen | gewerblich | Waren: 2 Anzeigen in 30 Tagen frei, danach 3,49 bis 4,49 € inkl. MwSt., Verlängerung nach 30 Tagen kostet erneut | dieselbe Seite |
| Kleinanzeigen PRO | gewerblich | Basic ab 39 €, Power ab 59 €, Premium ab 99 € im Monat zzgl. MwSt. | [Kleinanzeigen PRO](https://themen.kleinanzeigen.de/pro-infopoint/mit-pro-umsatz-steigern/) |

Ändern sich die Sätze, `FEES` in `backend/app/services/sales_mode.py` samt `read_on` anpassen.

## Was die Untergrenze nicht enthält

- **Umsatzsteuer**, weder auf den Verkaufspreis noch auf die eBay-Gebühren. Ob Kleinunternehmer oder Regelbesteuerung gilt, ist offen. Bis das geklärt ist, liegt die gewerbliche Untergrenze möglicherweise zu tief.
- **PRO-Pakete:** Monatspreis, der von Paket und Anzeigenzahl abhängt und sich keinem Artikel zuordnen lässt. Mit PRO-Paket sind die 4,49 € je Anzeige zu hoch angesetzt.
- **„Sicher bezahlen“** bei Kleinanzeigen: Dafür gibt es noch keine geprüfte Quelle.
- **Deal-Bewertung und realisierter Gewinn** (`roi_calculator.py`) rechnen in beiden Modi weiter mit 14,8 % plus 0,70 € (`EBAY_PROVISION_*`, `EBAY_PAYMENT_*`).

## Kennzeichnung bei den Plattformen

Den sichtbaren Anbietertyp setzt das Konto, nicht die App. Kleinanzeigen stellt private Konten laut [PRO-Seite](https://themen.kleinanzeigen.de/pro-infopoint/mit-pro-umsatz-steigern/) nicht um: Für gewerbliche Anzeigen ist ein neues Konto mit anderer E-Mail-Adresse nötig.
