# SpoolDesk

Spulenverwaltung fürs Handy neben der Waage: SpoolDesk verbindet **[Spoolman](https://github.com/Donkie/Spoolman) 0.22.1**
mit der **[FilaMan](https://github.com/ManuelW77/Filaman)-Waage (Firmware 2.0.10)**. Es zeigt live, welche Spule auf der
Waage liegt, vergibt Nummern für Tags und Beutel, schreibt NFC-Tags, legt neue Spulen per KI aus Rechnungen und Fotos an
und protokolliert jede Änderung.

Nachfolger von [tech-kev/spoolman-tools](https://github.com/tech-kev/spoolman-tools) (archiviert).

| Waage | Spulen | Details & Zeitleiste |
|---|---|---|
| ![Waage](screenshots/02-waage.png) | ![Spulen](screenshots/03-spulen.png) | ![Details](screenshots/04-details.png) |
| **Beschriften** | **Tag schreiben** | **KI-Import** |
| ![Beschriften](screenshots/05-beschriften.png) | ![Tag schreiben](screenshots/06-tag-schreiben.png) | ![Import](screenshots/07-import.png) |
| **Verlauf** | **Einstellungen** | **Erster Start** |
| ![Verlauf](screenshots/08-verlauf.png) | ![Einstellungen](screenshots/09-einstellungen.png) | ![Setup](screenshots/01-setup.png) |

## Funktionen

- **Waage (Startseite):** Verbindungsstatus und die aufliegende Spule live (Nummer, Hersteller, Material, Farbe als
  großes Farbfeld, Restgewicht aus Spoolman – wird nach dem Lesen automatisch nachgeladen, sobald FilaMan das Gewicht
  geschickt hat). Aktionen je nach Zustand: *Auspacken*, *Nummer vergeben*, *Tag neu schreiben*, *Archivieren*,
  *Details*. Bei unbekanntem oder leerem Tag: Angebot, ihn für eine Spule zu beschreiben.
- **Spulen:** Liste mit Filter nach Zustand und Suche nach Nummer/Hersteller/Farbe. Pro Spule *Auspacken*,
  *Tag schreiben*, *Nummer ändern*, *Archivieren* (mit Bestätigung) und *Details* mit Zeitleiste aus dem Verlauf.
- **Beschriften:** alle unbeschrifteten Spulen; Spule wählen → nächste freie Nummer wird vorgeschlagen (frei editierbar)
  → *Speichern & Tag schreiben* oder *Nur Nummer speichern* (geht auch ohne Waage). Danach geht es automatisch mit der
  nächsten Spule weiter (Serienmodus). Ist die Nummer schon belegt, zeigt SpoolDesk die Spule an und bietet
  *alte Spule archivieren und Nummer übernehmen* an – nur nach Bestätigung.
- **Import (KI):** Fotos (Etikett/Karton), Screenshots (auch per **Strg+V** einfügbar), PDF-Rechnungen oder Freitext → OpenRouter → bearbeitbare
  Vorschlagsliste (Hersteller, Material, Produktlinie, Farbname, Menge, Gewicht, Preis, Artikelnummer). Zuordnung je
  Position: 1. vorhandenes Filament in Spoolman, 2. SpoolmanDB, 3. neu anlegen. Je Position gibt es einen Schalter
  **Refill / mit Spule** (von der KI vorbelegt, „Nachfüllung“/„ohne Spule“ = Refill; nicht erkennbar → gelb markiert),
  gespeichert im Spool-Extra-Feld `refill` (wird bei Bedarf angelegt). Erst nach Bestätigung werden Spulen
  angelegt (Menge *n* → *n* Spulen, Zustand *Unbeschriftet*), danach *Fertig* oder *Jetzt beschriften*.
- **Verlauf:** jede Änderung an Spulen (Restgewicht, Nummer, verpackt, archiviert, NFC-ID) mit Vorher → Nachher und
  heuristischer Quelle, dazu Waagen-Ereignisse (Tag gelesen, Tag geschrieben ok/fehlgeschlagen, Verbindung weg/da) und
  Spoolman-Verbindung weg/da. Filter nach Nummer, Spool-ID, Quelle, Art und Zeitraum.
- **Inventur** (Mehr → Inventur): alle Spulen wiegen bzw. bestätigen, danach auswerten (Beutelgewicht abziehen,
  Abweichungen prüfen) und erst dann gesammelt in Spoolman übernehmen – siehe [Inventur](#inventur).
- **Einstellungen:** Spoolman-URL und Waagen-IP mit Test-Button, OpenRouter-API-Key und Modell, Telegram-Bot-Token und
  Chat-ID (nur gespeichert, noch ohne Funktion), Passwort ändern, Verlauf löschen, Übernahme von Alt-Daten.
- **Live:** Status von Waage und Spoolman auf jeder Seite (Server-Sent Events). Beide Verbindungen verbinden sich
  selbst neu (Backoff 5 s → max. 60 s, ohne Log-Spam); ein Tipp auf den Status-Punkt verbindet sofort.
- Mobile-first, Dark Mode (umschaltbar), große Touch-Flächen, Bottom-Navigation, Toasts und eigene
  Bestätigungsdialoge statt `alert()`/`confirm()`.

## Statusmodell

Den Spulenzustand speichert ausschließlich Spoolman – SpoolDesk hat keine eigene Spulen-Datenbank.

| Zustand | `extra.verpackt` | `location` | `archived` |
|---|---|---|---|
| Unbeschriftet (gekauft, noch keine Nummer) | `true` | leer | `false` |
| Unbeschriftet – „Tag fehlt“ (Nummer vergeben, noch kein NFC-Tag) | egal | Nummer, `nfc_id` leer | `false` |
| Verpackt | `true` | Nummer | `false` |
| Im Einsatz | `false` | Nummer | `false` |
| Leer | egal | egal | `true` |

- `location` = die handgeschriebene Nummer auf NFC-Tag und Minigrip-Beutel.
- Beschriftet ist eine Spule erst mit **Nummer und NFC-Tag**. Fehlt der Tag (z. B. „Nur Nummer speichern“ ohne Waage),
  bleibt sie „Unbeschriftet – Tag fehlt“ und in der Beschriften-Liste – sie kann nie „Verpackt“ oder „Im Einsatz“ sein.
- Wird eine Nummer von einer alten Spule übernommen (alte Spule archivieren), zeigt der vorhandene Tag noch auf die alte
  Spule. SpoolDesk fragt deshalb sofort „Tag jetzt neu beschreiben?“ und schreibt ihn bei „Ja“ direkt. Liest die Waage
  später trotzdem einen solchen veralteten Tag, bietet die Startseite das Umschreiben für die neue Spule an.
- Das boolesche Spool-Extra-Feld `verpackt` legt SpoolDesk beim Verbinden mit Spoolman automatisch an
  (`POST /api/v1/field/spool/verpackt`), falls es fehlt.
- Spulen ohne `verpackt`-Feld (Altbestand) gelten als nicht verpackt; Spulen ohne gültige Nummer (leer oder z. B.
  „Verpackt“) erscheinen als *Unbeschriftet*.
- **Nächste freie Nummer:** kleinste positive Ganzzahl, die keine nicht-archivierte Spule als `location` hat
  (verpackte Spulen zählen als belegt). Ohne Lücke ergibt das automatisch „höchste Nummer + 1“.
- **Archivieren** setzt `archived=true` und leert `extra.nfc_id`, damit Beutel und Tag sauber wiederverwendet werden
  können. Die Nummer ist danach frei.

## Inventur

Eigenständiger Modus unter **Mehr → Inventur** (`/inventur`). Ablauf: **1. Erfassen → 2. Auswerten → 3. Übernehmen.**
Während des Erfassens korrigiert SpoolDesk nichts – alle Korrekturen passieren gesammelt beim Übernehmen.
Es gibt höchstens eine aktive Inventur; sie übersteht Neuladen, Handy-Standby und Neustarts und wird beim Öffnen von
`/inventur` fortgesetzt.

| Erfassen | Auswerten |
|---|---|
| ![Inventur erfassen](screenshots/10-inventur-erfassen.png) | ![Inventur auswerten](screenshots/11-inventur-auswerten.png) |

**1. Erfassen.** Beim Start wird der Stand aller nicht archivierten Spulen eingefroren (Startgewicht, Verbrauch,
Restgewicht, Leergewicht, `first_used`/`last_used`, Nummer, verpackt). Dann jede Spule auf die Waage legen. Die große
Statuskarte zeigt, was passiert:

| Farbe | Bedeutung |
|---|---|
| grau | warte auf Spule |
| gelb | Tag gelesen, wiegt – liegen lassen |
| grün | Messung angekommen – runternehmen (Ton + Vibration) |
| orange | Tag gelesen, aber nach 15 s keine Messung – nochmal auflegen |
| rot | leerer/unbekannter Tag oder Tag einer archivierten/nicht existierenden Spule (anderer Ton, wird gesammelt) |
| blau | Spule schon erfasst – eine neue Messung überschreibt die alte |

Spulen ohne Messung lassen sich manuell bestätigen (Ziffernfeld „Nummer eintippen“, „Ohne Nummer“ oder direkt in der
Liste „Offen“, die Restgewicht, Hersteller und Spoolman-ID zeigt). Leere bzw. nicht mehr vorhandene Spulen lassen sich
dort auch sofort archivieren (mit Bestätigung, wie überall: NFC-ID wird geleert) – sie fallen dann aus „Offen“ und
werden beim Übernehmen nicht mehr angefasst. Die letzten drei
Erfassungen haben „Rückgängig“. Ton/Vibration sind abschaltbar; der Bildschirm wird per Wake Lock wach gehalten (nur
unter HTTPS möglich – sonst gibt es einen einmaligen Hinweis, die Bildschirmsperre am Handy hochzusetzen).

**2. Auswerten.** Beutelgewicht (Vorschlag: letzter Wert) und Schwelle (Default 20 g) eingeben; alles rechnet live neu.
Je gewogener Spule: *Messung − Beutel* (Default), *Messung ohne Abzug* oder *Wert vor Inventur* (Default für verpackte
Spulen – dort wurde der Karton gewogen). Markiert werden „schwerer als Startgewicht“ und „seit Messung anderweitig
geändert“. Darunter: nur bestätigte Spulen, Probleme (unbekannte Tags, gefundene archivierte Spulen) und fehlende Spulen
(weder gewogen noch bestätigt) mit Checkbox „archivieren“ (Default an), dazu die Summe Restgewicht vorher/nachher.

**3. Übernehmen.** Nach Bestätigung bekommt jede gewogene Spule per PATCH absolute Werte: `initial_weight`,
`first_used`, `last_used` wie vor der Inventur und `used_weight` = Startgewicht − Ergebnis (bzw. der alte Verbrauch bei
„Wert vor Inventur“). Ergebnisse werden auf 0 … Startgewicht begrenzt. Fehlende, angehakte Spulen werden archiviert
(NFC-ID wird geleert). Bestätigte Spulen bleiben unverändert. Fehler werden je Spule gesammelt und lassen sich erneut
versuchen. Am Ende entsteht ein kopierbarer Bericht, der auf `/inventur` einsehbar bleibt; jeder Schritt steht im Verlauf.

**Abbrechen:** wahlweise gewogene Spulen auf den Stand vor der Inventur zurücksetzen (Default) oder ohne Änderungen
verwerfen.

### Warum das Beutelgewicht? – Verhalten von FilaMan und Spoolman

- FilaMan 2.0.10 schickt nach dem Lesen des Tags und stabilem Gewicht **einmal pro Auflegen**
  `PUT /api/v1/spool/{id}/measure` mit dem **Bruttogewicht**. Gewichte laufen nicht über den FilaMan-WebSocket – SpoolDesk
  erkennt eine Messung am Spoolman-Event (Quelle „Waage“, Gewicht oder `last_used` geändert).
- **Reihenfolge:** Die Tag-Meldung (`nfcData`) schickt FilaMan erst ~3 s nach dem Lesen (`vTaskDelay(3000)` in
  `scanRfidTask`), das Gewicht dagegen sofort, sobald es stabil ist. Die Messung kommt bei Spoolman deshalb meist
  **vor** der Tag-Meldung an. SpoolDesk merkt sich solche Gewichtsänderungen 20 s lang und ordnet sie der Waage zu,
  sobald der Tag derselben Spule gemeldet wird – die Karte springt dann direkt auf grün (auch im Verlauf steht die
  Änderung dann mit Quelle „Waage“).
- Spoolman 0.22.1 rechnet Restgewicht = Brutto − Leergewicht (Spule, sonst Filament). Ist Brutto > Startgewicht +
  Leergewicht, setzt Spoolman das Startgewicht neu (`reset_initial_weight`, Verbrauch = 0). `measure` setzt außerdem
  `last_used`/`first_used`.
- Weil die Spulen im Minigrip-Beutel gewogen werden, ist jeder Messwert um das Beutelgewicht zu hoch – und Spoolman
  hat diesen Wert schon gespeichert. Beim Übernehmen setzt SpoolDesk deshalb Startgewicht, Verbrauch und die
  Datumsfelder absolut, sodass die Beutel-Messung und ein evtl. zurückgesetztes Startgewicht korrigiert werden.
- Spoolman erlaubt `null` für `initial_weight`, `first_used` und `last_used` per PATCH (nullable), nicht aber für
  `used_weight`. Da `used_weight` und `initial_weight` direkt gesetzt werden (kein `remaining_weight`), ist die
  Reihenfolge im PATCH egal.

Ohne Waage testen: `python tools/fake_filaman.py sim read <spool-id> --weight <brutto>` (Tag + Messung),
`sim read <id>` (nur Tag → orange), `sim empty` / `sim unknown` (rot).

## Setup

### Docker / Portainer (empfohlen)

```yaml
services:
  spooldesk:
    image: ghcr.io/tech-kev/spooldesk:latest
    container_name: spooldesk
    ports:
      - '8218:5000'
    restart: always
    volumes:
      - '/srv/mergerfs/maindrive/AppData/websites/spoolam-tools/logs:/app/logs'
      - '/srv/mergerfs/maindrive/AppData/websites/spoolam-tools/data:/app/data'
    environment:
      SPOOLMAN_URL: http://192.168.0.198:7912  # optional, nur Startwert
      TZ: Europe/Berlin
```

Dann `http://<host>:8218` öffnen → **Passwort festlegen** → in den Einstellungen Spoolman-URL und Waagen-IP eintragen
und mit *Testen* prüfen.

| Variable | Default | Bedeutung |
|---|---|---|
| `SPOOLMAN_URL` | – | Startwert für die Spoolman-URL, solange in den Einstellungen nichts gespeichert ist |
| `TZ` | `Europe/Berlin` | Zeitzone für Logs |
| `PUID` / `PGID` | `1000` / `1000` | Benutzer, unter dem die App läuft (siehe Entscheidungen); `PUID=0` = als root |
| `DATA_DIR` / `LOG_DIR` | `/app/data` / `/app/logs` | Pfade im Container |

### Lokal entwickeln

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
# Tailwind-Standalone-CLI (v4) herunterladen und CSS bauen
curl -fsSL -o tailwindcss https://github.com/tailwindlabs/tailwindcss/releases/download/v4.3.5/tailwindcss-linux-x64 && chmod +x tailwindcss
./tailwindcss -i app/static/css/input.css -o app/static/css/app.css --minify
DATA_DIR=.devdata LOG_DIR=.devdata/logs SPOOLMAN_URL=http://127.0.0.1:7912 .venv/bin/uvicorn app.main:app --port 5055
.venv/bin/python -m pytest -q
```

Ohne Hardware testen: `tools/fake_filaman.py` simuliert die Waage (WebSocket-Protokoll wie Firmware 2.0.10, schreibt
`nfc_id` und Gewicht per HTTP nach Spoolman). In SpoolDesk als Waagen-IP `127.0.0.1:8765` eintragen.

## Einstellungen

Alle Einstellungen liegen in SQLite (`/app/data/spooldesk.db`) und werden über die UI gepflegt.

- **Spoolman-URL** (z. B. `http://192.168.0.198:7912`) mit Test-Button (zeigt die Version; gewarnt wird bei ≠ 0.22.1).
- **Waagen-IP** mit Test-Button (Heartbeat). Bitte die **IP statt `filaman.local`** eintragen – mDNS funktioniert im
  Container meist nicht. Am besten im Router eine feste IP für die Waage vergeben.
- **OpenRouter-API-Key + Modell** (Default `google/gemini-2.5-flash`, frei änderbar; das Modell muss Bilder und PDFs
  verarbeiten können).
- **Telegram Bot-Token + Chat-ID:** werden nur gespeichert, es gibt noch keine Funktion dazu.
- **Secrets** (API-Key, Bot-Token) werden nie an den Browser zurückgegeben – nur „gesetzt ●●●●“ mit *Ersetzen*/*Löschen*.
- **Passwort ändern** (meldet alle anderen Geräte ab), **Verlauf löschen** (mit Bestätigung).
- **Alt-Daten übernehmen:** erscheint, wenn aktive Spulen den Ort „Verpackt“ haben (alte Konvention). Übernehmen setzt
  `verpackt=true` und leert den Ort, sodass die Spulen unter *Beschriften* auftauchen.

## Deployment

1. Push auf `main` → GitHub Actions führt die Tests aus und baut das Image (`linux/amd64`) nach
   `ghcr.io/tech-kev/spooldesk:latest` und `ghcr.io/tech-kev/spooldesk:<commit-sha>`.
2. In Portainer läuft der Stack **spooldesk** mit der `docker-compose.yaml` aus diesem Repo (Port 8218).
3. Update: nach dem Image-Build den Stack in Portainer mit „Re-pull image and redeploy“ aktualisieren.

Persistente Daten: `data/` (SQLite: Einstellungen, Sessions, Verlauf, letzter Spulenstand) und `logs/`
(rotierende `spooldesk.log`, 5 × 5 MB).

## Entscheidungen

- **Python 3.13 + FastAPI, ohne ORM:** `aiosqlite` mit vier kleinen Tabellen (`settings`, `sessions`, `history`,
  `spool_snapshot`) ist schlanker als SQLAlchemy/SQLModel und reicht völlig.
- **Extra-Felder immer zusammenführen:** Im Code von Spoolman v0.22.1 (`database/spool.py: update`) ersetzt ein PATCH mit
  `extra` – anders als die API-Doku behauptet – nur die übergebenen Keys (am echten 0.22.1 nachgeprüft). SpoolDesk liest
  trotzdem immer zuerst die Spule, führt `extra` zusammen und schreibt das komplette Dict. Das ist in beiden Fällen
  korrekt und auch gegen andere Clients/Versionen robust. Extra-Keys, die in Spoolman nicht als Feld registriert sind,
  werden nicht mitgeschickt (Spoolman würde sonst mit 400 ablehnen).
- **Nach dem Tag-Schreiben:** SpoolDesk wartet auf FilaMans `nfc_id`-PATCH (über den Spoolman-WebSocket, sonst per
  Polling) und stellt danach alle vorher vorhandenen Extra-Felder (u. a. `verpackt`, `refill`) wieder her. Hängt die
  neue UID noch an einer anderen Spule (Tag ohne Archivieren wiederverwendet), wird sie dort geleert.
- **FilaMan-Eigenheit:** Die Firmware schickt bei *jedem* neuen WebSocket-Client `{"type":"writeNfcTag","success":1}`
  an alle (`sendWriteResult(client, 3)` in `website.cpp`). Ein `success:1` zählt deshalb nur, wenn im selben
  Schreibvorgang vorher `nfcData.info = "Tag erfolgreich geschrieben"` kam. Ein Auftrag gilt als angenommen, wenn
  `"Schreibe Tag..."` eintrifft; kommt das nicht binnen 5 s, ist die Waage beschäftigt („NFC busy!“ steht nur auf dem
  Display) → klare Fehlermeldung. Die Firmware sucht 20 × 400 ms nach einem Tag (Countdown in der UI) und meldet den
  Erfolg erst, wenn der Tag wieder entfernt wurde – die UI sagt deshalb „Tag von der Waage nehmen“.
- **Waagen-Test nutzt die bestehende Verbindung**, wenn dieselbe IP schon online ist, damit FilaMan nicht unnötig sein
  Verbindungs-Artefakt verschickt. Heartbeat alle 10 s, Verbindung gilt nach 25 s ohne Nachricht als tot.
- **Quellen-Heuristik im Verlauf:** *Tool* = SpoolDesk hat die Spule in den letzten 10 s selbst geändert (Anlegen wird
  über einen „Anlage läuft“-Marker erkannt, weil Spoolman das `added`-Event vor der HTTP-Antwort schickt); *Waage* =
  dieselbe `sm_id` wurde in den letzten 30 s per `nfcData` gelesen bzw. FilaMan setzt gerade beim Schreiben die
  `nfc_id`; sonst *Andere*. Der „Vorher“-Stand je Spule wird in SQLite gehalten; nach einer Verbindungsunterbrechung
  gleicht SpoolDesk ab und vermerkt verpasste Änderungen als *Andere* („während Verbindungsunterbrechung“).
- **KI-Import:** OpenRouter mit `response_format: json_schema` (strict), Antwort mit Pydantic validiert, bei ungültiger
  Antwort genau ein zweiter Versuch mit Fehlermeldung. Farb-Hex kommt nie aus dem Foto, sondern aus Spoolman bzw.
  SpoolmanDB; neue Filamente ohne DB-Treffer bleiben ohne Farbe. Gibt es eine Produktlinie (Matte, Silk+, HF …), zählt
  der reine Farbname nur abgewertet, damit „Silk+ Gold“ nicht beim Basic-„Gold“ landet. **Artikelnummer zuerst:** Stimmen
  Hersteller und Artikelnummer überein, gewinnt dieses Filament vor jedem Namensvergleich. Fehlt am Filament noch eine
  Nummer, trägt der Import sie beim Anlegen nach (eine vorhandene wird nie überschrieben). **Englische Farbnamen:**
  Die KI liefert zusätzlich den offiziellen englischen Herstellernamen (z. B. Bambu 10101 → „Black“); bei Bambu Lab
  übersetzt eine Wortliste deutsche Farben als Rückfallebene („Jade-Weiß“ → „Jade White“). Für Bambu wird der
  englische Name angezeigt und für neue Filamente verwendet, der Name aus der Rechnung steht darunter; andere Hersteller
  behalten ihre Namen. **Preis pro Spule:** Die KI liefert
  Einzelpreis, Zeilenbetrag und einen Bestellrabatt ohne Zeilenbezug; SpoolDesk rechnet selbst: Zeilenbetrag ÷ Menge
  hat Vorrang (enthält Zeilenrabatte), ein als Einzelpreis eingetragener Zeilenbetrag wird erkannt und geteilt, ein
  Bestellrabatt (z. B. Gutschein) wird anteilig nach Positionswert verteilt. Die UI zeigt „3 × 12,37 € = 37,11 €“ und
  wie der Preis zustande kam. SpoolmanDB-Treffer, die in
  Spoolman schon als Filament existieren (`external_id`), werden wiederverwendet – keine Duplikate, auch nicht innerhalb
  eines Imports. Beim Anlegen eines Filaments aus SpoolmanDB wird das Leergewicht vom Hersteller (Vendor) übernommen,
  sonst aus der DB; an der Spule selbst wird kein Leergewicht gesetzt (Spoolman erbt es vom Filament).
- **Alt-Daten:** Im bestehenden Spoolman hatten 17 Spulen den Ort „Verpackt“. SpoolDesk ändert nichts automatisch,
  sondern bietet in den Einstellungen eine bestätigte Übernahme an.
- **Login:** ein Benutzer, Argon2-Hash, serverseitige Sessions (nur SHA-256 des Tokens in der DB), Cookie
  `HttpOnly`, `SameSite=Strict`, 400 Tage gültig (Browser-Maximum). `Secure` ist aus, weil im LAN per HTTP
  zugegriffen wird. Alle Seiten und API-Routen außer Login/Setup/Static/`/healthz` sind geschützt.
- **Container-Rechte:** Der Entrypoint startet als root, legt `/app/data` und `/app/logs` an, `chown`t sie auf
  `PUID:PGID` (Default 1000:1000) und startet die App dann per `setpriv` ohne Root-Rechte. Lässt sich der Ordner nicht
  übernehmen (z. B. Dateisystem ohne chown), läuft die App mit Warnung als root weiter – die gemounteten Host-Ordner
  sind damit in jedem Fall beschreibbar.
- **Frontend:** Jinja2 + Alpine.js (lokal unter `app/static/vendor`) + Tailwind CSS v4, kompiliert mit der
  Standalone-CLI im Docker-Build. Kein Node zur Laufzeit, keine CDNs.
- **Inventur als eigener Modus:** eigene Seite, eigene Tabellen (`inventory`, `inventory_item`, `inventory_event`),
  Rechenlogik als reine Funktionen in `app/inventory.py`, Zustand im `InventoryService`. Eine Messung wird am
  Spoolman-Event erkannt (Hook im Watcher, Quelle „Waage“); zusätzlich zu Gewichtsänderungen zählt eine Änderung von
  `last_used`, damit auch ein erneutes Auflegen mit exakt gleichem Gewicht erkannt wird. Während Übernehmen/Abbrechen
  ignoriert der Hook die eigenen PATCHes.
- **SQLite mit `synchronous=NORMAL` (WAL):** Auf der Test-VM kostete jeder Commit mit `fsync` ~0,9 s – beim Übernehmen
  einer Inventur mit vielen Spulen wären das Minuten gewesen. Im WAL-Modus ist NORMAL sicher gegen Korruption; bei einem
  Stromausfall können höchstens die letzten Sekunden fehlen.
- **Uvicorn mit `--timeout-graceful-shutdown 3`:** offene SSE-Verbindungen würden das Herunterfahren sonst blockieren.

## Tests

```bash
.venv/bin/python -m pytest -q
```

Abgedeckt: Zusammenführen der Extra-Felder (Merge- und Replace-Verhalten), Nächste-freie-Nummer-Logik und Konflikte,
Schreib-Flow inkl. Wiederherstellen von `verpackt` nach `writeNfcTag success` (gegen einen Fake-FilaMan-WebSocket-
Server, inkl. Busy, kein Tag, Verbindungs-Artefakt, doppelte UID), History-Diff und Quellen-Zuordnung, Reconnect von
Waage und Spoolman (echte WebSocket-Server), Login/Setup/Schutz der Routen, Secrets, KI-Import (Zuordnung, Retry,
keine doppelten Filamente), Inventur (alle drei Optionen inkl. Clamp und `reset_initial_weight`, Messungen nur von der
Waage und nur während aktiver Inventur, letzte Messung zählt, Rückgängig, manuelles Bestätigen, Fortsetzen nach
Neustart, PATCH-Payloads beim Übernehmen, Archivieren fehlender, Abbrechen mit/ohne Zurücksetzen, „anderweitig
geändert“, Fehler sammeln und erneut versuchen).
