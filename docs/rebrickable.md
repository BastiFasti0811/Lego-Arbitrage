# Rebrickable: Katalogdaten und offizielles Set-Bild

Ticket #53. Code: `backend/app/services/catalog.py` (Adapter), `backend/app/services/official_image.py` (Bild und Hinweis), `backend/app/domain/photos.py` (Regeln), `backend/app/imaging.py` (1:1-Pipeline). Für Kleinanzeigen-Übergabepaket und eBay wendet `backend/app/services/listing_photos.py` die Bildregeln an. Begriffe: „Offizielles Bild“ und „Katalog“ in [CONTEXT.md](../CONTEXT.md).

## Einrichten

1. Auf <https://rebrickable.com> anmelden und in den Kontoeinstellungen einen API-Key erzeugen.
2. Vorher die [Nutzungsbedingungen](https://rebrickable.com/terms/) lesen, siehe „Bildrechte“ unten.
3. In `backend/.env` auf victus eintragen (`/srv/lego-arbitrage/backend/.env`, Rechte 0600), nicht in Chat, Ticket oder Notiz:
   ```
   REBRICKABLE_API_KEY=<Key>
   ```
4. Der Key greift nach dem nächsten Deploy (`bash scripts/deploy-prod.sh`), weil der API-Container dabei neu angelegt wird.
5. Echten Abruf prüfen, liest nur:
   ```bash
   docker exec lego-api-prod python -m app.tools.catalog_lookup 75192
   ```
   Die erste Zeile muss „Quelle: Rebrickable API v3“ lauten, die Werte müssen zur Tabelle unten passen.

Ohne Key antwortet der Mock. Er kennt nur die drei Sets unten und liefert nie ein Bild, damit Testdaten nicht an echten Posten landen. Die App zeigt dann keinen Knopf.

## Echter Abruf

**Offen:** Es ist noch kein Key gesetzt (Stand 24.12.2026). Geprüft ist bisher:

| Prüfung (24.12.2026) | Ergebnis |
|---|---|
| `GET /api/v3/lego/sets/75192-1/` mit ungültigem Key | 401, das Tool meldet „lehnt den API-Key ab“ |
| Bild 75251-1 vom CDN durch die Pipeline | 353.847 Byte → JPEG 1600 × 1600, 182.282 Byte |
| Feldnamen der API-Antwort | **nicht gegen die echte API geprüft.** Die Swagger-Spec beschreibt keine Antwortfelder. Fehlt ein Pflichtfeld, meldet die App „unerwartetes Format“ und speichert nichts |

Erwartete Werte, aus den CSV-Downloads von Rebrickable vom 24.12.2026:

| Set | Name | Thema | Jahr | Teile | Minifiguren |
|---|---|---|---|---|---|
| 42055 | Bucket Wheel Excavator | Technic | 2016 | 3929 | 0 |
| 75192 | Millennium Falcon | Star Wars / Ultimate Collector Series | 2017 | 7541 | 10 |
| 75251 | Darth Vader's Castle | Star Wars | 2018 | 1060 | 6 |

Ein Gewicht liefert Rebrickable nicht, `weight_kg` bleibt leer.

## Rate-Limit

Laut [API-Doku](https://rebrickable.com/api/v3/docs/), gelesen am 24.12.2026: „Accounts are allowed to send on average one request/sec, with some small allowance for burst traffic.“ Darüber kommt 429 mit „Expected available in N seconds“. Wer 429 ignoriert, riskiert eine IP-Sperre von ein bis zwei Tagen.

Der Adapter sendet je Prozess höchstens eine Anfrage pro Sekunde. Nach 429 wartet er die genannte Zeit, ohne Angabe 2, 4, dann 8 Sekunden. Nach vier Versuchen oder bei mehr als 15 Sekunden Restwartezeit bricht er sofort mit einer Meldung ab, auch bei jedem weiteren Klick bis dahin. Ein Set braucht drei bis vier Anfragen, also etwa drei Sekunden. Für Massenabfragen verlangt Rebrickable die CSV-Downloads statt der API.

## Offizielles Bild in der Anzeige

- Inventar → „Bearbeiten“ → „+ Offizielles Bild laden“. Nur auf Klick, nie automatisch.
- Gespeichert als `kind=official` mit `source` und `source_url`, 1:1, 1600 px, JPEG, weißer Grund.
- Reihenfolge: hinter allen eigenen Fotos. Ohne eigenes Foto geht es nicht raus, und der Posten gilt weiter als „ohne Foto“.
- Kennzeichnung: Der Entwurf bekommt den Satz „Hinweis: Das letzte Bild ist ein offizielles Produktbild (Quelle: Rebrickable), kein Foto des angebotenen Artikels.“ Er wird bei jedem Upload und Löschen von Fotos nachgezogen und steht nur da, wenn das Bild auch rausgeht. Hebt der Hinweis einen Kleinanzeigen-Text über 4000 Zeichen, bleibt der Text ganz und das Übergabepaket meldet ihn als zu lang (#91). Im Bild selbst steht nichts, weil eBay Text und Wasserzeichen auf Fotos verbietet.
- eBay bekommt das Bild nur bei „Neu & Versiegelt“ und „Neu & Geöffnet“. Die [Bilderstandards](https://www.ebay.de/help/policies/listing-policies/grundsatz-zu-den-ebaybilderstandards?id=4370) (gelesen 24.12.2026) verbieten „Standardbilder bei Artikeln, die gebraucht, beschädigt oder defekt sind“.

## Bildrechte (ungeklärt)

Die Kennzeichnung ersetzt keine Nutzungserlaubnis. Rechteinhaber der Produktbilder ist vermutlich die LEGO Gruppe, nicht Rebrickable. Eine Erlaubnis für Verkaufsanzeigen ist nicht belegt: Die Nutzungsbedingungen von Rebrickable ließen sich am 24.12.2026 nicht automatisch abrufen (403), und eBay verlangt, dass die Rechte Dritter gewahrt sind. Vor der ersten Anzeige mit offiziellem Bild klären.
