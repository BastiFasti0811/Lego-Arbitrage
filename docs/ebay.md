# eBay Sell API: Einrichtung und Betrieb

Entscheidung und Grenzen: [ADR 0002, Nachtrag 2026-11-02](adr/0002-kein-automatisches-posten.md). Begriffe: „eBay-Angebot (API)“ in [CONTEXT.md](../CONTEXT.md).

## Was die App tut

| Schritt | Aufruf | Wann |
|---|---|---|
| Fotos hochladen | Media API `createImageFromFile` | beim Einstellen; unsere Fotos sind nicht öffentlich, eBay braucht EPS-Adressen |
| Artikel anlegen | `createOrReplaceInventoryItem` (SKU `<interne SKU>-S-<listing>`, z. B. `L-0042-S-17`; Produktion `L-0042-P-17`) | beim Einstellen |
| Angebot anlegen/aktualisieren | `createOffer` / `updateOffer`, Festpreis, EBAY_DE, Kategorie 19006 | beim Einstellen |
| Veröffentlichen | `publishOffer` → Listing ACTIVE, URL, Schmerzgrenze = Kosten-Untergrenze | beim Einstellen |
| Preis ändern | `bulkUpdatePriceQuantity`, höchstens 250 je Angebot in 24 Stunden | Preis im aktiven Listing ändern oder Preisvorschlag übernehmen |
| Beenden | `withdrawOffer`, dann `getOrders` für dieses Angebot → Listing ENDED, bei gefundenem Verkauf SOLD | Knopf „Beenden“ |
| Sendungsnummer melden | `getOrders` bzw. `getOrder`, `getShippingFulfillments`, dann `createShippingFulfillment` | „Sendungsnummer an eBay melden“ unter „Verkäufe“ |
| Verkaufsabgleich | Fulfillment `getOrders` (nur lesend) | Celery alle 30 min (:07/:37) |

### Schreib-Schalter und Bestätigung

An eBay geht ein Schreibzugriff nur, wenn beides stimmt. Die Umgebung (`EBAY_ENVIRONMENT`) spielt dafür keine Rolle.

1. **`EBAY_DRY_RUN=false`** steht in `backend/.env`. Standard ist `true` (Testmodus), auch wenn die Zeile fehlt.
2. **Die Aktion ist bestätigt:** in der App per Dialog, im Befehl per `--confirm`. Die API verlangt `confirm_ebay=true` und antwortet sonst mit 409.

| Aktion im Testmodus | Ergebnis |
|---|---|
| Einstellen | Daten im Log (`ebay.dry_run`) und in der App unter „Daten, die an eBay gehen würden“; der Entwurf bleibt Entwurf |
| Preis ändern, Beenden | Daten im Log, Meldung 409; Preis und Status in der App bleiben, wie sie auf eBay sind |
| Sendungsnummer, `setup` | Daten im Log bzw. auf dem Bildschirm |
| Verkaufsabgleich, `status` | laufen normal, sie lesen nur |

Einstellen, Preis ändern, Beenden, Sendungsnummer und `setup` öffnen im Testmodus keine Verbindung. Richtlinien und Fotos stehen in den Daten deshalb als Platzhalter (`<Foto 01.jpg>`).

Wer den Testmodus wieder einschaltet, beendet vorher die laufenden Angebote. Sonst verkauft eBay weiter, und die App kann sie nicht zurückziehen. Auch ein direkt in eBay beendetes Angebot lässt sich im Testmodus nicht als beendet eintragen, weil die App dafür bei eBay nachfragen müsste.

Die Sperre sitzt an einer Stelle: `EbayClient.guard_write` in `app/services/ebay_api.py`. Jeder Aufruf außer GET läuft hindurch; ausgenommen ist nur die OAuth-Anmeldung.

### Wiederholen und Log

Jede Aktion lässt sich nach einem Fehler oder Timeout gefahrlos wiederholen: Einstellen nimmt das vorhandene Angebot, Beenden fragt vorher den Stand ab, der Preis ist ein absoluter Wert, und die Sendungsnummer wird vor dem Melden an der Bestellung gesucht. Jeder Aufruf steht im Log (`ebay.call` mit Methode, Pfad, Status).

eBay erlaubt 250 Änderungen je Angebot und Kalendertag ([Inventory API](https://developer.ebay.com/api-docs/sell/inventory/resources/inventory_item/methods/bulkUpdatePriceQuantity), abgerufen 25.12.2026), nennt aber keine Zeitzone. Die App zählt darum die übernommenen Preisänderungen der letzten 24 Stunden und lehnt die 251. mit 429 ab. Versuche, die mit einem Fehler endeten, zählt sie nicht mit.

### Gleichzeitige Aktionen

Solange ein Aufruf an eBay läuft, sind Posten und Listing gesperrt (`app/services/listing_lock.py`). Preis ändern, Teilen, Menge ändern, Verkaufen und Löschen warten so lange und prüfen danach den neuen Stand; nach dem Einstellen kommt beim Teilen, Ändern der Menge und Löschen also 409. Ein einzelner Aufruf bricht nach 30 Sekunden ab. Schreibt die KI einen Anzeigentext, sperrt die App erst danach; hat sich inzwischen etwas geändert, kommt 409. Der Verkaufsabgleich sperrt erst nach der Abfrage und nur die betroffenen Posten. Neue Routen, die Status, Menge oder Preis prüfen und dann schreiben, nehmen dieselbe Sperre: erst der Posten, dann das Listing.

### Sendungsnummer

In der App: „Verkäufe“ → am Posten „Sendungsnummer an eBay melden“ (nur bei Posten, die über die eBay-API verkauft sind). Bei einem Teilverkauf steht dasselbe Formular im Inventar unter „Listings“. Die App sucht die Bestellung über die SKU. Gibt es mehrere, nennt sie die Bestellnummern, und du trägst die richtige ein. Leerzeichen und Bindestriche fallen weg, weil eBay nur Buchstaben und Ziffern annimmt.

Steht an der Bestellung schon eine andere Nummer, ändert die App sie nicht; das geht in eBay. Das gilt auch für ein zweites Paket zur selben Bestellung. Hat ein Angebot mehrere Bestellungen, fragt die App immer nach der Bestellnummer, auch wenn die anderen schon versendet sind: So landet eine Nummer nie an der falschen Bestellung. Gespeichert wird die Nummer in der App nicht.

### Auslöser

Eingestellt wird nur auf Klick („In der eBay-Sandbox einstellen“ / „Auf eBay einstellen“ im eBay-Entwurf) oder per `ebay_setup publish`. Ohne Zugangsdaten zeigt die App keinen Knopf, und der Abgleich tut nichts.

Der Preis kommt aus dem Entwurf: `draft_price` rechnet den Zustandsabschlag schon ein, danach greift die Senkungsregel über die Anpassungsvorschläge (`CONTEXT.md`).

## Was nur Sebastian tun kann (Schrittliste)

Kein Schritt braucht ein Passwort in Chat, Ticket oder Notiz. Alles, was geheim ist, landet nur in `backend/.env` auf victus.

### A. Sandbox (zuerst)

1. **Entwicklerkonto:** auf <https://developer.ebay.com> mit einem eigenen Entwicklerkonto anmelden oder eins anlegen (privat, kein Conuti-Konto).
2. **Keyset Sandbox:** unter „Application Keys“ ein Sandbox-Keyset erzeugen. Daraus brauchst du **App ID (Client ID)** und **Cert ID (Client Secret)**. Die Dev ID braucht die App nicht.
3. **Sandbox-Testnutzer:** im Developer-Portal einen Sandbox-Testnutzer anlegen (Bereich „Sandbox“ / „User Access Tokens“). Mit diesem Nutzer gibst du gleich den Consent; dein echtes Konto bleibt unberührt.
4. **RuName:** unter „User Tokens“ → „Get a Token from eBay via Your Application“ eine *eBay Redirect URL* für die Sandbox anlegen, Typ **OAuth**. Als „auth accepted URL“ reicht die eBay-Standardseite. Den angezeigten **RuName** (sieht aus wie `Vorname-AppName-SBX-abcdef`) notieren; er ist kein Secret.
5. **In `backend/.env` auf victus eintragen** (`/srv/lego-arbitrage/backend/.env`, Rechte 0600):
   ```
   EBAY_ENVIRONMENT=sandbox
   EBAY_DRY_RUN=true
   EBAY_CLIENT_ID=<App ID>
   EBAY_CLIENT_SECRET=<Cert ID>
   EBAY_RUNAME=<RuName>
   EBAY_LOCATION_POSTAL_CODE=<PLZ>
   EBAY_LOCATION_CITY=<Ort>
   ```
   PLZ und Ort sind der öffentliche Artikelstandort; eine Straße wird nie übertragen.
6. **Consent-Adresse erzeugen:**
   ```
   cd /srv/lego-arbitrage
   docker compose --env-file .env.prod -f docker-compose.prod.yml run --rm api \
     python -m app.tools.ebay_setup consent-url
   ```
   (Die laufenden Container kennen die neuen Werte erst nach einem Neustart; `run --rm` liest die `.env` frisch.)
7. **Consent geben:** die Adresse im Browser öffnen, **als Sandbox-Testnutzer** anmelden, „Zustimmen“. eBay leitet auf eine Seite weiter; die **komplette Adresse aus der Adresszeile** kopieren. Der Code darin gilt nur ca. 5 Minuten.
8. **Code tauschen** (fragt die Adresse verdeckt ab und schreibt den Refresh-Token in die `.env`, ohne ihn anzuzeigen):
   ```
   docker compose --env-file .env.prod -f docker-compose.prod.yml run --rm \
     -v "$PWD/backend/.env:/ebay.env" api \
     python -m app.tools.ebay_setup exchange --env-file /ebay.env
   ```
9. **Neu starten**, damit API, Worker und Beat den Token lesen: `bash scripts/deploy-prod.sh` (oder `docker compose … up -d`).

10. **Testmodus prüfen, dann ausschalten:** `… run --rm api python -m app.tools.ebay_setup status` muss „Zugang: ok“ melden. In der App bei einem eBay-Entwurf „Testlauf: eBay-Daten erzeugen“ klicken und die Daten ansehen. Passt alles, `EBAY_DRY_RUN=false` setzen und wie in Schritt 9 neu starten. Du arbeitest hier noch in der Sandbox.

Ab hier kann ein Agent weitermachen (Schritt 11 bis 13), du musst nicht dabei sein:

11. `… run --rm api python -m app.tools.ebay_setup setup --confirm` schaltet Geschäftsrichtlinien ein und legt drei Richtlinien namens „Lego-Arbitrage“ an (Versand DHL Paket 6,99 €, sofortige Zahlung, keine Rücknahme) sowie den Lagerort. `… ebay_setup status` prüft alles.
12. Testlauf: in der App ein eBay-Entwurf für ein Test-Set anlegen → „In der eBay-Sandbox einstellen“ und bestätigen. Erwartet: Listing ACTIVE mit `https://www.sandbox.ebay.com/itm/…`.
13. Wieder beenden: „Beenden“ im Listing (zieht das Angebot zurück). Danach den ENDED-Testeintrag in der App löschen, damit er nicht als „inseriert“ zählt.

### B. Produktion (erst nach Sandbox und deiner Freigabe)

1. **Keyset Production** im Developer-Portal erzeugen. eBay schaltet es erst frei, wenn das Thema *Marketplace Account Deletion* erledigt ist: entweder einen Benachrichtigungs-Endpunkt angeben oder die Ausnahme beantragen (die App speichert keine Käuferdaten außer Verkaufspreis und -datum). Was das Portal dort genau verlangt, habe ich nicht geprüft.
2. **RuName Production** wie in A.4, diesmal für Production.
3. In `backend/.env` zuerst `EBAY_DRY_RUN=true` setzen, dann die Sandbox-Werte ersetzen: `EBAY_ENVIRONMENT=production`, neue Client-ID, neues Secret, neuer RuName. Den alten `EBAY_REFRESH_TOKEN` löschen.
4. A.6 bis A.9 wiederholen, Consent diesmal **mit deinem echten eBay-Konto**.
5. Hast du in eBay schon Geschäftsrichtlinien (Versand, Zahlung, Rücknahme), nimmt die App sie, wenn es je Art genau eine gibt oder eine „Lego-Arbitrage“ heißt; sonst die IDs als `EBAY_FULFILLMENT_POLICY_ID`, `EBAY_PAYMENT_POLICY_ID`, `EBAY_RETURN_POLICY_ID` eintragen. Ohne Richtlinien legt `ebay_setup setup --confirm` sie an (nach Schritt 6).
   Im Verkaufsmodus gewerblich gilt für die Rücknahme nur eine Richtlinie namens „Lego-Arbitrage gewerblich“, die du selbst in eBay anlegst; `EBAY_RETURN_POLICY_ID` zählt dann nicht ([verkaufsmodus.md](verkaufsmodus.md)).
6. Einen echten Entwurf im Testmodus prüfen (A.10). Erst wenn die Daten stimmen, `EBAY_DRY_RUN=false` setzen und neu starten. Ab dann geht jede bestätigte Aktion an dein echtes Konto.

Der Refresh-Token läuft nach 18 Monaten ab (eBay-Standard); dann A.6 bis A.9 wiederholen. `exchange` meldet das Ablaufdatum.

## Offene Punkte, die erst die Sandbox klärt

- **Pflicht-Merkmale der Kategorie 19006 auf EBAY_DE.** Gesetzt werden `brand`/`mpn` sowie die Merkmale Marke, Produktart, LEGO Set-Nummer und (falls bekannt) LEGO Themenwelt. Fehlt eBay ein Pflichtmerkmal, lehnt `publishOffer` mit Fehler 25002 ab; die App zeigt den Text, SKU und Angebot bleiben gespeichert, und der nächste Versuch nimmt dasselbe Angebot.
- **Zustände:** Neu → `NEW`, Neu geöffnet → `NEW_OTHER`, Gebraucht (auch unvollständig, mit Zustandsbeschreibung) → `USED_EXCELLENT`. Ob 19006 auf ebay.de `NEW_OTHER` annimmt, ist ungeprüft.
- **Sendungsnummern mit DHL Paket.** eBays Liste der Versandcodes kennt für Deutschland `DHL` nur mit der Beschreibung „DHL Express“ ([ShippingCarrierCodeType](https://developer.ebay.com/devzone/xml/docs/reference/ebay/types/ShippingCarrierCodeType.html), abgerufen 25.12.2026), einen eigenen Code für DHL Paket gibt es dort nicht. Die App sendet `DHL`; ob der Link zur Sendungsverfolgung stimmt, zeigt erst eine echte Bestellung.
- **Versandservice-Code** `DE_DHLPaket` in der angelegten Versand-Richtlinie ist ungeprüft.

## Grenzen

- Nur Lego-Sets mit Setnummer und mindestens einem Foto. Sonstige Artikel bleiben beim Einstellen von Hand.
- Teilverkäufe (Menge > 1, nur ein Teil verkauft) bucht der Abgleich nicht; er meldet sie einmal je neuer Bestellung per Telegram. Aufgeteilt wird in der App, nachdem das eBay-Angebot beendet ist.
- Ein Posten mit laufendem eBay-Angebot lässt sich nicht teilen, und seine Menge lässt sich nicht ändern (409): eBay würde sonst weiter die alte Menge verkaufen. Ablauf: Angebot beenden, teilen oder Menge ändern, den Rest neu einstellen. Kommt ein weiteres Stück dazu, als eigenen Posten anlegen („Trotzdem neu anlegen“).
- „Beenden“ gleicht die Bestellungen des Angebots sofort ab: Ein Vollverkauf wird gebucht, ein Teilverkauf gemeldet, jeweils in der App und per Telegram. Lassen sich die Bestellungen nicht abfragen, bleibt das Listing offen; noch einmal beenden oder den nächsten Abgleich abwarten.
- eBay zeigt Bestellungen mit Verzögerung. Taucht eine erst nach dem Beenden auf, meldet der Abgleich sie (30 Tage lang), bucht sie aber nicht: Der Posten kann inzwischen geteilt oder anders verkauft sein. Ist der Posten oder das beendete Listing gelöscht, fehlt die Zuordnung, und die Meldung bleibt aus.
- „Verkauft markieren“ mit Plattform eBay zieht ein noch laufendes Angebot nicht zurück. Bei Menge > 1 verkauft eBay die übrigen Stücke weiter, und die App sieht diese Bestellungen nicht. Zuerst das eBay-Angebot beenden.
- Bricht das Einstellen mit einem Timeout ab, kann das Angebot trotzdem online sein, während die App noch einen Entwurf zeigt. „Entwurf verwerfen“ lässt es online. Stattdessen noch einmal einstellen: Die App übernimmt dann das laufende Angebot.
- Ist ein Posten anderswo verkauft, zieht der Abgleich das eBay-Angebot nicht selbst zurück, weil dafür die Bestätigung fehlt. Er meldet es einmal per Telegram, danach erinnert der Tages-Check. Beenden unter „Fällige Anpassungen“ → „Auf eBay beenden“; bis dahin kann das Stück auf eBay noch verkauft werden.
- Kleinanzeigen-Anzeigen werden nach einem eBay-Verkauf nie gelöscht, nur gemeldet. Stellt der Kleinanzeigen-Agent in dem Moment gerade ein, steht das extra in der Meldung.
- Eine eBay-Bestellung für einen Posten, der schon anderswo verkauft ist, meldet Telegram als „Doppelt verkauft“; stornieren muss Sebastian in eBay.
- Ein auf eBay verkaufter Posten bekommt (noch) keinen DealFeedback-Eintrag wie beim Verkauf von Hand. Folgeaufgabe.
- Titel und Text eines laufenden eBay-Angebots ändert die App nicht; die App sperrt die Änderung, damit sie nicht von eBay abweicht.
- Kaufen und Bieten gibt es nicht.
