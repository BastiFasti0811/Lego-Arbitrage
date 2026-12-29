---
name: lego-eingang
description: Fotos aus Eingang/neu zu Inventarposten machen. Use when Sebastian sagt "/lego-eingang", "neue Fotos sind drin", "nimm den Eingang", "leg die Sachen an" oder Fotos in Eingang/neu liegen und ins Inventar sollen. Erkennt die Artikel, gleicht sie gegen Prod-Inventar und die eigenen Anzeigen ab, legt sie nach Freigabe an und hinterlegt Anzeigentexte als Entwurf.
---

# Eingang: Fotos zu Inventarposten

Zweiter Weg ins Inventar neben der Foto-first-Anlage in der App. Spec: `docs/superpowers/specs/2026-09-20-eingang-workflow-design.md`.

**Nichts wird ohne Freigabe geschrieben.** Der Durchgang endet mit einer Tabelle; erst nach Sebastians Ja läuft der Import.

## Die zwei Regeln, die den Rest bestimmen

1. **Lego wird als neu verkauft.** Lego-Posten bekommen `NEW_SEALED`, die Fotos dienen nur der Inventarisierung. Ausnahme: sichtbarer Kartonschaden oder Sebastian sagt ausdrücklich „gebraucht mit meinen Fotos". Kartonschaden kommt als Hinweis in die Notiz **und** in die Tabelle.
2. **Was du nicht sicher erkennst, wird nicht angelegt.** Unlesbare Setnummer, unklare Marke, mögliche Dublette: Zeile in die Tabelle mit Vermerk, Entscheidung bei Sebastian. Die zugehörigen Originalfotos wandern nach `Eingang/Nachpruefung/<Datum>/` (nicht in `Eingang/neu` liegen lassen — sonst sichtet sie der nächste Durchgang immer wieder mit).

## Ablauf

1. **Vorbereiten** (lokal, aus dem Repo-Wurzelverzeichnis):
   ```
   PYTHONPATH=backend backend/.venv/Scripts/python.exe -m app.tools.eingang_prepare prepare Eingang/neu Eingang/arbeit
   ```
   Packt ZIPs aus (das Archiv bleibt als `.zip.verarbeitet` liegen, weil HEIC, Videos und Belege darin nicht ausgepackt werden), überspringt schon importierte Fotos, verkleinert auf 2000 px ohne Metadaten, schreibt `gruppen.json`.
2. **Sichten**: Jedes Foto in `Eingang/arbeit` mit dem Read-Tool ansehen. Bei mehr als etwa 30 Fotos auf parallele Subagents aufteilen (Datei-Liste, Rückgabe: Artikel, Setnummer, Zustand, Menge, Mängel, Sicherheit). Gruppierung aus `gruppen.json` ist ein Vorschlag — bei Lego über die Setnummer korrigieren, sonst über den Bildinhalt.
3. **Abgleichen**:
   - Prod-Inventar lesen (read-only SQL, siehe unten). Lego über `set_number`, sonst über den Namen.
   - Eigene Anzeigen aus der App lesen: Listings mit Status `ACTIVE` oder `PAUSED` (read-only SQL, siehe unten).
   - eBay zusätzlich im Verkäufercockpit im Browser prüfen. Nur lesen.
   - Kleinanzeigen-Seiten öffnet kein Agent, auch nicht zum Lesen (ADR 0002). Den Abgleich mit „Meine Anzeigen" macht Sebastian von Hand; in der Tabelle darauf hinweisen, dass die Spalte „schon inseriert" für Kleinanzeigen nur den Stand der App zeigt.
4. **Tabelle vorlegen**: je Artikel Bezeichnung, Warengruppe, Zustand, Menge, Anzahl Fotos, schon im Inventar, schon inseriert, geplante Aktion. Abweichungen und Unsicherheiten ausdrücklich nennen.
5. **Nach Freigabe importieren**: `manifest.json` schreiben, Fotos daneben legen — bei Lego-Artikeln die Fotodateien wenn möglich nach der Setnummer benennen (z.B. `75893.jpg` statt `PXL_...jpg`), das macht den Posten in der Foto-Ablage auf Anhieb erkennbar — Sicherungs-Dump ziehen, Probelauf, dann `--apply`.
   **Freistellen (Lego, vor dem Probelauf):** Nachdem Manifest und Fotos im Import-Verzeichnis liegen, die Fotos vorn/hinten lokal freistellen (Ticket #43, kein externer Dienst):
   ```
   cd backend && uv run --no-project --with "rembg[cpu]==2.0.95" --with pillow python -m app.tools.freistellen ../Eingang/import/<Datum> --manifest
   ```
   Legt je Foto `<name>_frei.png` (transparent) und `<name>_weiss.jpg` (weißer Grund, 1:1, 1600 px) neben das Original und setzt die weißen Fassungen vorne in die Fotoliste des Postens, die Originale bleiben dahinter. Liegen Namensvettern im Ordner (`a.jpg` und `a.png`), steht die Endung im Ausgabenamen: `a_jpg_frei.png`/`a_jpg_weiss.jpg` und `a_png_frei.png`/`a_png_weiss.jpg`; ebenso bei Fotos, deren Name selbst auf eine Endung endet (`a_jpg.png` → `a_jpg_png_frei.png`/`a_jpg_png_weiss.jpg`). EAN-Fotos (`ean` im Dateinamen oder `--ohne <datei>`) bleiben unverändert. Rechenzeit auf victus etwa 14 s je Foto, bis 8 GB RAM; der erste Lauf lädt das Modell einmalig (928 MB). Jede weiße Fassung ansehen, bevor importiert wird; ein „Pruefen:“-Hinweis heißt meist Fensterkarton mit verlorener Verpackung; solche Fotos trägt das Tool nicht ein. Eine von Hand verworfene Fassung und **Schadensfotos** (aufgerissener Karton, Druckstellen) per `--ohne <datei>` ausschließen: Das Modell schneidet beschädigte Kanten teils mit weg, ohne zu warnen. Mehr als 8 Fotos je Posten nimmt der Import nicht an, das Tool lässt die Liste dann unverändert und warnt.
   Bestätigte Dubletten (schon im Inventar oder schon inseriert) bekommen keinen Manifest-Eintrag; ihre Fotos trotzdem aus `Eingang/neu` wegräumen (`mark_processed` + Verschieben nach `Eingang/verarbeitet/<Datum>-dubletten/`), sonst sichtet sie der nächste Durchgang wieder mit.
6. **Nachhalten**: Ergebnis gegen das Manifest prüfen (Summary nennt `created`, `skipped`, `photos`, `listings`), dann abschließen:
   ```
   PYTHONPATH=backend backend/.venv/Scripts/python.exe -m app.tools.eingang_prepare finish --manifest <manifest-verzeichnis>
   ```
   Das merkt sich die Hashes und räumt die Originale nach `Eingang/verarbeitet/<Datum>/`. **`--manifest` nicht weglassen:** Nur so bleiben die Fotos zurückgestellter Artikel im Eingang liegen; ohne die Angabe gilt alles als verarbeitet. Erst nach diesem Schritt gelten Fotos als erledigt — bricht der Import ab, sieht der nächste Lauf sie wieder.

## Manifest

```json
{"mark": "Eingang 2026-09-20",
 "items": [{"key": "E01", "item_type": "LEGO", "set_number": "75192", "set_name": "Millennium Falcon",
            "condition": "NEW_SEALED", "quantity": 1, "buy_date": "2026-09-20", "notes": "",
            "location_box": "B03", "location_slot": "2",
            "photos": ["falcon.jpg"],
            "listings": [{"platform": "KLEINANZEIGEN", "status": "DRAFT", "title": "…", "body": "…",
                          "platform_category": "Spielzeug > Bausteine"}]}]}
```

`item_type` ist `LEGO` (dann ist `set_number` Pflicht, `product_group` wird automatisch „Lego") oder `GENERIC` mit eigener `product_group`. Listings: `DRAFT` für vorbereitete Texte, `ACTIVE` mit `price` und `url` für Anzeigen, die es schon gibt. Titel maximal 120 Zeichen.

Optionale Felder je Artikel:
- `location_box`, `location_slot`: Kiste (`B03`; „Kiste 3" wird umgeschrieben) und optional Beutel/Fach. Nennt Sebastian beim Eingang keine Kiste, danach fragen: Ohne Kiste lässt sich der Posten nicht inserieren, und ein `ACTIVE`-Listing bricht den Import vor dem ersten Schreiben ab. Entwürfe gehen auch ohne.
- `buy_price`, `buy_shipping`, `buy_platform` (höchstens 100 Zeichen), `buy_url`: nur wenn der Kauf belegt ist, etwa bei einem Altbestands-Import aus einer Einkaufstabelle. Dachbodenfunde bleiben ohne Kaufpreis.

## Befehle

Sicherung vor dem ersten Schreibzugriff:
```
ssh lego-prod 'D=/mnt/HC_Volume_105179687/lego-arbitrage/backups/manual; mkdir -p $D; docker exec lego-postgres-prod pg_dump -U lego -d lego_arbitrage --clean --if-exists | gzip > $D/pre-eingang-$(date +%Y%m%d-%H%M%S).sql.gz'
```

Bestand lesen (read-only):
```
ssh lego-prod "docker exec -e PGOPTIONS='-c default_transaction_read_only=on' lego-postgres-prod psql -U lego -d lego_arbitrage --csv -c 'SELECT id, set_number, item_type, product_group, set_name, condition, quantity, status, sku, location_box, location_slot FROM inventory_items ORDER BY id;'"
```

Eigene laufende Anzeigen lesen (read-only):
```
ssh lego-prod "docker exec -e PGOPTIONS='-c default_transaction_read_only=on' lego-postgres-prod psql -U lego -d lego_arbitrage --csv -c \"SELECT l.id, l.item_id, i.set_number, i.set_name, l.platform, l.status, l.title, l.current_price, l.url FROM listings l JOIN inventory_items i ON i.id = l.item_id WHERE l.status IN ('ACTIVE','PAUSED') ORDER BY l.id;\""
```

Import (Verzeichnis mit `manifest.json` und Fotos):
```
scp -r <verzeichnis> lego-prod:/tmp/eingang
ssh lego-prod 'docker cp /tmp/eingang lego-api-prod:/tmp/eingang'
ssh lego-prod 'docker exec -e PYTHONPATH=/app -w /app lego-api-prod python -m app.tools.import_inventory /tmp/eingang'          # Probelauf
ssh lego-prod 'docker exec -e PYTHONPATH=/app -w /app lego-api-prod python -m app.tools.import_inventory /tmp/eingang --apply'
ssh lego-prod 'docker exec lego-api-prod rm -rf /tmp/eingang; rm -rf /tmp/eingang'
```

## Grenzen

- Keine Marktpreis-Recherche in diesem Durchgang. Lego bekommt den Marktwert vom Bewertungslauf, bei Nicht-Lego bleibt der Preis leer, bis Sebastian einen nennt.
- Dieser Skill stellt keine Anzeigen ein. Entwürfe landen in der App; Kleinanzeigen-Entwürfe stellt Sebastian mit dem Übergabepaket aus der App von Hand ein (ADR 0002).
- Der Import ist wiederholbar: Der Marker `[<mark> <key>]` in der Notiz verhindert Dubletten. Bei einem Abbruch denselben Aufruf erneut starten.
