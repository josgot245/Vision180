# Vision180 lokal

Ein vollständig lokales Dart-Scoring-System mit drei USB-Kameras, automatischer
Dart-Erkennung, Spiel-Engine, Caller, SQLite-Statistik und Web-UI.
Inspiriert von `C:\Users\Josh\AppData\Local\autodarts-desktop`, aber ohne
Codeübernahme, ohne Cloud, ohne CDN und ohne Internet zur Laufzeit.

## Status

Die Implementierung ist vollständig und getestet:

- 17 automatisierte Tests: `python run.py --selftest` → **OK**
- 3 angeschlossene Kameras erkannt: `USB Camera (VID_0BDC & PID_8088)`
- Kamera-Handshake verifiziert mit **DirectShow / MJPG / 1280×720 / 30 FPS**
  auf den Indizes 0, 1 und 2
- FastAPI + WebSocket + Frontend lokal erreichbar
- echte Frames werden über `/api/frame/{camera_id}.jpg` und `/ws` geliefert

## Systemanforderungen

### Für Nutzer (Release / Installer)

- **Betriebssystem:** Windows 10 oder 11 (64-bit). Kamera-Anbindung über
  DirectShow, Ansagen über Windows-Audio (MCI). Linux wird nicht unterstützt.
- **Prozessor / Arbeitsspeicher:** moderner Mehrkern-Prozessor (2 Kerne oder
  mehr), 4 GB RAM (8 GB empfohlen). Keine GPU nötig – die Erkennung läuft
  mit OpenCV auf der CPU.
- **Speicherplatz:** `Setup.exe` ≈ 77 MB, installiert ≈ 285 MB (eingebettetes
  Python inkl. aller Pakete) bzw. Portable-ZIP ≈ 109 MB. Keine
  Administrator-Rechte nötig – installiert wird nach
  `%LOCALAPPDATA%\Programs\Vision180` (eigene Datenbank und Logs inklusive,
  Deinstallation über Windows „Apps“ oder `uninstall.ps1`).
- **USB:** 3 freie USB-Anschlüsse für die Kameras (MJPG 1280×720@30). Nach
  Möglichkeit nicht alle Kameras über einen einzelnen unversorgten Hub
  betreiben (Bandbreite/Spannung); kurze, feste Kabelführung.
- **Kameras:** 3× OV9732-USB (oder vergleichbare UVC-Kameras mit MJPG
  1280×720@30), fest montiert rund um die Scheibe (aus Spielersicht:
  links-mitte, rechts-oben, rechts-unten). Jede Kamera muss die Scheibe
  sehen. Nach dem Umstellen oder Verdrehen einer Kamera muss neu
  kalibriert werden. Autodarts und Vision180 können die Kameras nicht
  gleichzeitig öffnen – Vision180 startet dann automatisch ohne Erkennung.
- **Scheibe & Licht:** Standard-Steeltip-Scheibe (Ø 451 mm, mit Surround)
  und eine helle, gleichmäßige Beleuchtung der Scheibe (z. B. LED-Ring),
  keine direkte Spiegelung in den Kameras. Flackerndes Licht wird von der
  Software weitgehend herausgerechnet, ruhiges Licht ist trotzdem besser.
- **Browser:** beliebiger moderner Browser für die Web-Oberfläche
  (nur `localhost`, keine Cloud, kein CDN).
- **Audio:** beliebige Windows-Audioausgabe für den Caller (optional,
  in `config/settings.json` abschaltbar).
- **Internet:** **nicht erforderlich.** Der gesamte Kernbetrieb läuft
  offline. Internet wird nur für die optionale Update-Prüfung gegen
  GitHub genutzt.

### Zum Bauen aus dem Quellcode (Entwickler)

- Python **3.12 (64-bit)** plus die Abhängigkeiten aus `requirements.txt`:

```powershell
py -3.12 -m pip install -r requirements.txt
# Beispiel (eigener Pfad): C:\Users\<Name>\AppData\Local\Programs\Python\Python312\python.exe
```

- Installer-Paket bauen: `powershell -File installer\build_installer.ps1`
- Echte `Setup.exe` (optional): Inno Setup installieren, dann
  `iscc installer\Vision180.iss`

## Start

```powershell
cd C:\Users\Josh\Documents\Standardprojekt
start.bat
```

Dann im Browser öffnen:

```
http://127.0.0.1:8000
```

Alternative Starts:

```powershell
start.bat --simulate     # synthetisches Board, keine Kameras nötig
start.bat --no-vision    # nur Spiel/API/Statistik, keine Kameras
start.bat --port 8080
selftest.bat             # alle Tests
```

### Betrieb ohne Browser

Der Server und die gesamte Spiellogik laufen **headless**. `run.py` öffnet
keinen Browser und lädt keine externen Ressourcen. Die Web-Oberfläche unter
`http://127.0.0.1:8000` ist nur eine optionale Anzeige; Steuerung, Würfe,
Statistik und WebSocket funktionieren auch rein über die lokale API:

```powershell
python run.py --no-vision --port 8000
Invoke-RestMethod http://127.0.0.1:8000/api/health
```

### autodarts bleibt unangetastet

`start.bat` beendet `autodarts-desktop` **nicht mehr automatisch**. Läuft
autodarts, startet Vision180 ohne Kamera-Pipeline (`--no-vision`), damit
autodarts seine drei Kameras behält und weiter funktioniert. Für die eigene
Kamera-Erkennung autodarts zuerst schließen und `start.bat` erneut starten.
Vision180 überschreibt keine Kamera-Controls mehr
(`set_camera_controls=false`, `auto_level=false`).

## Erste Inbetriebnahme

1. **Spieler anlegen** → Tab *Spieler*.
2. **Kameras prüfen** → Tab *Kalibrierung*. Die drei Live-Bilder müssen sichtbar sein.
3. **Hintergrund neu lernen** → Tab *Kalibrierung* → *Hintergrund neu lernen*.
   Wichtig: kein Dart auf dem Board, niemand im Bild.
4. **Homografie pro Kamera kalibrieren** – empfohlen: *Schnell (2 Klicks)*:
   - Button *Schnell (2 Klicks)* klicken.
   - Im Live-Bild zuerst die **Bullmitte**, dann das **20-Feld** anklicken.
   - Die Homografie wird sofort berechnet und in SQLite gespeichert.
   - Alternative (4 Punkte): **oben → rechts → unten → links** anklicken und
     *Homografie berechnen* klicken.
   - *Automatisch* erkennt Mitte/Radius aus dem Bild, ist aber je nach Kamera-
     winkel nur eine Schätzung. Mit *20-Feld setzen* lässt sich die Drehung
     einer vorhandenen Kalibrierung mit einem Klick korrigieren.
   - Automatische Kalibrierung beim Start: `config/settings.json` →
     `vision.auto_calibrate_on_start` (standardmäßig **false**, weil die
     Bilderkennung bei schrägem Winkel ungenau sein kann).
5. **Match starten** → Tab *Live-Match* → im Panel **Neues Match**:
   - **Schritt 1:** Spielmodus als Karte anklicken (X01, Cricket, Tactics,
     Around the Clock, Shanghai, Count-Up, Bob's 27, Killer). Die Karte zeigt
     eine Kurzbeschreibung, darunter erscheinen die passenden Einstellungen.
   - **Schritt 2:** Spieler antippen (mehrere möglich). Vorausgewählt sind die
     ersten beiden Spieler.
   - **Schritt 3:** Einstellungen prüfen und **Match starten** klicken.
   Nach dem Start klappt das Setup zusammen; über **Öffnen** oder
   *Zum Match-Setup* lässt es sich wieder aufklappen.
6. Erster Wurf: Dart werfen und kurz warten. Die Anzeige wechselt von
   *Bereit – Dart werfen* über *Dart erkannt* zu *Dart gewertet – bitte Dart
   entnehmen*. Sobald der Dart wieder entfernt ist, setzt sich die Erkennung
   automatisch zurück. **Pro Aufnahme werden die drei Darts nacheinander
   geworfen** (jeweils werfen → werten → entnehmen); nach dem dritten Dart wechselt
   der Spieler automatisch. Alternativ lassen sich Würfe über die Quick-Buttons
   oder per Klick auf das Board eingeben.
   Beim Serverstart wird das letzte laufende Match automatisch fortgesetzt
   (`game.restore_last_match`, default **true**), damit erkannte Darts sofort
   gewertet werden. Falls doch kein Match aktiv ist, zeigt die Live-Ansicht eine
   Warnung mit *Letztes Match fortsetzen*.

## Bedienung

- **Live-Match zeigt standardmäßig das Live-Bild einer Kamera** statt des
  schematischen Boards. Oben rechts im Board-Panel kann die Kamera gewählt
  werden; *Board / Korrektur* schaltet zurück zur Trefferansicht.
  Fällt der WebSocket-Frame aus, lädt die Ansicht automatisch per HTTP nach.
- Board anklicken (Ansicht *Board / Korrektur*) = manueller Wurf an dieser Stelle.
- Wurf in der Liste anklicken = Korrekturmodus; danach auf dem Board den richtigen
  Treffer anklicken. Die Engine rebuildet das Leg per Replay, inklusive Bust-Flag.
- *Wurf rückgängig*, *Aufnahme weiter*, *Nächstes Leg* und *Bot wirft* sind direkt
  in der Live-Ansicht erreichbar.
- Der Bot nimmt am lokalen Spiel teil; Ziel-Average einstellbar.
- Stats-Tab: Filter nach Spieler, Modus und Zeitraum, Heatmap als SVG und
  Average-Verlauf als Canvas.

## Ordnerstruktur

```text
Standardprojekt/
├─ api/                  FastAPI, REST, WebSocket, statisches Frontend
│  ├─ __init__.py
│  └─ server.py
├─ audio/                lokaler Caller (Voice-Pack, pyttsx3, WAV-Fallback)
│  ├─ __init__.py
│  ├─ caller.py
│  └─ voice/             Voice-Packs (Sound-File-Keys als mp3/wav)
├─ config/
│  ├─ settings.json      Server, DB, Audio, Game-Defaults
│  └─ vision.json        Kameras, FourCC, Auflösung, Tracking-Parameter
├─ database/
│  ├─ __init__.py
│  ├─ models.py          SQLAlchemy-Schema + DartsRepository
│  └─ stats.py           Statistikberechnung
├─ game/
│  ├─ __init__.py
│  ├─ base.py            ThrowData, TurnContext, GameMode
│  ├─ x01.py             X01 inkl. Checkout-DP
│  ├─ cricket.py         Cricket / Tactics
│  ├─ training.py        Around the Clock, Shanghai, Count-Up
│  ├─ party.py           Bob's 27, Killer
│  ├─ bot.py             lokaler Dart-Bot
│  └─ engine.py          Match-/Leg-/Turn-Verwaltung, Replay-Korrektur
├─ vision/
│  ├─ __init__.py
│  └─ detector.py        Kamera-Threads, Homografie, Fusion, Zustandsmaschine
├─ web/
│  ├─ index.html
│  ├─ css/style.css
│  └─ js/{board,app,stats}.js
├─ tests/
│  ├─ test_project.py    17 Unit-/Integrationstests
│  ├─ camera_probe.py    Hardware-Probe aller Backends
│  └─ capture_frames.py  speichert drei Kamera-Frames unter tests/captures/
├─ requirements.txt
├─ run.py
├─ start.bat
├─ selftest.bat
└─ darts_local.db        wird beim ersten Start erzeugt
```

## Architektur / Datenfluss

```text
3x CameraWorker (eigener Thread, Ringpuffer)
        │  MJPG 1280x720@30, manuelle Belichtung where supported
        ▼
CameraManager ──► DartDetector
                    │  Hintergrundsubtraktion, Blob-Tracking
                    │  Homografie Bild → Board-mm
                    ▼
              Fusion (≥2 Kameras, robustes Clustering)
                    │  IDLE → TRACKING → STUCK → darts_removed
                    ▼
              GameEngine.add_throw()
                    │  Regelmodus, Turn/Leg/Set, Bust, Checkout, Bot
                    ├──► DartsRepository ──► SQLite (WAL)
                    ├──► Caller ──► lokale Stimme / WAV
                    └──► WebSocket /ws ──► Browser-UI
```

## SQLite-Schema (Kurzfassung)

- `players` – Profile (Name, Farbe, Avatar, Zeitstempel)
- `matches` – Modus, Variante, Settings, Sieger, Zeitstempel
- `match_players` – Verknüpfung Spieler ↔ Match in fester Sitzreihenfolge
- `legs` – Leg-/Set-Index, Sieger, Zeitstempel
- `dart_throws` – Wurf pro Dart: `match_id`, `leg_id`, `player_id`, `round_no`,
  `dart_no`, `segment`, `multiplier`, `score`, `x`, `y`, `confidence`,
  `source`, `busted`, `raw`
- `calibration_profiles` – pro Kamera: Homografie, optionale K/D-Matrix, Name
- `detection_events` – Diagnose-Ereignisse der Erkennung

SQLite läuft im WAL-Modus mit `foreign_keys=ON` und `busy_timeout=15000`,
damit Kamera-Thread, API und UI gleichzeitig schreiben können.

## Konfiguration

`config/vision.json` (wichtigste Felder):

```json
{
  "backend": "DSHOW",
  "fourcc": "MJPG",
  "width": 1280,
  "height": 720,
  "fps": 30,
  "min_cameras": 2,
  "stable_frames": 6,
  "removal_frames": 10,
  "cooldown_frames": 20
}
```

Die drei Kameras sind derzeit fest den IDs `cam_top`, `cam_left`, `cam_right`
und den Quellen 0, 1, 2 zugeordnet. Für dauerhaft stabile Zuordnung kann pro
Kamera ein `serial` bzw. eine eigene Kalibrierungs-ID eingetragen werden; die
Kalibrierung selbst liegt in der Datenbank und ist an die ID gebunden.

Hinweis zu Belichtung: DirectShow stellt auf diesen Kameras die AE-Eigenschaft
nicht zuverlässig über OpenCV zurück (`CAP_PROP_AUTO_EXPOSURE` lesbar `-1`).
Shutter, Gain, Brightness, Contrast, Fokus und AWB werden gesetzt; die
Kamera-Unterstützung hängt vom UVC-Treiber ab. Beim Öffnen wählt das Programm
einmalig einen **manuellen** Exposure-Wert mit guter Helligkeit
(`auto_level`, Ziel `target_luma=120`). Auf diesem System landet er bei `-4`
mit einer gemessenen Helligkeit von etwa **128–132/255**. Der alte Wert `-6`
war mit etwa **22–43/255** deutlich zu dunkel.

Die aktuelle Belichtung, Baseline, Kandidaten und Kalibrierung pro Kamera
stehen im Tab *Kalibrierung* unter **Diagnose** sowie unter
`GET /api/detector/debug`.

### Caller / Voice-Packs

Die Ansagen kommen standardmäßig aus einem lokalen **Voice-Pack** im
[darts-caller](https://github.com/Peschi90/darts-caller)-Format: ein Ordner mit
MP3-Dateien, benannt nach den dortigen Sound-File-Keys (`0`–`180`, `d1`–`d20`,
`t1`–`t20`, `bull`, `outside`, `busted`, `gameon`, `gameshot_l1_n`, …).
Ein Wurf wie `T20` wird als `t20` + `60` abgespielt, `S5` als `5`,
`MISS` als `outside`. Fehlt für einen Text ein Clip, bleibt es still – die alte
Roboter-Stimme wird nicht dazwischengemischt. Nur wenn gar kein Voice-Pack
vorhanden ist, greift `pyttsx3`, danach der WAV-Piep.

Mitgeliefert ist `audio/voice/de-DE-onyx-MALE` (männliche deutsche Stimme,
290 Clips, ca. 7 MB). Weitere Packs aus darts-caller lassen sich so installieren:

```powershell
python tools\voice_pack.py install `
  https://darts-downloads.peschi.org/soundfiles/openai/de-DE-onyx-MALE.zip `
  --name de-DE-onyx-MALE
```

Danach in `config/settings.json` unter `audio` setzen:

```json
"voice_pack": "de-DE-onyx-MALE"
```

Der Wert ist der Ordnername unter `audio/voice`. Auch eigene Ordner mit
Key-benannten MP3s funktionieren. Der Caller lädt das Pack beim Serverstart und
spielt asynchron in einem Daemon-Thread ab; Wurf-Requests werden nie blockiert.
Das Frontend spricht nur dann zusätzlich per Browser-SpeechSynthesis, wenn der
Server keine lokale Ausgabe übernimmt.

## Hardware-Probe

```powershell
& "C:\Users\Josh\AppData\Local\Programs\Python\Python312\python.exe" tests/camera_probe.py
```

Erwartetes Ergebnis auf diesem System:

```text
DSHOW [0..2] codec='MJPG' 1280x720@30.0 frame=ok shape=(720, 1280, 3)
```

## API (Auszug)

- `GET /api/health`, `GET /api/snapshot`
- `GET/POST /api/players`, `DELETE /api/players/{id}`
- `POST /api/match/start`, `GET /api/match/state`, `GET /api/matches`
- `POST /api/throw/manual`, `/api/throw/correct`, `/api/throw/undo`
- `POST /api/turn/next`, `/api/leg/next`, `/api/bot/throw`, `/api/bot/settings`
- `GET /api/throws`, `GET /api/stats/{player_id}`
- `GET /api/devices`, `GET /api/detector/status`, `GET /api/detector/debug`
- `POST /api/detector/baseline`, `/api/detector/reset`
- `POST /api/calibration/{camera_id}`, `GET /api/calibration`
- `GET /api/frame/{camera_id}.jpg`
- `WS /ws` – Events: `throw`, `call`, `speak`, `frame`, `state`,
  `darts_removed`, `calibration_points`, `error`

## Fehlerbehebung

- **Schnellprüfung:** `python tests/final_check.py` prüft in einem Schritt Server,
  Match, drei Kameras, Kalibrierung, Detektor-Baselines, Live-Frames und SQLite.
  Der Test verändert keine Daten.
- **autodarts meldet dauerhaft „takeout in progress":** Unser Detektor hat früher
  Belichtung, Gain, Weißabgleich, Helligkeit, Kontrast und Gamma manuell gesetzt.
  Diese DirectShow-Werte überleben den Prozess-Exit und stören autodarts. Die
  drei Kameras werden jetzt mit `python tests/restore_autodarts_cameras.py` auf
  die autodarts-Defaults zurückgesetzt und die Erkennung neu gestartet. Unsere
  Software überschreibt Kamera-Controls standardmäßig nicht mehr
  (`set_camera_controls=false`, `auto_level=false` in `config/vision.json`).
- **Kein Kamerabild / `VIDEOIO(DSHOW): backend is generally available but can't be
  used to capture by index`:** Eine andere Anwendung hält die Kameras exklusiv.
  Auf diesem System war das `autodarts-desktop.exe`. Windows zeigt die Geräte
  weiterhin als *OK* an, DirectShow kann sie aber nicht öffnen. **autodarts-desktop
  beenden, bevor dieses Programm gestartet wird.** Danach öffnen alle drei
  Kameras sofort wieder. `Get-Process autodarts-desktop` prüft, ob es noch läuft.
- **Dunkles Kamerabild:** `config/vision.json` → `auto_level` und `target_luma`
  prüfen. Gemessen wurden mit `exposure=-6` nur 22–43/255, mit automatisch
  gewähltem `exposure=-4` rund 128–132/255. Der aktuelle Wert steht im Tab
  *Kalibrierung* unter **Diagnose**.
- **Kein Kamerabild:** `tests/camera_probe.py` ausführen. Wenn DSHOW OK meldet,
  aber die UI leer bleibt, Browser neu laden und `/api/frame/cam_top.jpg` direkt öffnen.
- **Falsche Treffer:** Kalibrierung pro Kamera wiederholen, dann Hintergrund neu lernen.
- **Doppelte Würfe:** `cooldown_frames` erhöhen oder *Detektor zurücksetzen* klicken.
- **Kein Dart erkannt:** Zuerst prüfen, ob unter *Kalibrierung → Diagnose* bei
  allen drei Kameras *Kalibrierung OK* und *Baseline bereit* steht. Ohne
  Homografie werden gar keine Würfe erzeugt (`calibrated: []` in
  `/api/snapshot`). Danach `Hintergrund neu lernen`. Erst wenn weiterhin nichts
  erkannt wird: `min_cameras` vorübergehend auf 1 setzen und prüfen, ob mindestens
  eine Kamera den Dart sieht; danach wieder auf 2 setzen.
- **Audio stumm:** `audio.enabled` in `config/settings.json` prüfen und im Tab
  *Kalibrierung* auf **Audio-Test** klicken. Läuft kein Voice-Pack, steht im
  Log `Voice-Pack ... geladen`; fehlt die Zeile, stimmt `audio.voice_dir` bzw.
  `audio.voice_pack` nicht. Ohne Pack nutzt der Server pyttsx3, der Browser
  zusätzlich die lokale SpeechSynthesis.
- **Wurf wird nicht gewertet / „Kein aktives Match":** Früher ging nach jedem
  Server-Neustart das aktive Match verloren und `add_throw()` lehnte alle Darts
  ab. Das letzte laufende Match wird jetzt automatisch geladen; alternativ
  `POST /api/match/resume` aufrufen oder in der UI ein neues Match starten.
- **Wurf-Request hängt mehrere Sekunden:** Die lokale Sprachausgabe (pyttsx3 /
  Windows-SAPI) blockierte früher den API-Thread (`runAndWait()` in `speak()`).
  Sie läuft jetzt in einem eigenen Daemon-Thread; der Wurf wird sofort gespeichert.
- **Nur der erste Dart wird gezählt:** Der Detektor blieb früher dauerhaft in
  `STUCK`, weil das Entnehmen nur über die globale Bewegung erkannt wurde. Jetzt
  wird jeder **neue** Dart zusätzlich gewertet, auch wenn die vorherigen noch
  stecken; bereits gewertete Positionen werden nicht erneut gezählt. Ein
  Wurf-Durchgang besteht aus drei Darts, die im Board bleiben dürfen (werfen →
  werten → nächster Dart). Nach dem dritten Dart wechselt der Gegner. Erst beim
  Entnehmen fällt der Detektor auf `IDLE` zurück. Wird ein steckender Dart
  versehentlich ein zweites Mal gewertet, hilft *Wurf rückgängig* und danach
  *Hintergrund neu lernen*.
- **Wurf in der Liste, aber Scoreboard steht:** Früher wurde nach `throw` kein
  `state`-Event gesendet. Der Wurf lag zwar in der DB und erschien im Log, die
  Punkte blieben aber bis zum nächsten Manual-Event alt. Die Engine sendet jetzt
  nach jedem Wurf `state`.
- **Kalibrierungswarnung/Erkennungsstatus bleibt hängen:** Ein vertippter DOM-
  Selektor (`#ai-average` statt `#bot-average`) ließ den WebSocket-`hello`-
  Handler abbrechen. Beide Anzeigen aktualisieren sich jetzt zuverlässig;
  `tests/test_project.py::TestWebUI` verhindert tote Selektoren.
- **Port belegt:** `start.bat --port 8080` verwenden.

## Tests

```powershell
selftest.bat
```

Die Tests nutzen temporäre SQLite-Dateien und benötigen keine Kameras und kein
Netzwerk. Sie decken Board-Klassifikation, Homografie, Fusion, DB/CRUD,
Replay-Korrektur, Bust-Flags, alle Spielmodi, Statistik, FastAPI/WebSocket und
die komplette Detektionskette mit einem synthetischen Dart ab.
