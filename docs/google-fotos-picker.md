# Google-Fotos-Picker einrichten (Ticket #42)

Fotos von Lego-Sets (meist drei je Set: vorn, hinten, EAN) kommen über die
Google Photos Picker API in den Eingang. In der App unter **Inventar → Aus
Google Fotos** wählst du die Bilder in Google Fotos aus. Die App lädt die
Originale nach `Eingang/neu` des Arbeits-Checkouts, danach läuft `/lego-eingang`
wie bisher.

Grundlage ist die offizielle Doku, gelesen am 22.12.2026:
[Picker API](https://developers.google.com/photos/picker/guides/get-started-picker),
[Sessions](https://developers.google.com/photos/picker/reference/rest/v1/sessions),
[Medien laden](https://developers.google.com/photos/picker/guides/media-items),
[Scopes](https://developers.google.com/photos/overview/authorization),
[OAuth für Web-Server](https://developers.google.com/identity/protocols/oauth2/web-server).

## Was die App darf und was nicht

- **Scope:** nur `https://www.googleapis.com/auth/photospicker.mediaitems.readonly`.
  Die App sieht ausschließlich die Fotos, die du im Picker auswählst. Die
  Mediathek kann sie nicht durchsuchen.
- **Kein gespeichertes Token:** Die App fordert ein Online-Token an
  (`access_type=online`). Es gilt eine Stunde und liegt nur im Speicher des
  API-Containers. Auf der Platte liegt nichts, und es gibt kein Refresh-Token.
  Nach einer Stunde oder einem Neustart verbindest du einfach neu. Google fragt
  dann meist nur noch nach dem Konto.
- **Secrets:** Client-ID und Client-Secret stehen nur in `backend/.env` auf victus.
  Die Datei hat die Rechte 0600, `deploy-prod.sh` setzt sie bei jedem Deploy.
  Die Werte kommen nie ins Git und nie ins Image.

## Warum die Weiterleitung auf `localhost` zeigt

Google erlaubt bei OAuth-Clients vom Typ **Webanwendung** ohne HTTPS nur
`localhost` als Ziel. LAN-IPs wie `192.168.50.89` und Namen wie `victus.local`
lehnt Google ab. Die App läuft nur im LAN unter `http://…/lego`. Deshalb:

- **Am Browser auf victus** (`http://localhost/lego`) funktioniert alles
  ohne Zusatzschritt: Google leitet zurück, die App ist verbunden.
- **An einem anderen Gerät** landest du nach der Google-Anmeldung auf einer
  Fehlerseite unter `http://localhost/...`. Das ist erwartet. Kopiere die
  komplette Adresse aus der Adresszeile in das Feld „Nicht an victus?“ im
  Dialog und klicke **Übernehmen**. Der Code darin gilt nur einmal und nur ein
  paar Minuten.

## Einmalig: Google-Cloud-Projekt und OAuth-Client anlegen

Das machst du selbst, mit dem Google-Konto, dessen Fotos du auswählen willst.
Die Menünamen entsprechen der Google Cloud Console vom Dezember 2026 und können
sich ändern.

1. Öffne <https://console.cloud.google.com/> und lege ein neues Projekt an,
   zum Beispiel `lego-arbitrage-fotos`.
2. **APIs & Dienste → Bibliothek**: Suche nach **Photos Picker API** und
   aktiviere sie. Gemeint ist die Picker API, nicht die „Photos Library API“.
3. **Google Auth Platform** (früher „OAuth-Zustimmungsbildschirm“):
   - **Branding:** App-Name `Lego-Arbitrage`, deine E-Mail als Support- und
     Entwickleradresse.
   - **Zielgruppe:** Typ **Extern**, Status **Testen** lassen. Unter
     **Testnutzer** dein Google-Konto eintragen. Andere Konten können sich dann
     nicht anmelden.
   - **Datenzugriff:** **Bereiche hinzufügen** und
     `https://www.googleapis.com/auth/photospicker.mediaitems.readonly`
     eintragen. Taucht er in der Liste nicht auf, die URL ins Feld „Bereiche
     manuell hinzufügen“ einfügen.
4. **Clients → Client erstellen:**
   - Anwendungstyp: **Webanwendung**
   - Name: `lego-arbitrage-victus`
   - Autorisierte JavaScript-Quellen: leer lassen
   - **Autorisierte Weiterleitungs-URIs**, genau diese Zeile ohne
     abschließenden Schrägstrich:

     ```
     http://localhost/lego/api/google-photos/auth/callback
     ```

   Nach **Erstellen** zeigt Google Client-ID und Client-Secret an. Das Fenster
   offen lassen.
5. Auf victus in `/srv/lego-arbitrage/backend/.env` ergänzen. Nicht in den Chat,
   nicht in ein Ticket:

   ```
   GOOGLE_PHOTOS_CLIENT_ID=<Client-ID>.apps.googleusercontent.com
   GOOGLE_PHOTOS_CLIENT_SECRET=<Client-Secret>
   ```

   Die Redirect-URI ist voreingestellt. Setze `GOOGLE_PHOTOS_REDIRECT_URI` nur,
   wenn du in Schritt 4 eine andere eingetragen hast. Beide Werte müssen Zeichen
   für Zeichen übereinstimmen.
6. In `/srv/lego-arbitrage/.env.prod` den Eingang eintragen:

   ```
   EINGANG_NEU_ROOT=/home/sebastian/projekte/privat/Lego-Arbitrage/Eingang/neu
   ```

   Ohne diese Zeile bricht `docker compose` mit einer Meldung ab. Existiert der
   Ordner nicht (Tippfehler), startet der API-Container nicht und Docker legt
   auch keinen Ordner an. So landen Fotos nie still im falschen Ordner.
7. Deployen: `bash scripts/deploy-prod.sh`.

## Benutzen

1. Inventar → **Aus Google Fotos** → **Mit Google Fotos verbinden**.
   Google zeigt beim ersten Mal den Hinweis „Google hat diese App nicht
   überprüft“. Bei einer App im Testmodus mit dir als Testnutzer ist das normal:
   **Weiter** wählen.
2. **Fotos auswählen** öffnet Google Fotos in einem neuen Tab. Wähle die Bilder
   aus und tippe auf **Fertig**. Der Tab schließt sich selbst.
3. Die App merkt das, lädt die Originale nach `Eingang/neu` und zeigt an, wie
   viele Fotos geladen, übersprungen oder fehlgeschlagen sind.
4. Weiter mit `/lego-eingang`.

## Verhalten im Detail

- **Originalauflösung:** geladen wird mit `=d`. Laut Doku entspricht das dem
  Foto mit allen EXIF-Daten außer den Ortsangaben. Videos lässt die App aus.
- **Keine Duplikate:** Jede Google-Foto-ID merkt sich die App in
  `${DATA_ROOT}/media/google-fotos/importiert.json`. Wählst du ein Foto ein
  zweites Mal aus, lädt sie es nicht noch einmal, auch wenn das erste Exemplar
  längst in `Eingang/verarbeitet` liegt. Soll ein Foto bewusst neu kommen, die
  Zeile mit seiner ID aus der Datei löschen.
- **Dateinamen:** `gfotos_<JJJJMMTT>_<hhmmss>_<Originalname>`. `eingang_prepare`
  gruppiert nach dem Zeitstempel im Namen.
- **Abbruch:** Scheitert ein Download, bleibt die Auswahl offen. **Offene Auswahl
  jetzt laden** holt den Rest, schon geladene Fotos überspringt die App.
- **Dateiendung und HEIC:** Die Endung kommt aus dem Dateityp, den Google
  liefert, nicht aus dem Originalnamen. Antwortet Google nicht mit einem Bild
  (etwa mit einer Fehlerseite), speichert die App nichts und zählt das Foto als
  fehlgeschlagen. Ob Google bei `=d` HEIC liefert, sagt die Doku nicht.
  `eingang_prepare` liest kein HEIC. Kommt trotzdem eines, legt die App die
  Datei ab und meldet sie im Dialog als nicht verarbeitbar. Pixel-Fotos sind
  JPEG.
- **Netzwerkfehler** zu Google zeigt der Dialog als Meldung an. Fotos, die bis
  dahin geladen sind, bleiben liegen.

## Abmelden und Zugriff widerrufen

- In der App reicht ein Neustart des API-Containers, das Token liegt nur im
  Speicher.
- Bei Google: <https://myaccount.google.com/permissions> → `Lego-Arbitrage` →
  Zugriff entfernen.
- Client-Secret erneuern: In der Cloud Console beim Client ein neues Secret
  erzeugen, in `backend/.env` eintragen, das alte löschen, deployen.
