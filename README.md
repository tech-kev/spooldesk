# SpoolDesk

Spulenverwaltung fürs Handy neben der Waage: SpoolDesk verbindet **[Spoolman](https://github.com/Donkie/Spoolman) 0.22.1**
mit der Filamentwaage – entweder mit der eigenen Firmware
**[spooldesk-scale](https://github.com/tech-kev/spooldesk-scale)** ([mehr dazu](#spooldesk-waage)) oder mit
**[FilaMan](https://github.com/ManuelW77/Filaman) 2.0.10**. Es zeigt live, welche Spule auf der
Waage liegt, vergibt Nummern für Tags und Beutel, verwaltet wiederverwendbare Leerspulen für Refills, ordnet NFC-Tags zu,
legt neue Spulen per KI aus Rechnungen und Fotos an, fragt per Telegram nach, wenn eine Spule beim Wiegen fast leer ist
oder eine als verpackt markierte Spule gewogen wurde, zeigt den Bestand je Sorte, meldet Nachkäufe für das
Stammsortiment und protokolliert jede Änderung.

| Waage | Spulen | Details & Zeitleiste |
|---|---|---|
| ![Waage](screenshots/02-waage.png) | ![Spulen](screenshots/03-spulen.png) | ![Details](screenshots/04-details.png) |
| **Beschriften** | **Tag zuordnen** | **KI-Import** |
| ![Beschriften](screenshots/05-beschriften.png) | ![Tag schreiben](screenshots/06-tag-schreiben.png) | ![Import](screenshots/07-import.png) |
| **Verlauf** | **Einstellungen** | **Erster Start** |
| ![Verlauf](screenshots/08-verlauf.png) | ![Einstellungen](screenshots/09-einstellungen.png) | ![Setup](screenshots/01-setup.png) |
| **Leerspulen** | **Waage: Leerspule + Refill** | **Archivieren mit zwei Wegen** |
| ![Leerspulen](screenshots/12-leerspulen.png) | ![Waage Leerspule](screenshots/13-waage-leerspule.png) | ![Archivieren](screenshots/14-archivieren.png) |
| **Leerspule anlegen** | **Telegram** | **Bestand** |
| ![Leerspule anlegen](screenshots/15-leerspule-anlegen.png) | ![Telegram](screenshots/16-telegram.png) | ![Bestand](screenshots/17-bestand.png) |
| **Sorte (Detail)** | **Bestellung** | **Waage: Bestand der Sorte** |
| ![Sorte](screenshots/19-sorte.png) | ![Bestellung](screenshots/20-bestellung.png) | ![Waage Bestand](screenshots/21-waage-bestand.png) |
| **Spulen: Filterleiste** | **Einstellungen: Nachkauf** | **Login mit Authentik** |
| ![Spulen-Filter](screenshots/22-spulen-filter.png) | ![Einstellungen Nachkauf](screenshots/24-einstellungen-nachkauf.png) | ![Login mit Authentik](screenshots/25-login-authentik.png) |

**Bestand am Desktop (Tabelle):**

![Bestand Desktop](screenshots/23-bestand-desktop.png)

## Funktionen

- **Waage (Startseite):** Verbindungsstatus und die aufliegende Spule live (Nummer, Hersteller, Material, Farbe als
  großes Farbfeld, Restgewicht aus Spoolman – wird nach dem Lesen automatisch nachgeladen, sobald FilaMan das Gewicht
  geschickt hat). Aktionen je nach Zustand: *Auspacken*, *Nummer vergeben*, *Anderer Tag*, *Archivieren*,
  *Details*, dazu eine Zeile „Bestand Jade White: 1.870 g (1,9 Spulen)“ (rot mit „unter Mindestbestand“, gelb mit
  „bestellt“ – farbig nur bei Sorten im Stammsortiment). Bei unbekanntem oder leerem Tag: Angebot, ihn einer Spule zuzuordnen oder ein *Refill auf eine
  Leerspule* zu setzen (Nummer eintippen). Liegt eine **freie Leerspule** auf, fragt die Startseite „welches Refill kommt
  drauf?“ – siehe [Leerspulen](#leerspulen). Ist die Waage verbunden, setzt *Tarieren* sie auf 0 g (FilaMan-Befehl
  `{"type":"scale","payload":"tare"}`, landet im Verlauf). Liegt dabei noch ein Tag auf, fragt SpoolDesk vorher nach.
  Hängt die Waage an einer Steckdose in Home Assistant, lässt sie sich hier ein- und ausschalten – siehe
  [Steckdose der Waage](#steckdose-der-waage-home-assistant).
- **Spulen:** Liste mit Filter nach Zustand (*Alle aktiven*, *Unbeschriftet*, *Verpackt*, *Im Einsatz*, *Leerspulen*;
  archivierte leere Spulen werden nicht angezeigt – sie bleiben in Spoolman und im Verlauf) und Suche nach
  Nummer/Hersteller/Farbe, dazu die
  gemeinsame Filterleiste (Hersteller, Material, alle Spool-Extrafelder) und je Spule „→ Bestand dieser Sorte“. Pro Spule
  *Auspacken*, *Tag zuordnen*, *Nummer ändern*, *Archivieren* (zwei Wege, siehe unten) und *Details* mit Zeitleiste aus
  dem Verlauf. Oben steht die nächste freie Nummer und „Leerspulen frei: Standard 4, 12 · ABS/ASA 17“.
- **Beschriften:** alle unbeschrifteten Spulen (Filter *Alle* / *Ohne Refills* / *Nur Refills*, wird im Browser gemerkt); Spule wählen → Nummer wird vorgeschlagen (frei editierbar; bei
  Refills bleibt das Feld leer: die Nummer der Leerspule wird abgetippt, damit eine verwechselte Spule auffällt) → *Speichern & Tag zuordnen* oder *Nur Nummer speichern*
  (geht auch ohne Waage). Danach geht es automatisch mit der nächsten Spule weiter (Serienmodus). Ist die Nummer schon
  belegt, zeigt SpoolDesk die Spule an und bietet *alte Spule archivieren und Nummer übernehmen* an – nur nach
  Bestätigung. Button *Leerspule anlegen* für leer gekaufte Spulen.
- **Leerspule anlegen** (Mehr → Leerspule anlegen): leer gekaufte Spule mit Typ, Nummer und Tag erfassen, Serienmodus.
- **Import (KI):** Fotos (Etikett/Karton), Screenshots (auch per **Strg+V** einfügbar), PDF-Rechnungen oder Freitext → OpenRouter → bearbeitbare
  Vorschlagsliste (Hersteller, Material, Produktlinie, Farbname, Menge, Gewicht, Preis, Artikelnummer). Zuordnung je
  Position: 1. vorhandenes Filament in Spoolman, 2. SpoolmanDB, 3. neu anlegen. Je Position gibt es einen Schalter
  **Refill / mit Spule** (von der KI vorbelegt, „Nachfüllung“/„ohne Spule“ = Refill; nicht erkennbar → gelb markiert),
  gespeichert im Spool-Extra-Feld `refill` (wird bei Bedarf angelegt). Erst nach Bestätigung werden Spulen
  angelegt (Menge *n* → *n* Spulen, Zustand *Unbeschriftet*), danach *Fertig* oder *Jetzt beschriften*.
- **Verlauf:** jede Änderung an Spulen (Restgewicht, Nummer, verpackt, archiviert, NFC-ID) mit Vorher → Nachher und
  heuristischer Quelle, dazu Waagen-Ereignisse (Tag gelesen, Tag geschrieben ok/fehlgeschlagen, Verbindung weg/da),
  Spoolman-Verbindung weg/da sowie Bestand (Stammsortiment an/aus, Mindestbestand geändert), Nachkauf (gemeldet,
  bestellt, zurückgenommen, erledigt) und Auspack-Frage (gestellt/beantwortet). Filter nach Nummer, Spool-ID, Quelle,
  Art und Zeitraum.
- **Bestand** (Bottom-Nav): Bestand je Sorte mit Aufteilung offen/verpackt/unbeschriftet, „wo liegt was“ als
  Chips, Mindestbestand und Status; Detailseite je Sorte mit Stammsortiment, Mindestbestand und allen
  Filament-Extrafeldern – siehe [Bestand & Nachkauf](#bestand--nachkauf).
- **Bestellung** (Mehr → Bestellung, Zähler-Badge): knappe Sorten nach Fehlmenge mit Bestellvorschlag, Artikelnummer
  zum Kopieren und *Bestellt* / *Bestellung zurücknehmen*.
- **Inventur** (Mehr → Inventur): alle Spulen wiegen bzw. bestätigen, danach auswerten (Beutelgewicht abziehen,
  Abweichungen prüfen) und erst dann gesammelt in Spoolman übernehmen – siehe [Inventur](#inventur).
- **Telegram:** liegt eine Spule beim Wiegen unter der Schwelle (Standard 10 g), fragt ein Bot „Komplett leer?“ mit den
  Antworten *Leer – Leerspule behalten*, *Leer – Spule weg* und *Noch nicht leer* – siehe [Telegram](#telegram).
  Dazu Nachkauf-Meldungen (*Bestellt* / *Später* / *Nicht mehr nachkaufen*) und die
  [Auspack-Frage](#auspack-frage) für gewogene, noch als verpackt markierte Spulen.
- **Einstellungen:** Spoolman-URL und Waagen-IP mit Test-Button, OpenRouter-API-Key und Modell, Standard-Mindestbestand,
  Telegram (Schalter, Nachkauf-Meldungen, Auspack-Frage, Bot-Token, Chat-ID, Schwelle, Testnachricht, Status),
  Passwort ändern, Verlauf löschen, Übernahme von Alt-Daten.
- **Live:** Status von Waage und Spoolman auf jeder Seite, Bestand/Bestellung und Zähler-Badge (Server-Sent Events). Beide Verbindungen verbinden sich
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
| Leerspule (frei) | egal | Nummer | `true`, dazu `extra.leerspule = true` und die Nummer hat keine aktive Spule |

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
- Weitere Spool-Extra-Felder, die SpoolDesk bei Bedarf anlegt: `refill` (boolean, Refill ohne Spule bzw. mit Spule),
  `leerspule` (boolean) und `spulentyp` (Text, `standard` oder `abs_asa`).
- **Spulentyp:** `abs_asa`, wenn das Material (Großschreibung, ohne Leerzeichen am Rand) mit „ABS“ oder „ASA“ beginnt
  (ABS-GF, ASA Aero …), sonst `standard`. Fehlt `spulentyp` an einer Leerspule, wird er aus dem Material abgeleitet.
- **Filament-Extra-Felder** (beim Verbinden angelegt, falls sie fehlen; Verlaufseintrag wie bei `verpackt`):
  `stammsortiment` (boolean; fehlt/`false` = nicht im Stammsortiment, wird nie automatisch gesetzt) und
  `mindestbestand_g` (float, Einheit g, immer in Gramm; leer = Standard-Mindestbestand aus den Einstellungen). Alle
  anderen Filament-Felder (Name, Hersteller, Material, Farbe, `weight`, `spool_weight`, Preis, Artikelnummer …) pflegt
  Spoolman; SpoolDesk zeigt sie nur an.
- **Freie Leerspule:** archivierte Spule mit `leerspule=true` und gültiger Nummer, wenn keine nicht-archivierte Spule
  diese Nummer hat. Haben mehrere archivierte Spulen dieselbe Nummer und `leerspule=true`, zählt die mit der höchsten ID
  (Typ und Herkunft kommen von ihr). Die UI zeigt sie als „Leerspule“ (der interne Zustand bleibt „Leer“).

### Nummernvergabe

- **Nächste normale Nummer:** kleinste positive Ganzzahl, die weder eine nicht-archivierte Spule noch eine freie
  Leerspule hat (verpackte Spulen zählen als belegt, archivierte ohne Leerspulen-Flag nicht). Ohne Lücke ergibt das
  automatisch „höchste Nummer + 1“.
- **Vorschlag je Spule** (`GET /api/next-number?spool_id=…`):
  - *Refill* (`refill=true`): kleinste freie Leerspule mit passendem Spulentyp. Gibt es keine, kommt die nächste normale
    Nummer mit dem Hinweis „Keine freie Leerspule (Typ X) – Nummer N ist neu“. Die UI trägt bei Refills nichts vor,
    sondern zeigt nach der Eingabe an, ob die Nummer eine freie Leerspule ist.
  - *Mit Spule* (`refill=false`): nächste normale Nummer – nie eine Leerspule.
  - *Unbekannt* (Altbestand ohne `refill`): die UI fragt vorher „Refill oder mit Spule?“ und schreibt das Feld.
- **Prüfung beim Speichern:** Ist die Nummer eine freie Leerspule und die Spule kein Refill oder vom falschen Typ, lehnt
  SpoolDesk mit 409 ab („Nr. 12 ist eine ABS/ASA-Leerspule, nur für ABS/ASA-Refills“). Bewusste Ausnahme:
  *Leerspule auflösen & Nummer übernehmen* (Bestätigungsdialog, `dissolve_empty_reel=true`).
- Bekommt eine Spule die Nummer einer freien Leerspule, setzt SpoolDesk `leerspule=false` an allen archivierten Spulen
  mit dieser Nummer und fragt danach „Tag jetzt neu beschreiben?“ (der Tag zeigt noch auf die alte Spule).
- Die Übernahme der Nummer einer **aktiven** Spule (*alte Spule archivieren und Nummer übernehmen*) bleibt ein normales
  Archivieren ohne Leerspulen-Flag.

### Archivieren mit zwei Wegen

Überall, wo archiviert wird (Spulenliste, Details, Waage, Inventur-Liste „Offen“), fragt SpoolDesk:

- **Leer – Leerspule behalten** (Standard): `archived=true`, `leerspule=true`, `spulentyp` aus dem Material, die
  Nummer (`location`) bleibt, `nfc_id` wird geleert. Die Nummer ist danach nur noch für ein passendes Refill vergebbar.
  Ohne gültige Nummer gibt es diese Option nicht.
- **Spule weg – Nummer wird frei:** wie bisher; `leerspule=false`, falls gesetzt.

Beim Übernehmen einer Inventur werden fehlende Spulen immer mit „Spule weg“ archiviert. API:
`POST /api/spools/{id}/archive` mit `{"confirm": true, "keep_reel": true|false}`.

## Leerspulen

Fast alle Spulen sind Bambu-Refills. Wird eine Spule leer, bleibt die Plastikspule mit NFC-Tag, Beutel und Nummer übrig –
diese Nummer darf nur noch für ein Refill vergeben werden, das auf genau diese Spule kommt. ABS/ASA-Leerspulen nur für
ABS/ASA-Refills.

- **Übersicht:** Spulen → Filter *Leerspulen* zeigt Nummer, Typ, seit wann (Archivierdatum aus dem Verlauf, sonst leer)
  und Herkunft („leer gekauft“ oder das bisherige Filament). *Leerspule auflösen* (z. B. kaputt oder verschenkt) setzt
  nach Bestätigung `leerspule=false`, die Nummer ist dann frei.
- **Leer gekaufte Spulen anlegen** (Mehr → *Leerspule anlegen* oder Button auf *Beschriften*): Spulentyp wählen →
  vorgeschlagene Nummer (nächste normale) prüfen → *Speichern & Tag zuordnen* oder *Nur Nummer speichern* → *Noch eine
  Leerspule* (gleicher Typ) oder *Fertig*. Nummern aktiver Spulen und freier Leerspulen werden abgelehnt.
  Technik: Spoolman verlangt eine `filament_id`, deshalb legt SpoolDesk einmalig das Platzhalter-Filament
  „Leerspule (SpoolDesk)“ an (Dichte 1,24, Durchmesser 1,75, ohne Hersteller, Material und Farbe) und merkt sich seine
  ID (`leerspule_filament_id`); fehlt es in Spoolman, wird es neu angelegt. Die Spule entsteht per `POST /spool` direkt
  archiviert (`location`=Nummer, `initial_weight=0`, `leerspule=true`, `spulentyp`). Der Tag wird wie gewohnt über die
  Waage geschrieben (FilaMan-Payload mit leerem Material/Hersteller und Farbe `FFFFFF`). Das Platzhalter-Filament taucht
  im KI-Import nie als Treffer auf und zählt nicht in den Spulen-Statistiken.
- **Waage: Leerspule mit Refill auflegen.** Liest die Waage den Tag einer freien Leerspule, zeigt die Startseite
  „Leerspule #N (Typ) – welches Refill kommt drauf?“. Zur Auswahl stehen nur unbeschriftete Refills mit passendem
  Spulentyp (sonst ein klarer Hinweis). Nach der Bestätigung bekommt das Refill die Nummer N (`leerspule=false` an der
  alten Spule) und der Tag wird sofort für das Refill neu geschrieben. Hängt dieselbe UID noch an der alten Spule, wird
  sie dort geleert.
- **Leerer/unbekannter Tag:** zusätzlich *Refill auf Leerspule (Nummer eintippen)* – freie Leerspule per Nummer oder
  Antippen wählen, dann wie oben.
- **Inventur:** Der Tag einer freien Leerspule ist kein Problem: neutral „Leerspule #N – nicht Teil der Inventur“
  (blaue Karte), nicht unter „Probleme“.

## Bestand & Nachkauf

**Begriffe**

- **Sorte** = Spoolman-Filament. Das Platzhalter-Filament „Leerspule (SpoolDesk)“ ist überall ausgeblendet.
- **Bestand** = Summe `remaining_weight` aller **nicht archivierten** Spulen der Sorte – mehrere offene, verpackte und
  unbeschriftete eingeschlossen. Archivierte Spulen und Leerspulen zählen nicht. Fehlendes Restgewicht zählt als 0 g
  und wird markiert (⚠).
- **Spulengewicht** für Umrechnungen = Filament-Feld `weight` (Nettogewicht einer vollen Spule). Anzeige
  „1,9 Spulen“ = Gramm / `weight`, eine Nachkommastelle. Ohne `weight` (leer/0) nur Gramm.
- **Mindestbestand** = `mindestbestand_g`; leer = *Standard-Mindestbestand* (Einstellungen, in Spulen, Default 1)
  × `weight` (ohne `weight`: 1.000 g pro Spule). Angezeigt immer als „1,5 Spulen (1.500 g)“.
- **Knapp** = `stammsortiment=true` und Bestand < Mindestbestand.
- **Bestellvorschlag** = kleinste ganze Anzahl Spulen, mit der der Bestand wieder ≥ Mindestbestand ist:
  `ceil((Mindestbestand − Bestand) / weight)`, mindestens 1 (z. B. `weight` 1.000 g, Mindestbestand 1.500 g, Bestand
  230 g → 2 Spulen). Ohne `weight` nur die Fehlmenge in g („1.270 g nachkaufen“).

**Seiten**

- **Bestand** (`/bestand`): am Handy Karten, ab Desktop-Breite eine Tabelle. Je Sorte Farbfeld (auch mehrfarbig),
  Hersteller, Material, Name, Artikelnummer, Bestand in g und Spulen, Aufteilung offen/verpackt/unbeschriftet (Anzahl
  und Gramm), Mindestbestand, Status (*ok*, *knapp*, *bestellt*, *nicht im Stammsortiment*) und jede Spule als Chip
  („#11 · 230 g · offen“, „#49 · verpackt“, „ohne Nr. · 1.000 g · unbeschriftet“) – Tipp öffnet die Spulendetails.
  Suche (Name, Hersteller, Material, Farbe, Artikelnummer), Sortierung (Name, Bestand, Fehlmenge) und Filter: Status,
  Stammsortiment ja/nein, „auch ohne Bestand“ (Sorten im Stammsortiment sind immer sichtbar, ohne Spulen mit 0 g in
  Rot) sowie die gemeinsame Filterleiste. Filter, Sortierung und Suche merkt sich der Browser.
- **Filterleiste** (Bestand und Spulen, eine Komponente): Hersteller, Material und dynamische Filter für **alle**
  Extrafelder aus `GET /field/filament` bzw. `GET /field/spool` – neue Felder in Spoolman erscheinen ohne
  Codeänderung. Je Feldtyp: boolean → egal/ja/nein (fehlend = nein), choice → Mehrfachauswahl, integer/float →
  von/bis, integer_range/float_range → von/bis (passt, wenn sich die Bereiche überschneiden), text → enthält,
  datetime → von/bis (Datum). `stammsortiment`/`mindestbestand_g` haben eigene Filter.
- **Sorte** (`/bestand/{filament_id}`): Schalter Stammsortiment, Mindestbestand mit Umschalter Spulen/g (leer =
  Standard, als solcher gekennzeichnet), alle Filament-Extrafelder mit passendem Eingabefeld je Typ, Kernfelder nur
  lesbar mit Link *in Spoolman öffnen* (`<Spoolman-URL>/filament/show/{id}`), alle aktiven Spulen, Verlauf der Sorte,
  bei knapp/bestellt *Bestellt* bzw. *Bestellung zurücknehmen*.
- **Bestellung** (Mehr → Bestellung): alle knappen Sorten nach Fehlmenge, darunter „bestellt“. Oben die Zahl der
  Sorten, die Summe der vorgeschlagenen Spulen und – falls am Filament ein Preis steht – eine geschätzte Summe
  (Vorschlag × Preis pro Spule). Artikelnummer mit Kopier-Button (funktioniert auch unter HTTP). Der rote Zähler steht
  am Mehr-Button und im Menü.

**Nachkauf-Status** (Tabelle `reorder`: `filament_id`, `status` ok/low/ordered, `notified_at`, `ordered_at`,
`telegram_token` + Nachricht, `snoozed`, `updated`)

- Neu berechnet bei: Waagen-Messung (Hook, Quelle „Waage“), Archivieren/Dearchivieren, Spule angelegt/gelöscht,
  Filament-Wechsel einer Spule, Änderung von Stammsortiment/Mindestbestand (in SpoolDesk oder in der Spoolman-UI) und
  beim Verbinden mit Spoolman (dann **nur Status, keine Meldung**). Der Bestand selbst kommt immer live aus Spoolman.
- **ok → low:** Telegram-Meldung (wenn aktiv), sonst nur Verlaufseintrag „Unter Mindestbestand“.
- **low/ordered → ok** (Bestand wieder ≥ Mindestbestand oder nicht mehr im Stammsortiment): offene Meldung wird zu
  „✓ Erledigt – Bestand wieder 1.520 g (1,5 Spulen).“ bearbeitet, Buttons weg.
- **ordered:** keine weiteren Meldungen. Sobald eine neue Spule dieser Sorte angelegt wird (Import oder anders): reicht
  es nicht → wieder *low* und neu melden (mit aktuellen Zahlen), sonst *ok*.
- **Später:** bleibt *low*; beim nächsten Wiegen einer Spule dieser Sorte neu melden (eine noch offene alte Meldung
  wird „ersetzt durch neue Meldung“). Eine Sorte, die beim Start still auf *low* gesetzt wurde, wird ebenfalls beim
  nächsten Wiegen gemeldet.
- **Inventur:** solange eine Inventur läuft, keine Meldungen und keine Statuswechsel; nach Übernehmen/Abbrechen wird
  einmal alles neu berechnet.

API: `GET /api/stock`, `GET /api/stock/{filament_id}` (`?brief=1` für die Startseite),
`PATCH /api/filaments/{id}/settings` (`stammsortiment`, `mindestbestand_g` – `null` = Standard –, `extras`),
`GET /api/reorder`, `POST /api/reorder/{filament_id}/ordered`, `POST /api/reorder/{filament_id}/reopen`,
`GET /api/fields/{spool|filament}`. Alle geschützt wie die übrigen API-Routen.

## Auspack-Frage

Verpackte Spulen werden nie im Karton gewogen – jede Waagen-Messung an einer Spule mit `verpackt=true` heißt also:
Sie liegt ausgepackt auf der Waage. SpoolDesk fragt dann per Telegram:
„Spule #49 · Bambu PLA Basic Jade White ist als verpackt markiert, gewogen: 985 g (vorher 1.000 g). Ausgepackt?“ mit
*Ja, ausgepackt* | *Nein*.

- **Auslöser:** Waagen-Messung (Restgewicht **oder** `last_used` geändert, Quelle „Waage“, auch nachträglich über die
  Tag-Meldung zugeordnet) an einer nicht archivierten Spule mit `verpackt=true`. Die Richtung ist egal (siehe
  Entscheidungen). Nicht während einer Inventur (dort wird bewusst im Karton gewogen) und nur, wenn Telegram aktiv
  und *Auspack-Frage* eingeschaltet ist.
- **Ja:** `verpackt=false` (Extras zusammengeführt, alle anderen bleiben), Nachricht „✓ #49 als ausgepackt markiert“,
  danach die normale Leer-Prüfung für diese Spule (unter der Schwelle → Leer-Frage wie gewohnt).
- **Nein:** nichts ändern, Frage schließen; bei der nächsten Messung wird wieder gefragt.
- Pro Spule höchstens eine offene Auspack-Frage; eine neue Messung ersetzt sie („ersetzt durch neue Messung“).
- Beim Antippen wird geprüft: Spule existiert, nicht archiviert, noch verpackt – sonst z. B. „bereits ausgepackt“ ohne
  Änderung. Wird die Spule anderweitig ausgepackt (SpoolDesk-UI, Spoolman), archiviert oder gelöscht, wird die offene
  Frage geschlossen und die Nachricht bearbeitet.
- **Solange eine Spule verpackt ist, gibt es für sie keine Leer-Frage** – erst nach „Ja, ausgepackt“.

Ohne Hardware testen: Spule in Spoolman als verpackt markieren, dann
`python tools/fake_filaman.py sim read <spool-id> --weight <brutto>` (Messung + Tag). Für Nachkauf genügt dasselbe mit
einer Spule einer Sorte im Stammsortiment unter dem Mindestbestand.

## Telegram

Liegt eine Spule beim Wiegen unter der Schwelle, schickt ein Telegram-Bot:
„Spule #12 · Bambu Lab PLA Basic Jade White · noch 7 g (Schwelle 10 g). Komplett leer?“ mit den Buttons
*Leer – Leerspule behalten* | *Leer – Spule weg* | *Noch nicht leer* (ohne Nummer fehlt der erste Button).

**Einrichtung**

1. In Telegram mit [@BotFather](https://t.me/BotFather) `/newbot` ausführen und den Bot-Token kopieren.
2. Dem neuen Bot eine Nachricht schreiben (sonst darf er dir nichts schicken).
3. Chat-ID herausfinden, z. B. mit [@userinfobot](https://t.me/userinfobot) (für Gruppen: Bot hinzufügen, die ID beginnt
   mit `-100`).
4. In SpoolDesk → Einstellungen → Telegram: Bot-Token und Chat-ID speichern, Schwelle prüfen (Standard 10 g,
   Restgewicht ohne Beutel), *Leer-Erkennung aktiv* einschalten, *Testnachricht senden*.

Zusätzlich – als **getrennte Nachrichten** und in den Einstellungen einzeln schaltbar (Default an, greifen nur, wenn
Telegram aktiv und konfiguriert ist):

- **Nachkauf-Meldungen:** „Nachkaufen? Bambu PLA Basic Jade White (10100): noch 230 g (0,2 Spulen), nichts verpackt.
  Mindestbestand 1,5 Spulen (1.500 g). Vorschlag: 2 Spulen.“ (statt „nichts verpackt“ die Aufteilung, z. B.
  „1 offen, 1 verpackt“; ohne Artikelnummer ohne Klammer). Buttons *Bestellt* (→ bestellt) | *Später* |
  *Nicht mehr nachkaufen* (→ `stammsortiment=false` per Merge, Status ok). Vor jeder Aktion prüft SpoolDesk, ob die
  Sorte noch knapp und im Stammsortiment ist – sonst passende Meldung ohne Änderung. Siehe
  [Bestand & Nachkauf](#bestand--nachkauf).
- **Auspack-Frage:** siehe [Auspack-Frage](#auspack-frage).

**Verhalten**

- Gefragt wird nur nach einer **Messung der Waage** (Spoolman-Event mit geändertem Restgewicht und Quelle „Waage“ –
  auch wenn die Messung erst nachträglich über die Tag-Meldung der Waage zugeordnet wird), wenn das Restgewicht unter der
  Schwelle liegt, die Spule nicht archiviert und nicht als verpackt markiert ist (dann kommt zuerst die
  Auspack-Frage), Telegram aktiv und konfiguriert ist und **keine Inventur** läuft.
  Gewogen wird ohne Beutel, es gibt keinen Abzug.
- Je Spule gibt es höchstens eine offene Frage. Eine neue Waagen-Messung macht die alte ungültig (Nachricht wird zu
  „ersetzt durch neue Messung“, Buttons weg) und stellt ggf. eine neue. *Noch nicht leer* schließt nur diese Frage –
  beim nächsten Wiegen unter der Schwelle wird wieder gefragt.
- Beim Antippen prüft SpoolDesk: Antwort aus der gespeicherten Chat-ID (sonst ignoriert und geloggt), Frage bekannt,
  offen und höchstens 7 Tage alt, Spule laut Spoolman **noch aktiv und noch unter der Schwelle** (sonst z. B.
  „Inzwischen 85 g – nicht archiviert“). Dann wird archiviert (zwei Wege wie oben), die Nachricht mit dem Ergebnis
  bearbeitet („✓ Archiviert – Nr. 12 ist jetzt Leerspule (Standard), nur für Refill“) und der Tipp immer per
  `answerCallbackQuery` beantwortet.
- Im Verlauf erscheinen diese Aktionen mit der Quelle **Telegram** (auch das resultierende Spoolman-Event).
- **Long Polling** über `getUpdates` (Timeout 50 s, nur `callback_query`), kein Webhook, kein offener Port. Der Offset
  steht in den Settings. Reconnect mit Backoff (5 s → max. 60 s, ohne Log-Spam); Neustart bei Änderung von Token,
  Chat-ID oder Schalter, ohne Token oder bei „aus“ gestoppt.
- **HTTP 409** bei `getUpdates` heißt: Für den Bot ist ein Webhook gesetzt oder ein anderes Programm pollt mit demselben
  Token. Status: „Anderer Poller oder Webhook aktiv (HTTP 409)“ – dann den anderen Poller stoppen bzw. den Webhook mit
  `https://api.telegram.org/bot<TOKEN>/deleteWebhook` löschen, oder für SpoolDesk einen eigenen Bot anlegen.
- `callback_data` enthält nur ein zufälliges Token (`secrets.token_urlsafe(16)`) plus Aktionskürzel; die Zuordnung steht
  in der SQLite-Tabelle `telegram_prompt` (`token`, `spool_id`, `chat_id`, `message_id`, `weight`, `weight_before`,
  `text`, `created`, `status` open/done/expired/replaced, `result`, `kind` empty/unpack) bzw. für Nachkauf-Meldungen in
  `reorder` (`telegram_token`). Für alle Arten gilt dieselbe Mechanik: Chat-ID-Prüfung, 7-Tage-Ablauf,
  `answerCallbackQuery` immer, Nachricht nach der Aktion mit Ergebnis bearbeiten, Quelle „Telegram“ im Verlauf.
- Der Bot-Token wird nie an den Browser gegeben und nie geloggt: Er steht in der Request-URL, die httpx loggt – ein
  Logging-Filter maskiert `bot<token>` (auch nackte Token, z. B. in SQL-Debug-Logs).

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
| dunkelblau | Tag einer freien Leerspule – nicht Teil der Inventur, kein Problem |
| blau | Spule schon erfasst – eine neue Messung überschreibt die alte |

Spulen ohne Messung lassen sich manuell bestätigen (Ziffernfeld „Nummer eintippen“, „Ohne Nummer“ oder direkt in der
Liste „Offen“, die Restgewicht, Hersteller und Spoolman-ID zeigt). Leere bzw. nicht mehr vorhandene Spulen lassen sich
dort auch sofort archivieren (zwei Wege *Leerspule behalten* / *Spule weg*, NFC-ID wird geleert) – sie fallen dann aus „Offen“ und
werden beim Übernehmen nicht mehr angefasst. Die letzten drei
Erfassungen haben „Rückgängig“. Ton/Vibration sind abschaltbar; der Bildschirm wird per Wake Lock wach gehalten (nur
unter HTTPS möglich – sonst gibt es einen einmaligen Hinweis, die Bildschirmsperre am Handy hochzusetzen).

**2. Auswerten.** Beutelgewicht (Vorschlag: letzter Wert) und Schwelle (Default 20 g) eingeben; alles rechnet live neu.
Je gewogener Spule: *Messung − Beutel* (Default), *Messung ohne Abzug* oder *Wert vor Inventur* (Default für verpackte
Spulen – dort wurde der Karton gewogen). Markiert werden „schwerer als Startgewicht“ und „seit Messung anderweitig
geändert“. Darunter: nur bestätigte Spulen, Probleme (unbekannte Tags, gefundene archivierte Spulen) und fehlende Spulen
(weder gewogen noch bestätigt) mit Checkbox „archivieren“ (Default an), dazu die Summe Restgewicht vorher/nachher.
Tags freier Leerspulen stehen nicht unter „Probleme“.

**3. Übernehmen.** Nach Bestätigung bekommt jede gewogene Spule per PATCH absolute Werte: `initial_weight`,
`first_used`, `last_used` wie vor der Inventur und `used_weight` = Startgewicht − Ergebnis (bzw. der alte Verbrauch bei
„Wert vor Inventur“). Ergebnisse werden auf 0 … Startgewicht begrenzt. Fehlende, angehakte Spulen werden archiviert
(NFC-ID wird geleert; „Spule weg“ – die Nummer wird frei, keine Leerspule). Bestätigte Spulen bleiben unverändert. Fehler werden je Spule gesammelt und lassen sich erneut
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

## SpoolDesk-Waage

Eigene Firmware für dieselbe Hardware (ESP32, PN532, HX711, SSD1306). Quellcode, Verdrahtung und Protokoll:
**[tech-kev/spooldesk-scale](https://github.com/tech-kev/spooldesk-scale)**. Die Waage meldet nur Tag-UID und Gewicht, alles
andere macht SpoolDesk. Ist keine Waage gekoppelt, arbeitet SpoolDesk wie bisher mit FilaMan.

| Wiegen | Neuer Tag | Einstellungen |
|---|---|---|
| ![Waage](screenshots/26-spooldesk-waage.png) | ![Neuer Tag](screenshots/27-neuer-tag.png) | ![Einstellungen](screenshots/28-waage-einstellungen.png) |

**Was anders ist als mit FilaMan**

- **Tags werden nicht mehr beschrieben.** Zuordnen heißt: Die UID steht als `nfc_id` an der Spule. Vorhandene Tags
  funktionieren sofort weiter. Gehört ein Tag schon einer anderen Spule, fragt SpoolDesk nach.
- **Neuer Tag auf der Waage:** Die Startseite fragt gleich, zu welcher Spule er gehört. Das Gewicht wird danach mit gebucht.
- **Live-Gewicht** auf der Startseite, auch ohne Tag für eine Spule übernehmbar.
- **Keine verlorenen Messungen:** Die Waage wiederholt jede Messung, bis sie in Spoolman steht (bis zu 30 Minuten).
- **Inventur:** Messungen landen nur in der Inventur. Spoolman ändert sich erst beim Übernehmen, nach Abzug des Beutels.
- **Tarieren, Kalibrieren, Zustand und Updates** laufen über Einstellungen → Waage.

**Umstieg von FilaMan** (Einstellungen → „SpoolDesk-Waage koppeln“): Firmware herunterladen, auf der Upgrade-Seite der
Waage hochladen, Code vom Display eintippen. WLAN und Kalibrierung bleiben erhalten. Als Adresse braucht die Waage
SpoolDesk im Heimnetz mit `http://` und IP, nicht die öffentliche Domain.

**Updates:** Die passende Firmware liegt SpoolDesk bei (`app/firmware/`). Ist sie neuer als die auf der Waage, erscheint
*Waage aktualisieren*. Meldet sich die neue Version nicht innerhalb von 10 Minuten, startet die Waage wieder die alte.

**Technik:** Die Waage verbindet sich per WebSocket zu `/device/ws`. `/device/` braucht keinen Login, dafür das Token aus
dem Koppeln (gespeichert ist nur sein SHA-256). Weil `nfc_id` beim Archivieren geleert wird, merkt sich SpoolDesk in der
Tabelle `scale_tag`, zu welcher Spule ein Tag zuletzt gehörte. So werden Leerspulen weiter erkannt.

## Steckdose der Waage (Home Assistant)

SpoolDesk schaltet die Waage über eine Steckdose in Home Assistant ein und aus. Ohne Einrichtung bleibt die Karte
ausgeblendet.

| Startseite | Einstellungen |
|---|---|
| ![Steckdose](screenshots/29-waage-steckdose.png) | ![Einstellungen](screenshots/30-steckdose-einstellungen.png) |

**Einrichten** (Einstellungen → Steckdose der Waage):

1. Adresse von Home Assistant (z. B. `http://192.168.x.x:8123`) und Entität (`switch.…` oder `input_boolean.…`) speichern.
2. In Home Assistant unter *Profil → Sicherheit → Langlebige Zugriffstoken* ein Token erstellen und speichern. Es hat
   dieselben Rechte wie der Benutzer, der es erstellt, ein eigener Benutzer ohne Adminrechte genügt.
3. *Testen* zeigt Name und Zustand der Steckdose, ohne zu schalten.

**Verhalten**

- Erfolg wird erst gemeldet, wenn Home Assistant den neuen Zustand zeigt (höchstens 6 s). Danach verbindet bzw. trennt
  SpoolDesk die Waage sofort. Jedes Schalten steht im Verlauf.
- Solange SpoolDesk irgendwo offen ist, fragt es den Zustand alle 10 s ab. So stimmt die Anzeige auch, wenn die
  Steckdose woanders geschaltet wurde.
- Während eines Firmware-Updates oder solange ein Tag zugeordnet wird, lässt sich die Waage hier nicht ausschalten.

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
| `OIDC_*`, `APP_BASE_URL` | – | Login über Authentik, siehe [Login über Authentik](#login-über-authentik) |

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
`nfc_id` und Gewicht per HTTP nach Spoolman). In SpoolDesk als Waagen-IP `127.0.0.1:8765` eintragen. Mit `--drop-nfc`
meldet der Fake „geschrieben“, schickt die `nfc_id` aber nicht – so lässt sich *Erneut versuchen* prüfen.

## Einstellungen

Alle Einstellungen liegen in SQLite (`/app/data/spooldesk.db`) und werden über die UI gepflegt.

- **Spoolman-URL** (z. B. `http://192.168.0.198:7912`) mit Test-Button (zeigt die Version; gewarnt wird bei ≠ 0.22.1).
- **Waage:** Koppeln, Kalibrieren, Zustand und Update der [SpoolDesk-Waage](#spooldesk-waage). Mit FilaMan stattdessen
  die **Waagen-IP** mit Test-Button (Heartbeat). Bitte die **IP statt `filaman.local`** eintragen – mDNS funktioniert im
  Container meist nicht. Am besten im Router eine feste IP für die Waage vergeben.
- **Steckdose der Waage:** `ha_url`, `scale_plug_entity` und Zugangstoken (Secret) für Home Assistant – siehe
  [Steckdose der Waage](#steckdose-der-waage-home-assistant).
- **OpenRouter-API-Key + Modell** (Default `google/gemini-2.5-flash`, frei änderbar; das Modell muss Bilder und PDFs
  verarbeiten können).
- **Bestand & Nachkauf:** *Standard-Mindestbestand* `default_min_spools` in Spulen (Default 1, Zahl ≥ 0) – gilt für
  Sorten im Stammsortiment ohne eigenen `mindestbestand_g`.
- **Telegram:** Schalter *Leer-Erkennung aktiv* (Hauptschalter), *Nachkauf-Meldungen* (`telegram_reorder_enabled`) und
  *Auspack-Frage* (`telegram_unpack_enabled`, beide Default an), Bot-Token (Secret), Chat-ID, Schwelle
  `empty_threshold_g` (Standard 10 g, Zahl ≥ 0), *Testnachricht senden* und Status (verbunden / Fehler mit Text) –
  siehe [Telegram](#telegram).
- **Secrets** (API-Key, Bot-Token, Home-Assistant-Token) werden nie an den Browser zurückgegeben – nur „gesetzt ●●●●“ mit *Ersetzen*/*Löschen*.
- **Passwort ändern** (meldet alle anderen Geräte ab), **Verlauf löschen** (mit Bestätigung).
- **Alt-Daten übernehmen:** erscheint, wenn aktive Spulen den Ort „Verpackt“ haben (alte Konvention). Übernehmen setzt
  `verpackt=true` und leert den Ort, sodass die Spulen unter *Beschriften* auftauchen.

## Login über Authentik

Optionaler Login über Authentik (OpenID Connect) zusätzlich zum Passwort. Ab Werk aus (`OIDC_ENABLED=false`): kein
Button, keine Routen.

![Login mit Authentik](screenshots/25-login-authentik.png)

**So funktioniert es**

- Authorization Code Flow mit PKCE (S256), `state` und `nonce` über [Authlib](https://authlib.org/).
- Der ID-Token wird vollständig geprüft: Signatur über JWKS (bei unbekannter `kid` werden die JWKS neu geladen),
  `iss` = `OIDC_ISSUER`, `aud` = Client-ID, `exp`/`iat` mit 60 s Toleranz und `nonce`.
- Discovery und JWKS lädt die App erst beim ersten Klick auf den Button und cacht sie 24 h. Ist Authentik nicht
  erreichbar, startet die App trotzdem, der Passwort-Login geht und der Button zeigt eine Fehlermeldung. Beim nächsten
  Klick versucht die App es erneut.
- Zuordnung nur über `(issuer, sub)` in der Tabelle `oidc_identities`, **nie über die E-Mail**. SpoolDesk hat genau ein
  Konto, für Verknüpfungen heißt es `admin`. Konten werden nie automatisch angelegt oder verknüpft. Ein unbekannter
  `sub` bekommt „Kein Konto mit diesem Authentik-Login verknüpft. Bitte an den Admin wenden.“. Die Seite zeigt dazu
  die Authentik-ID, damit man sie per CLI verknüpfen kann.
- Nach dem Login gibt es eine eigene Server-Session wie beim Passwort-Login: neues Zufallstoken, Cookie `HttpOnly`,
  `SameSite=Lax`, `Secure`, wenn `APP_BASE_URL` mit `https://` beginnt. Seiten, API und Live-Updates (`/api/events`)
  akzeptieren sie genauso wie eine Passwort-Session. Tokens von Authentik landen nicht im Browser. Gespeichert wird nur
  der ID-Token, und das nur bei `OIDC_RP_LOGOUT=true` (serverseitig, als `id_token_hint`).
- **Warum `Lax` und nicht `Strict` wie beim Passwort:** Nach dem Rücksprung von Authentik (Cross-Site-Redirect)
  schickt der Browser `Strict`-Cookies nicht mit. Das kurzlebige State-Cookie `spooldesk_oidc` (10 min) ist deshalb
  ebenfalls `Lax`. `state`, `nonce` und PKCE-Verifier liegen serverseitig im Speicher, im Cookie steckt nur eine
  signierte Markierung.

**Variablen**

| Variable | Standard | Zweck |
|---|---|---|
| `OIDC_ENABLED` | `false` | Schaltet Button und Routen frei |
| `OIDC_ISSUER` | – | `https://auth.techkev.de/application/o/spooldesk/` |
| `OIDC_CLIENT_ID` | – | aus Authentik |
| `OIDC_CLIENT_SECRET` / `OIDC_CLIENT_SECRET_FILE` | – | confidential Client. Die Datei (Docker-Secret) hat Vorrang. Ohne Secret: public Client |
| `OIDC_SCOPES` | `openid profile email` | `openid` wird immer ergänzt |
| `OIDC_BUTTON_LABEL` | `Mit Authentik anmelden` | |
| `OIDC_ALLOWED_GROUPS` | leer | optional, kommagetrennt: Login nur mit einer dieser Gruppen im `groups`-Claim (zusätzlich zur Bindung in Authentik) |
| `OIDC_ONLY` | `false` | blendet das Passwortfeld aus (Notweg siehe unten) |
| `OIDC_RP_LOGOUT` | `false` | Abmelden auch bei Authentik (`end_session_endpoint` mit `id_token_hint`, zurück auf `/login`). Ab Werk nur lokal, andere Apps bleiben angemeldet |
| `APP_BASE_URL` | – | `https://spooldesk.techkev.de`. Daraus entsteht die `redirect_uri`. Ohne den Wert leitet die App sie aus der Anfrage ab, hinter NPM ist das falsch (`http://`, interne IP) |
| `OIDC_AUTO_CREATE` | – | **nicht unterstützt**: Ein neues Konto wäre zwangsläufig das Admin-Konto. Ist der Wert gesetzt, ignoriert die App ihn und schreibt eine Warnung ins Log |

Ist `OIDC_ENABLED=true`, aber `OIDC_ISSUER` oder `OIDC_CLIENT_ID` fehlt, bleibt der Login über Authentik aus und es
steht ein Fehler im Log.

- **Callback-URL:** `https://spooldesk.techkev.de/auth/oidc/callback` (Login-Start: `/auth/oidc/login`)
- **Post-Logout-Redirect** (nur bei `OIDC_RP_LOGOUT=true`): `https://spooldesk.techkev.de/login`
- **Benötigte Claims:** `sub`; `groups` nur bei `OIDC_ALLOWED_GROUPS`. Die E-Mail wird nicht benutzt, lokale Daten
  werden nie aus dem Token übernommen.

**Konten verknüpfen**

Per CLI im Container. Die Authentik-Session kann das vorab erledigen, ohne dass sich jemand einloggen muss. Der
Issuer kommt aus `OIDC_ISSUER`, sonst `--issuer`:

```bash
docker exec -u 1000 spooldesk python -m app.tools link-oidc admin <sub>     # verknüpfen
docker exec -u 1000 spooldesk python -m app.tools unlink-oidc admin <sub>   # trennen
docker exec -u 1000 spooldesk python -m app.tools list-oidc                 # anzeigen
```

`-u 1000` (= `PUID`) sorgt dafür, dass die SQLite-Dateien weiter dem App-Benutzer gehören. `<sub>` ist in Authentik die
gehashte User-ID (64 Hex-Zeichen, z. B. in der Fehlermeldung nach einem Login-Versuch oder unter *Benutzer → Details*).

Selbst verknüpfen: mit Passwort anmelden → *Einstellungen* → *Login über Authentik* → **Mit Authentik verbinden**. Dort
lässt sich die Verknüpfung auch wieder trennen.

**Notfallzugang**

Der Passwort-Login bleibt immer nutzbar. Das Passwort liegt in Vaultwarden. Mit `OIDC_ONLY=true` ist das Passwortfeld
ausgeblendet, `/login?local=1` zeigt es trotzdem an. Alternativ `OIDC_ONLY` zurücksetzen. Fällt Authentik aus, einfach
mit Passwort anmelden.

**Android und andere Apps**

SpoolDesk ist eine Web-App ohne eigene native App. Kommt später eine dazu, läuft der Login über den Server: Die App
öffnet `/auth/oidc/login` in einem Custom Tab (nie in einer WebView, sonst gehen Passkeys nicht), der Server erledigt
den Flow mit seinem confidential Client und gibt der App einen einmaligen, kurzlebigen Code. Das Client-Secret kommt
nie in die APK. Diesen Rücksprung (`?client=android`) gibt es noch nicht.

## Deployment

1. Push auf `main` → GitHub Actions führt die Tests aus und baut das Image (`linux/amd64`) nach
   `ghcr.io/tech-kev/spooldesk:latest` und `ghcr.io/tech-kev/spooldesk:<commit-sha>`.
2. In Portainer läuft der Stack **spooldesk** mit der `docker-compose.yaml` aus diesem Repo (Port 8218).
3. Update: nach dem Image-Build den Stack in Portainer mit „Re-pull image and redeploy“ aktualisieren.

Persistente Daten: `data/` (SQLite: Einstellungen, Sessions, Verlauf, letzter Spulenstand) und `logs/`
(rotierende `spooldesk.log`, 5 × 5 MB).

## Entscheidungen

- **Python 3.13 + FastAPI, ohne ORM:** `aiosqlite` mit wenigen kleinen Tabellen (`settings`, `sessions`, `history`,
  `spool_snapshot`, Inventur-Tabellen, `telegram_prompt`, `reorder`) ist schlanker als SQLAlchemy/SQLModel und reicht
  völlig. Spalten, die später dazukommen, ergänzt `Database._migrate` per `ALTER TABLE … ADD COLUMN`.
- **Auspack-Frage in `telegram_prompt` (Spalte `kind`) statt eigener Tabelle:** Sie hat exakt dieselbe Form und denselben
  Lebenszyklus wie die Leer-Frage (eine Spule, eine Nachricht, open/done/expired/replaced, Ergebnis). Eine Tabelle
  heißt: ein Token-Namensraum, ein Callback-Weg mit Chat-ID-Prüfung, 7-Tage-Ablauf und „schon erledigt“-Logik, ohne
  doppelten Code. Bestehende Datenbanken bekommen `kind` (Default `empty`) und `weight_before` per Migration; alle
  Abfragen der Leer-Frage filtern auf `kind = 'empty'`. Nachkauf-Meldungen hängen dagegen an einer **Sorte** statt an
  einer Spule und haben einen eigenen, dauerhaften Status (ok/low/ordered) – deshalb die eigene Tabelle `reorder`, die
  Token und Nachricht der offenen Meldung mitführt.
- **Auspack-Frage richtungsunabhängig:** Verpackte Spulen werden nie im Karton gewogen, jede Waagen-Messung heißt also
  „liegt ausgepackt auf der Waage“. Ein Refill, das schwerer ist als erwartet, lässt Spoolman 0.22.1 das Startgewicht
  hochsetzen (`reset_initial_weight`) – das Restgewicht *steigt* dann. Auch ein erneutes Auflegen mit identischem
  Gewicht ändert nur `last_used`. Deshalb zählt jede Messung (Gewicht **oder** `last_used`), nicht die Richtung.
  Ausnahme Inventur: Dort werden verpackte Spulen bewusst im Karton gewogen – keine Auspack-Frage.
- **Umrechnung über `weight`, nicht `spool_weight`:** `weight` ist in Spoolman das Nettogewicht des Filaments einer
  vollen Spule, `spool_weight` das Leergewicht der Plastikspule. Bestand und Mindestbestand sind Filamentmengen, also
  ist „1,5 Spulen“ = 1,5 × `weight`. Fehlt `weight`, rechnet SpoolDesk nur in Gramm, statt zu raten.
- **Filament-Extras immer zusammenführen:** Anders als bei Spulen ersetzt `PATCH /filament/{id}` mit `extra` in
  Spoolman 0.22.1 **alle** Extra-Felder (`database/filament.py: update` baut die Liste neu; am echten 0.22.1
  nachgeprüft: ein PATCH mit nur `shop` löscht die übrigen Felder). `update_filament_extra` liest deshalb das Filament,
  führt zusammen (`None` = Feld entfernen), legt fehlende SpoolDesk-Felder an, schickt nur registrierte Keys und
  spart sich den PATCH, wenn sich nichts ändert. Werte sind JSON-kodierte Strings; `float` akzeptiert auch Ganzzahlen.
- **Filament-WebSocket:** Spoolman schickt Filament-Änderungen nur an `/api/v1/filament`, nicht an `/api/v1/spool`. Ein
  zweiter, stiller Watcher (`FilamentWatcher`) hält Bestand/Bestellung live und erkennt Stammsortiment/Mindestbestand-
  Änderungen aus der Spoolman-UI (Verlauf mit Quelle „Andere“; eigene Änderungen werden über einen Marker erkannt).
- **Status live, „bestellt“ gespeichert:** Was knapp ist, rechnet SpoolDesk bei jeder Anzeige live aus Spoolman; die
  Tabelle `reorder` merkt sich nur, was gemeldet bzw. bestellt ist und ob eine Meldung offen ist. So zeigt die UI nie
  einen veralteten Bestand, und Meldungen kommen trotzdem nur bei den definierten Auslösern.
- **Farben:** knapp = rot, bestellt = gelb, ok = grün, nicht im Stammsortiment = grau – auf allen Seiten gleich.
- **Leerspulen nur in Spoolman:** keine eigene Tabelle – eine Leerspule ist eine archivierte Spule mit `leerspule=true`.
  Dadurch bleiben Verlauf, Tag und Nummer an der echten Spule hängen; leer gekaufte Spulen brauchen dafür das
  Platzhalter-Filament. Am echten Spoolman 0.22.1 nachgeprüft: `POST /spool` mit `archived=true` und Extras geht, ein
  Filament ohne Hersteller/Material geht, und PATCH (auch FilaMans `nfc_id`-PATCH) an archivierten Spulen ist nicht
  gesperrt und lässt die übrigen Extras stehen.
- **Telegram per httpx statt Bibliothek:** vier Bot-API-Methoden (`getUpdates`, `sendMessage`, `editMessageText`,
  `answerCallbackQuery`) brauchen keine neue Abhängigkeit. Telegram-Aufrufe laufen im Hintergrund, damit der
  Spoolman-Watcher nicht blockiert.
- **Extra-Felder immer zusammenführen:** Im Code von Spoolman v0.22.1 (`database/spool.py: update`) ersetzt ein PATCH mit
  `extra` – anders als die API-Doku behauptet – nur die übergebenen Keys (am echten 0.22.1 nachgeprüft). SpoolDesk liest
  trotzdem immer zuerst die Spule, führt `extra` zusammen und schreibt das komplette Dict. Das ist in beiden Fällen
  korrekt und auch gegen andere Clients/Versionen robust. Extra-Keys, die in Spoolman nicht als Feld registriert sind,
  werden nicht mitgeschickt (Spoolman würde sonst mit 400 ablehnen).
- **Nach dem Tag-Schreiben:** SpoolDesk wartet auf FilaMans `nfc_id`-PATCH (über den Spoolman-WebSocket, sonst per
  Polling; gezählt wird nur eine tatsächlich gesetzte NFC-ID) und stellt danach alle vorher vorhandenen Extra-Felder
  (u. a. `verpackt`, `refill`, `leerspule`) wieder her. Anschließend wird **mit Spoolman abgeglichen**: Erfolg gibt es
  nur, wenn die NFC-ID wirklich in Spoolman steht und die Extra-Felder stimmen (Abweichungen werden einmal repariert).
  Sonst meldet der Dialog den Fehler mit *Erneut versuchen* / *Abbrechen* (die Spule bleibt dann „Tag fehlt“).
  Hintergrund: FilaMan 2.0.10 meldet „geschrieben“ auch dann, wenn sein eigener Spoolman-PATCH nie abgeschickt wird
  (seine API-Warteschlange wartet, bis die vorige Anfrage fertig ist, und prüft das Anlegen des Hintergrund-Tasks nicht).
  Passiert das wiederholt, hilft ein Neustart der Waage. Hängt die neue UID noch an einer anderen Spule (Tag ohne
  Archivieren wiederverwendet), wird sie dort geleert – bei einer aktiven Spule mit deutlicher Warnung im Dialog
  („#25 hat jetzt keinen Tag mehr“).
- **FilaMan-Eigenheit:** Die Firmware schickt bei *jedem* neuen WebSocket-Client `{"type":"writeNfcTag","success":1}`
  an alle (`sendWriteResult(client, 3)` in `website.cpp`). Ein `success:1` zählt deshalb nur, wenn im selben
  Schreibvorgang vorher `nfcData.info = "Tag erfolgreich geschrieben"` kam. Ein Auftrag gilt als angenommen, wenn
  `"Schreibe Tag..."` eintrifft; kommt das nicht binnen 5 s, ist die Waage beschäftigt („NFC busy!“ steht nur auf dem
  Display) → klare Fehlermeldung. Die Firmware sucht 20 × 400 ms nach einem Tag (Countdown in der UI) und meldet den
  Erfolg erst, wenn der Tag wieder entfernt wurde – die UI sagt deshalb „Tag von der Waage nehmen“.
- **Waagen-Test nutzt die bestehende Verbindung**, wenn dieselbe IP schon online ist, damit FilaMan nicht unnötig sein
  Verbindungs-Artefakt verschickt. Heartbeat alle 10 s, Verbindung gilt nach 25 s ohne Nachricht als tot.
- **Quellen-Heuristik im Verlauf:** *Tool* = SpoolDesk hat die Spule in den letzten 10 s selbst geändert; *Telegram*
  = dasselbe, aber über eine Bot-Antwort ausgelöst (der Marker trägt seine Quelle, gesetzt über
  `SpoolmanClient.acting_as`). Anlegen wird über einen „Anlage läuft“-Marker erkannt, weil Spoolman das
  `added`-Event vor der HTTP-Antwort schickt. *Waage* =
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
  zugegriffen wird. Alle Seiten und API-Routen außer Login/Setup/Static/`/healthz` sind geschützt. Optional kommt der
  Login über Authentik dazu (siehe [Login über Authentik](#login-über-authentik)). Seine Sessions tragen `method=oidc`.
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
Waage und Spoolman (echte WebSocket-Server), Login/Setup/Schutz der Routen, Login über Authentik gegen einen
gemockten IdP (verknüpfter/unbekannter `sub`, falscher `state`/`nonce`/`aud`/`iss`, abgelaufener Token, falsche
Signatur, Schlüssel-Rotation, Gruppen, Selbst-Verknüpfen, RP-Logout, `OIDC_ONLY`, ohne `OIDC_ENABLED`, Authentik
nicht erreichbar, Session für `/api/events`, CLI `link-oidc`/`unlink-oidc`, Migration), Secrets, KI-Import (Zuordnung, Retry,
keine doppelten Filamente), Inventur (alle drei Optionen inkl. Clamp und `reset_initial_weight`, Messungen nur von der
Waage und nur während aktiver Inventur, letzte Messung zählt, Rückgängig, manuelles Bestätigen, Fortsetzen nach
Neustart, PATCH-Payloads beim Übernehmen, Archivieren fehlender, Abbrechen mit/ohne Zurücksetzen, „anderweitig
geändert“, Fehler sammeln und erneut versuchen), Leerspulen (Spulentyp, freie Leerspulen inkl. doppelter Nummern,
Vorschläge für Refill/mit Spule/Altbestand, 409 bei falschem Typ bzw. Nicht-Refill, Ausnahme per `dissolve_empty_reel`,
Archivieren mit/ohne Leerspule, Leerspule anlegen inkl. Platzhalter-Filament, Tag schreiben auf die archivierte
Dummy-Spule mit Fake-FilaMan, Inventur), Telegram (nur Waagen-Messungen inkl. nachträglich zugeordneter, Schwelle,
Inventur, Ersetzen, fremde Chat-ID, unbekanntes/abgelaufenes Token, Zustand vor der Aktion, Nachricht bearbeiten,
Token nicht im Log, 409 → Status), Bestand (Summe über mehrere offene, verpackte und unbeschriftete Spulen, ohne
archivierte/Leerspulen/Platzhalter, fehlendes Restgewicht), Umrechnung g ↔ Spulen inkl. fehlendem `weight`,
Standard-Mindestbestand, Bestellvorschlag-Rundung, Texte, Nachkauf-Statusübergänge (ok/low/ordered, *Später*,
*Nicht mehr nachkaufen* mit Merge, Wiederauffüllen, neue Spule bei bestellt reicht/reicht nicht, Archivieren und
Filament-Wechsel, Prüfung vor der Aktion, Ablauf, keine Meldungen während der Inventur, kein Spam beim Start,
Änderungen aus der Spoolman-UI), Auspack-Frage (sinkendes/steigendes Gewicht, nur `last_used`, nachträglich
zugeordnet, nicht bei unverpackten/archivierten Spulen, Ersetzen, Ja mit Merge und anschließender Leer-Prüfung, Nein,
schon ausgepackt, Schließen bei Auspacken in der UI, keine Leer-Frage solange verpackt, Migration alter DBs),
SpoolDesk-Waage (Token, Wiederholungen, Ausfall von Spoolman, Zuordnen, Inventur, Update, Koppeln, Tag-Gedächtnis),
Steckdose der Waage (Schalten, Fehler von Home Assistant, Sperre beim Update, Abfrage nur bei offener Seite),
Filament-Extra-Merge und Anlegen der Filament-Felder, dynamische Filter (Feldtypen → Filterart, Werte kodieren) sowie
die neuen API-Routen inkl. Login-Schutz.
