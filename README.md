# Abfahrtsmonitor – E-Ink Anzeigetafel für den Flur

Ein Echtzeit-Abfahrtsmonitor für öffentliche Verkehrsmittel (ÖPNV) auf einem E-Ink Display, kombiniert mit Wetter- und Kalenderanzeige.

## Features

- **Aktuelle Uhrzeit & Datum**: Wochentag, Datum, Kalenderwoche
- **Echtzeitwetter**: Aktuelles Wetter mit Icon und Temperatur (OpenWeatherMap API)
- **ÖPNV-Abfahrten**: Live-Abfahrtszeiten in zwei Spalten (z.B. Stadteinwärts & Stadtauswärts)
  - Spalten: Linie | Richtung | Minuten bis Abfahrt | Uhrzeit
- **7-Tage Wettervorhersage**: Spaltenweise Tagesübersicht mit Min-/Max-Temperatur und Regenwahrscheinlichkeit
- **Smart Day/Night Mode**: Automatischer Wechsel zwischen Dark-Mode (Tag) und Light-Mode (Nacht) basierend auf Sonnenauf-/-untergang, oder manuell erzwingbar

## Hardware-Anforderungen

- **Raspberry Pi 4 Model B** (oder neuer)
- **Waveshare 7.5" E-Paper HAT V2** (800x480px, schwarz/weiß)
- **SPI-Verbindung** (`/dev/spidev0.0`)
- **Internet-Verbindung** (für API-Abfragen)

## Installation

### 1. Abhängigkeiten installieren

```bash
sudo apt-get update
sudo apt-get install python3-pip python3-dev python3-pil libc6 libjasper1 libatlas-base-dev libjasper-dev
pip3 install -r requirements.txt
```

### 2. SPI aktivieren

Falls noch nicht aktiviert:

```bash
sudo raspi-config
# Interface Options > SPI > Yes
sudo reboot
```

### 3. Konfiguration anpassen

Bearbeite `config.json`:

```json
{
    "vvo_stop_id": "33000146",           # Deine ÖPNV-Haltestellen-ID
    "weather_latitude": 51.05,           # Breitengrad für Wetterabfrage
    "weather_longitude": 13.74,          # Längengrad für Wetterabfrage
    "design": "auto"                     # "auto", "light" oder "dark"
}
```

**Wie finde ich meine Haltestellen-ID?**

- Für Deutschland (VVO/DVB): https://webapi.vvo-online.de/dm?stopid=YOUR_ID&format=json
- Die ID sollte eine 8-stellige Zahl sein. Beispiel: Dresden Hauptbahnhof = `33000146`

**Wetterkoordinaten finden:**

- Nutze Google Maps: Rechtsklick → Koordinaten kopieren
- Oder: https://latlong.net

### 4. Starten

```bash
python3 main.py
```

Oder im Debug-Modus (keine echte Hardware nötig):

```bash
python3 main.py --debug
```

## Kommandozeilenargumente

| Argument | Effekt |
|----------|--------|
| `--debug` | Debug-Modus: API-Fehler werden simuliert, kein echtes Display nötig |
| `-light` | Erzwingt Light-Mode (weißer Hintergrund, schwarze Schrift) |
| `-dark` | Erzwingt Dark-Mode (schwarzer Hintergrund, weiße Schrift) |

### Beispiele

```bash
# Normalbetrieb mit automatischem Tag/Nacht-Wechsel
python3 main.py

# Debug-Modus (kein Display nötig)
python3 main.py --debug

# Immer Light-Mode
python3 main.py -light

# Immer Dark-Mode
python3 main.py -dark
```

## Konfigurationsdatei (`config.json`)

| Feld | Beschreibung | Beispiel |
|------|-------------|---------|
| `vvo_stop_id` | ÖPNV-Haltestellen-ID | `"33000146"` |
| `weather_latitude` | Breitengrad | `51.05` |
| `weather_longitude` | Längengrad | `13.74` |
| `design` | Farbmodus: `"auto"`, `"light"` oder `"dark"` | `"auto"` |

## APIs und Dienste

Das Projekt nutzt folgende externe APIs:

### VVO (Verkehrsverbund Oberelbe) / DVB (Dresdner Verkehrsbetriebe)

- **Endpunkt**: `https://webapi.vvo-online.de/dm`
- **Authentifizierung**: Keine
- **Daten**: Echtzeit-Abfahrtszeiten
- **Rate Limit**: ~30 Anfragen/Minute (großzügig)

### Open-Meteo (Kostenlos)

- **Endpunkt**: `https://api.open-meteo.com/v1/forecast`
- **Authentifizierung**: Keine
- **Daten**: Aktuelle Temperatur, Wetter-Codes, 7-Tage Vorhersage
- **Rate Limit**: 10.000 Anfragen/Tag (großzügig)
- **Vorteile**: Kostenlos, keine API-Keys, DSGVO-konform

## Abruf-Intervalle

Das Programm optimiert den API-Zugriff:

| Daten | Intervall (OK) | Intervall (Fehler) |
|-------|---|---|
| Abfahrtszeiten | 30 Sekunden | 30 Sekunden |
| Wetter | 1 Stunde | 10 Minuten |
| Vorhersage | 1 Stunde | 10 Minuten |

Falls ein API-Abruf fehlschlägt, wird das Intervall auf 10 Minuten reduziert, um schneller zu reagieren.

## Dateistruktur

```
.
├── main.py                    # Hauptprogramm
├── config.json               # Konfiguration
├── requirements.txt          # Python-Abhängigkeiten
├── README.md                 # Diese Datei
├── screen.png               # Letzter Screenshot
├── lib/                      # Display-Treiber
│   └── waveshare_epd/
│       ├── epd7in5_V2.py    # Waveshare 7.5" V2 Treiber
│       ├── DEV_Config_*.so   # Binary-Abhängigkeiten
│       └── ...
├── pic/                      # Schriften
│   ├── DSEG7Classic-Regular.ttf  # Digitale Uhr-Schrift
│   ├── Font.ttc              # Hauptschrift
│   └── Font-Bold.ttf         # Fettdruck-Schrift
└── weather_icons_outline/    # Wetter-Icons
    ├── 01d.png               # Sonnig (Tag)
    ├── 01n.png               # Klare Nacht
    ├── ...                   # Weitere WMO-Codes
    └── Raindrops*.png        # Regenindikator
```

## Troubleshooting

### "ModuleNotFoundError: No module named 'waveshare_epd'"

**Ursache**: `lib/` Verzeichnis fehlt oder Pfad ist falsch

**Lösung**:
```bash
ls -la lib/waveshare_epd/
# Sollte epd7in5_V2.py, epdconfig.py, etc. zeigen
```

### "Konnte sich nicht mit API verbinden"

**Ursache**: Internet-Verbindung nicht stabil

**Lösung**:
- WLAN-Signal prüfen: `nmcli connection show`
- Manuell testen: `curl https://api.open-meteo.com/v1/forecast`

### Display zeigt alte Informationen

**Ursache**: Partial Update hat "Geister" hinterlassen

**Lösung**: Das Programm macht täglich um 04:00 Uhr einen Full-Refresh. Oder manuell neustarten:
```bash
pkill -f "python3 main.py"
python3 main.py
```

### Light-Mode / Dark-Mode wechselt nicht automatisch

**Ursache**: Sonnendaten konnten nicht abgerufen werden

**Lösung**:
- Koordinaten in `config.json` prüfen
- Manuell erzwingen: `python3 main.py -dark`

## Performance & Power

- **CPU-Last**: <5% im Idle
- **RAM-Nutzung**: ~40-50 MB
- **Netzwerk**: ~50KB pro Stunde
- **Display-Updates**: ~0,5W pro Refresh (nur während Änderung)

## Lizenz

MIT

## Autor

Entwickelt für einen Raspberry Pi 4 mit Waveshare 7.5" E-Ink Display als Abfahrtsmonitor für den Flur.
