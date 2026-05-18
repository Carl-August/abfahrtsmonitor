#!/usr/bin/python3
# Abfahrtsmonitor – E-Ink Anzeigetafel für öffentliche Verkehrsmittel
# Siehe README.md für vollständige Dokumentation

import sys, os, time, requests, re, logging, argparse, json
from datetime import datetime, timedelta, timezone
from PIL import Image, ImageDraw, ImageFont, ImageOps

# ---- Logging ----
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
log = logging.getLogger(__name__)

# ---- Kommandozeilenargumente ----
parser = argparse.ArgumentParser()
parser.add_argument('--debug', action='store_true',
                    help='Debug-Modus: Zeigt Fehlerzustände ohne echten API-Ausfall')
parser.add_argument('-light', action='store_true', help='Startet im Light-Mode (weißer Hintergrund)')
parser.add_argument('-dark',  action='store_true', help='Startet im Dark-Mode (schwarzer Hintergrund)')

args = parser.parse_args()
DEBUG_MODE = args.debug

if DEBUG_MODE:
    log.info("=== DEBUG-MODUS AKTIV: API-Abfragen werden durch Fehlerzustände ersetzt ===")

# ---- Farbmodus-Konfiguration ----
# -light / -dark erzwingen den Modus dauerhaft.
# Ohne Flag: automatischer Wechsel – tagsüber Dark, nachts Light.
if args.light and args.dark:
    log.warning("Sowohl -light als auch -dark angegeben – verwende Light-Mode.")
    COLOR_MODE_FORCED = "light"
elif args.light:
    COLOR_MODE_FORCED = "light"
    log.info("=== LIGHT-MODE erzwungen (weißer Hintergrund, schwarze Schrift) ===")
elif args.dark:
    COLOR_MODE_FORCED = "dark"
    log.info("=== DARK-MODE erzwungen (schwarzer Hintergrund, weiße Schrift) ===")
else:
    COLOR_MODE_FORCED = None  # automatischer Modus
    log.info("=== AUTO-MODUS: Dark tagsüber, Light nachts (Sonnenauf-/-untergang) ===")

# Globale Farbwerte – werden durch apply_color_mode() gesetzt
BLACK        = 0
WHITE        = 255
BG_COLOR     = 0      # Hintergrundfarbe (wird von apply_color_mode gesetzt)
FG_COLOR     = 255    # Vordergrundfarbe/Text (wird von apply_color_mode gesetzt)
IS_LIGHT_MODE = False

# Sonnenauf-/-untergang (werden stündlich via fetch_weather aktualisiert)
sunrise_time = None
sunset_time  = None


def apply_color_mode(light: bool):
    """Setzt die Farbwerte basierend auf Light/Dark-Mode.
    
    - BG_COLOR: Hintergrundfarbe (0=schwarz, 255=weiß)
    - FG_COLOR: Vordergrundfarbe/Text (0=schwarz, 255=weiß)
    - BLACK/WHITE: PIL-Rohdaten (immer 0/255 für 1-Bit-Images)
    """
    global BG_COLOR, FG_COLOR, BLACK, WHITE, IS_LIGHT_MODE
    IS_LIGHT_MODE = light
    BLACK = 0
    WHITE = 255
    
    if light:
        # Light-Mode: weißer Hintergrund, schwarzer Text
        BG_COLOR = WHITE  # 255 = weiß
        FG_COLOR = BLACK  # 0 = schwarz
    else:
        # Dark-Mode: schwarzer Hintergrund, weißer Text
        BG_COLOR = BLACK  # 0 = schwarz
        FG_COLOR = WHITE  # 255 = weiß


def update_color_mode() -> bool:
    """
    Prüft anhand von Sonnenauf-/-untergang ob der Modus gewechselt werden soll.
    Gibt True zurück wenn ein Moduswechsel stattgefunden hat (→ Full-Refresh nötig).
    Wird ignoriert wenn COLOR_MODE_FORCED gesetzt ist.
    """
    global sunrise_time, sunset_time

    if COLOR_MODE_FORCED is not None:
        return False  # Modus ist manuell fixiert

    if sunrise_time is None or sunset_time is None:
        # Noch keine Sonnendaten → Dark-Mode als sicherer Fallback
        if IS_LIGHT_MODE:
            log.info("→ Fallback zu DARK-MODE (keine Sonnendaten)")
            apply_color_mode(False)
            return True
        return False

    now    = datetime.now().time()
    is_day = sunrise_time <= now <= sunset_time

    if is_day and IS_LIGHT_MODE:
        log.info(f"→ Wechsel zu DARK-MODE  (Tag, Sonnenaufgang {sunrise_time})")
        apply_color_mode(False)
        return True
    elif not is_day and not IS_LIGHT_MODE:
        log.info(f"→ Wechsel zu LIGHT-MODE (Nacht, Sonnenuntergang {sunset_time})")
        apply_color_mode(True)
        return True
    return False


# Initialen Modus anwenden
if COLOR_MODE_FORCED == "light":
    apply_color_mode(True)
elif COLOR_MODE_FORCED == "dark":
    apply_color_mode(False)
else:
    # Auto-Modus: Starte mit Light-Mode (nachts), wird nach fetch_weather() korrigiert
    apply_color_mode(True)
    log.info("Auto-Modus: Startet mit LIGHT-MODE, wird nach Sonnendaten angepasst")

# ---- Konfiguration laden ----
config_path = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'config.json')
try:
    with open(config_path, 'r') as f:
        config = json.load(f)
    log.info(f"Konfiguration geladen: {config_path}")
except FileNotFoundError:
    log.critical(f"config.json nicht gefunden unter {config_path}")
    sys.exit(1)
except json.JSONDecodeError as e:
    log.critical(f"config.json ist ungültiges JSON: {e}")
    sys.exit(1)

# Config-Werte extrahieren mit Defaults/Validierung
vvo_stop_id = config.get('vvo_stop_id')
weather_latitude = config.get('weather_latitude')
weather_longitude = config.get('weather_longitude')

if not vvo_stop_id:
    log.critical("config.json: 'vvo_stop_id' ist erforderlich")
    sys.exit(1)
if weather_latitude is None or weather_longitude is None:
    log.critical("config.json: 'weather_latitude' und 'weather_longitude' sind erforderlich")
    sys.exit(1)

# ---- API ----
VVO_JSON_URL       = f"https://webapi.vvo-online.de/dm?stopid={vvo_stop_id}&format=json"
OPEN_METEO_URL     = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_LAT     = weather_latitude
OPEN_METEO_LON     = weather_longitude
WEEKDAYS_DE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]

log.info(f"VVO Stop-ID: {vvo_stop_id}")
log.info(f"Wetter-Koordinaten: ({weather_latitude}, {weather_longitude})")

# Millisekunden-Timestamp aus VVO /Date(...)/-Format extrahieren.
# Das VVO-Format ist /Date(1778695740000-0000)/ – der Zeitzonenoffset
# nach dem Bindestrich wird ignoriert, nur die führenden Ziffern zählen.
_VVO_DATE_RE = re.compile(r'/Date\((\d+)')


# ---- Pfade & Bibliotheken ----
base_dir = os.path.dirname(os.path.realpath(__file__))
libdir   = os.path.join(base_dir, 'lib')
picdir   = os.path.join(base_dir, 'pic')

# WICHTIG: Erst den Pfad hinzufügen
if os.path.exists(libdir):
    sys.path.append(libdir)
    log.info(f"Lib-Pfad geladen: {libdir}")
else:
    log.error(f"VERZEICHNIS NICHT GEFUNDEN: {libdir}")

# ---- Initialisierung (Hardware oder Dummy) ----
if not DEBUG_MODE:
    try:
        # Jetzt erst importieren, nachdem sys.path angepasst wurde
        from waveshare_epd import epd7in5_V2
        epd = epd7in5_V2.EPD()
        log.info("Display wird initialisiert...")
        epd.init()
        epd.Clear() 
        epd.init_part()
    except ImportError as e:
        log.critical(f"Konnte waveshare_epd nicht importieren. Ist der 'lib' Ordner im Projektverzeichnis? Fehler: {e}")
        sys.exit(1)
else:
    class _DebugEPD:
        width, height = 800, 480
        def getbuffer(self, img): return img
        def display_Partial(self, *args): pass
        def display(self, *args): pass
        def init_part(self): pass
    epd = _DebugEPD()

WIDTH, HEIGHT = epd.width, epd.height

# ---- Layout ---- 
# Datum-Box oben links (y=0..80)
DATE_BOX_X = 10
DATE_BOX_Y = 10
DATE_BOX_W = 150
DATE_BOX_H = 65

# Uhrzeit mittig oben
CLOCK_Y = 20

# Wetter oben rechts
WEATHER_POS = (WIDTH - 190, 10)

# Abfahrtstabelle: volle Breite, y=80..280
TABLE_Y       = 130
TABLE_H       = 200
#                  Linie  Richtung  Minuten  Uhrzeit   => 400px je Seite
TABLE_COL_W   = [40, 180, 80, 100]
TABLE_LEFT_X  = 0
TABLE_RIGHT_X = 400

# 7-Tage Wettervorhersage: volle Breite, y=280..480
DAILY_Y = 340
DAILY_H = 140

# Abruf-Intervalle (Sekunden): kurz bei Fehler, normal bei Erfolg
WEATHER_INTERVAL_OK    = 3600   # 1h
WEATHER_INTERVAL_ERR   =  600   # 10min
FORECAST_INTERVAL_OK   = 3600
FORECAST_INTERVAL_ERR  =  600

MAX_ROWS = 5


# ---- Fonts ----
font_clock     = ImageFont.truetype(os.path.join(picdir, 'DSEG7Classic-Regular.ttf'), 60)
font_table     = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 26)
font_table_dir = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 16)
font_dseg_bold = ImageFont.truetype(os.path.join(picdir, 'Font-Bold.ttf'), 26)
font_subheader = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 24)
font_temp      = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 50)
font_date      = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 20)
font_small     = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 18)

# ---------------------------------------------------------------------------
# Icon-Hilfsfunktionen
# ---------------------------------------------------------------------------
def process_icon_for_mode(img, size):
    """Invertiert Icons nur im Light Mode, damit sie sichtbar bleiben."""
    if img.mode == 'RGBA':
        # Hintergrund passend zum Modus erstellen
        bg_color = (255, 255, 255) if IS_LIGHT_MODE else (0, 0, 0)
        bg = Image.new("RGB", img.size, bg_color)
        bg.paste(img, mask=img.getchannel("A"))
        img = bg.convert("L")
    else:
        img = img.convert("L")

    # Icons sind meist weiß auf transparent. Im Light-Mode (Weißer Hintergrund) 
    # müssen sie schwarz werden -> also invertieren.
    if IS_LIGHT_MODE:
        img = ImageOps.invert(img)
    
    return img.convert("1").resize((size, size))

def load_forecast_icon(icon_name, size):
    try:
        path = os.path.join(base_dir, "weather_icons_outline", f"{icon_name}.png")
        if not os.path.exists(path): return None
        return process_icon_for_mode(Image.open(path), size)
    except: return None

def load_raindrop_icon(rain_pct, size=20):
    thresholds = [0, 25, 50, 75, 100]
    nearest = min(thresholds, key=lambda t: abs(t - rain_pct))
    return load_forecast_icon(f"Raindrops{nearest}", size)

def wmo_to_icon(wmo_code):
    """
    Mappt WMO-Wettercodes (Open-Meteo) auf vorhandene OWM-Icon-Dateinamen.
    Verwendet Tag- oder Nacht-Icons abhängig von Sonnenauf-/-untergang.
    """
    global sunrise_time, sunset_time
    now = datetime.now().time()
    if sunrise_time and sunset_time:
        is_day = sunrise_time <= now <= sunset_time
    else:
        is_day = True  # Fallback: tagsüber
    suffix = "d" if is_day else "n"

    if wmo_code == 0:
        return f"01{suffix}"
    elif wmo_code in (1, 2):
        return f"02{suffix}"
    elif wmo_code == 3:
        return f"04{suffix}"
    elif wmo_code in (45, 48):
        return f"50{suffix}"
    elif wmo_code in (51, 53, 55, 56, 57):
        return f"09{suffix}"
    elif wmo_code in (61, 63, 65, 66, 67):
        return f"10{suffix}"
    elif wmo_code in (80, 81, 82):
        return f"09{suffix}"
    elif wmo_code in (71, 73, 75, 77, 85, 86):
        return f"13{suffix}"
    elif wmo_code in (95, 96, 99):
        return f"11{suffix}"
    return f"03{suffix}"

def fetch_weather_icon(icon_name):
    # Nutzt jetzt auch die zentrale process-Logik
    return load_forecast_icon(icon_name, 100)

# ---------------------------------------------------------------------------
# Zeichenfunktionen
# ---------------------------------------------------------------------------

def draw_weather_error(draw, next_fetch_ts):
    """Zeigt Fehlermeldung im Wetter-Bereich mit Uhrzeit der nächsten Abfrage."""
    next_time = datetime.fromtimestamp(next_fetch_ts).strftime("%H:%M:%S")
    box_x = WEATHER_POS[0] - 20
    # Wetter-Box komplett schwarz
    draw.rectangle((box_x, WEATHER_POS[1] - 10,
                    WIDTH - 1, WEATHER_POS[1] + 80), fill=BG_COLOR)
    # Text linksbündig innerhalb der Box (leicht eingerückt vom Box-Rand)
    wx = box_x + 5
    draw.text((wx, WEATHER_POS[1] + 2),  "Kein",         font=font_date, fill=FG_COLOR)
    draw.text((wx, WEATHER_POS[1] + 22), "Internet",     font=font_date, fill=FG_COLOR)
    draw.text((wx, WEATHER_POS[1] + 42), f"~{next_time}", font=font_date, fill=FG_COLOR)

def draw_date(draw, now):
    weekday  = WEEKDAYS_DE[now.weekday()]
    date_str = now.strftime("%d.%m.%Y")
    kw       = now.isocalendar()[1]

    draw.rectangle((DATE_BOX_X, DATE_BOX_Y,
                    DATE_BOX_X + DATE_BOX_W, DATE_BOX_Y + DATE_BOX_H), fill=BG_COLOR)
    draw.text((DATE_BOX_X + 10, DATE_BOX_Y + 5),  weekday,     font=font_date, fill=FG_COLOR)
    draw.text((DATE_BOX_X + 10, DATE_BOX_Y + 27), date_str,    font=font_date, fill=FG_COLOR)
    draw.text((DATE_BOX_X + 10, DATE_BOX_Y + 49), f"KW {kw}", font=font_date, fill=FG_COLOR)

def clock_center_with_margins(draw, text, font, left_margin=170, right_margin=170):
    cw   = WIDTH - left_margin - right_margin
    bbox = draw.textbbox((0, 0), text, font=font)
    return left_margin + (cw - (bbox[2] - bbox[0])) // 2, CLOCK_Y

def ellipsize_text(draw, text, font, max_width):
    if not text:
        return text
    for k, v in {"Hauptbahnhof, weiter als": "Hbf, w.a."}.items():
        text = text.replace(k, v)
    bbox = draw.textbbox((0, 0), text, font=font)
    if bbox[2] - bbox[0] <= max_width:
        return text
    for i in range(len(text), 0, -1):
        cut  = text[:i].rstrip() + "..."
        bbox = draw.textbbox((0, 0), cut, font=font)
        if bbox[2] - bbox[0] <= max_width:
            return cut
    return "..."

def compute_wait_text(dep_utc_s):
    """Berechnet wait_text live aus dem gespeicherten UTC-Timestamp."""
    secs_left = dep_utc_s - datetime.now(tz=timezone.utc).timestamp()
    if secs_left < 60:
        return "JETZT"
    return f"{int(secs_left // 60)}min"

def draw_table(draw, x_start, subheader, data, side):
    global last_row_count_left, last_row_count_right

    col_widths  = TABLE_COL_W              
    total_w     = sum(col_widths)          
    x_end       = x_start + total_w

    header_h    = 28
    data_h      = TABLE_H - header_h      
    row_height  = data_h // MAX_ROWS       

    y_header    = TABLE_Y
    y_data      = TABLE_Y + header_h

    rows      = min(len(data), MAX_ROWS) if data else 0

    if data is None:
        if side == "left":
            next_fetch = (datetime.now() + timedelta(seconds=30)).strftime("%H:%M:%S")
            msg1 = "Keine Verbindung"
            msg2 = f"Daten folgen um {next_fetch}"
            # Beide Tabellenbereiche loeschen
            draw.rectangle((0, TABLE_Y, WIDTH, TABLE_Y + TABLE_H), fill=BG_COLOR)
            # Ueberschriften neu zeichnen
            draw.text((TABLE_LEFT_X  + 5, TABLE_Y + 2), "Stadteinwärts", font=font_subheader, fill=FG_COLOR)
            draw.text((TABLE_RIGHT_X + 5, TABLE_Y + 2), "Stadtauswärts", font=font_subheader, fill=FG_COLOR)
            # Fehlermeldung ueber volle Breite zentrieren
            for i, msg in enumerate([msg1, msg2]):
                bbox = draw.textbbox((0, 0), msg, font=font_small)
                mw = bbox[2] - bbox[0]
                draw.text((WIDTH // 2 - mw // 2, y_data + 20 + i * 28),
                          msg, font=font_small, fill=FG_COLOR)
            last_row_count_left  = 0
            last_row_count_right = 0
        # side == "right": linker Call hat bereits alles gezeichnet, nichts tun
        return

    draw.rectangle((x_start, TABLE_Y, x_end, TABLE_Y + TABLE_H), fill=BG_COLOR)
    draw.text((x_start + 5, y_header + 2), subheader, font=font_subheader, fill=FG_COLOR)

    for idx in range(rows):
        row         = data[idx]
        # row[3] ist dep_utc_s (float); wait_text wird live beim Zeichnen berechnet
        wait_text   = compute_wait_text(row[3])
        display_row = [row[0], row[1], wait_text, row[2]]  
        yy          = y_data + idx * row_height

        draw.rectangle((x_start, yy, x_end, yy + row_height), fill=BG_COLOR)

        pad      = 4
        baseline = yy + row_height - pad
        ft_bbox  = draw.textbbox((0, 0), "Ag", font=font_table)
        ftd_bbox = draw.textbbox((0, 0), "Ag", font=font_table_dir)
        y_t      = baseline - (ft_bbox[3]  - ft_bbox[1])
        y_td     = baseline - (ftd_bbox[3] - ftd_bbox[1])

        for i, cell in enumerate(display_row):
            cell_x = x_start + sum(col_widths[:i])

            if i == 0:   # LINIE -> Jetzt in DSEG Bold
                draw.text((cell_x + 5, y_t), cell, font=font_dseg_bold, fill=FG_COLOR)
            
            elif i == 1: # RICHTUNG -> Bleibt Standard
                cell = ellipsize_text(draw, cell, font_table_dir, col_widths[i] - 10)
                draw.text((cell_x + 5, y_td), cell, font=font_table_dir, fill=FG_COLOR)
            
            elif i == 2: # MINUTEN
                right_edge = cell_x + col_widths[i] - 5
                if cell != "JETZT":
                    num = cell.replace("min", "")
                    num_w = draw.textbbox((0, 0), num, font=font_dseg_bold)[2] - draw.textbbox((0, 0), num, font=font_dseg_bold)[0]
                    min_w = draw.textbbox((0, 0), "min", font=font_table_dir)[2] - draw.textbbox((0, 0), "min", font=font_table_dir)[0]
                    min_x = right_edge - min_w
                    num_x = min_x - num_w - 5
                    draw.text((num_x, y_t), num, font=font_dseg_bold, fill=FG_COLOR)
                    draw.text((min_x, y_td), "min", font=font_table_dir, fill=FG_COLOR)
                else:
                    jetzt_w = draw.textbbox((0, 0), "JETZT", font=font_dseg_bold)[2] - draw.textbbox((0, 0), "JETZT", font=font_dseg_bold)[0]
                    draw.text((right_edge - jetzt_w, y_t), "JETZT", font=font_dseg_bold, fill=FG_COLOR)
            
            elif i == 3: # UHRZEIT -> Bleibt Standard
                draw.text((cell_x + 5, y_t), cell, font=font_table, fill=FG_COLOR)

    if side == "left":
        last_row_count_left  = rows
    else:
        last_row_count_right = rows

def draw_daily_forecast(partial_img, draw, daily_data, next_fetch_ts=None):
    ICON_SIZE = 50

    x = 0
    y = DAILY_Y
    w = WIDTH    
    h = DAILY_H  

    draw.rectangle((x, y, x + w, y + h), fill=BG_COLOR)
    if not daily_data:
        # Fehlermeldung im Vorhersage-Bereich
        font_err = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 18)
        draw.line([(0, y), (w, y)], fill=FG_COLOR, width=1)
        msg1 = "Keine Vorhersage"
        if next_fetch_ts:
            next_time = datetime.fromtimestamp(next_fetch_ts).strftime("%H:%M")
            msg2 = f"Nächster Versuch: {next_time}"
        else:
            msg2 = "Keine Verbindung"
        for i, msg in enumerate([msg1, msg2]):
            bbox = draw.textbbox((0, 0), msg, font=font_err)
            mw = bbox[2] - bbox[0]
            draw.text((w // 2 - mw // 2, y + 20 + i * 28), msg, font=font_err, fill=FG_COLOR)
        return

    font_fc       = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 16)
    font_fc_small = ImageFont.truetype(os.path.join(picdir, 'Font.ttc'), 13)

    num_cols = min(len(daily_data), 7)
    col_w    = w // num_cols   

    row_h = h // 4   

    draw.line([(0, y), (w, y)], fill=FG_COLOR, width=1)

    for i, day in enumerate(daily_data[:num_cols]):
        cx       = x + i * col_w
        center_x = cx + col_w // 2

        if i > 0:
            draw.line([(cx, y + 2), (cx, y + h - 2)], fill=FG_COLOR, width=1)

        def centered_text(text, font, row_idx, _cx=center_x):
            ry   = y + row_idx * row_h
            bbox = draw.textbbox((0, 0), text, font=font)
            tw   = bbox[2] - bbox[0]
            th   = bbox[3] - bbox[1]
            draw.text((_cx - tw // 2, ry + (row_h - th) // 2),
                      text, font=font, fill=FG_COLOR)

        def paste_icon_at(icon, ix, row_idx):
            ry     = y + row_idx * row_h
            iw, ih = icon.size
            partial_img.paste(icon, (ix, ry + (row_h - ih) // 2))

        label = "Heute" if i == 0 else day['day_label']
        centered_text(label, font_table, 0)

        max_txt = f"{day['temp_max']}°"
        min_txt = f"{day['temp_min']}°"
        mb      = draw.textbbox((0, 0), max_txt, font=font_fc)
        mw      = mb[2] - mb[0]
        mh      = mb[3] - mb[1]
        sb      = draw.textbbox((0, 0), min_txt, font=font_fc_small)
        sw      = sb[2] - sb[0]
        sh      = sb[3] - sb[1]
        gap3    = 6
        total_t = mw + gap3 + sw
        tx      = center_x - total_t // 2
        ry1_t   = y + 1 * row_h
        draw.text((tx,             ry1_t + (row_h - mh) // 2), max_txt, font=font_fc,       fill=FG_COLOR)
        draw.text((tx + mw + gap3, ry1_t + (row_h - sh) // 2), min_txt, font=font_fc_small, fill=FG_COLOR)

        codes = day.get('icon_codes', [])
        ic1   = load_forecast_icon(codes[0], ICON_SIZE) if len(codes) > 0 else None
        ic2   = load_forecast_icon(codes[1], ICON_SIZE) if len(codes) > 1 else ic1

        gap2        = 2
        total_icons = ICON_SIZE * 2 + gap2
        left_icon_x = center_x - total_icons // 2

        if ic1:
            paste_icon_at(ic1, left_icon_x, 2)
        if ic2:
            paste_icon_at(ic2, left_icon_x + ICON_SIZE + gap2, 2)

        drop    = load_raindrop_icon(day['rain_pct'], size=20)
        pct_txt = f"{day['rain_pct']}%"
        pb      = draw.textbbox((0, 0), pct_txt, font=font_fc_small)
        pw      = pb[2] - pb[0]
        ph      = pb[3] - pb[1]
        ry3     = y + 3 * row_h
        if drop:
            dw, dh = drop.size
            gap    = 4
            total  = dw + gap + pw
            ix     = center_x - total // 2
            dy_    = ry3 + (row_h - dh) // 2
            partial_img.paste(drop, (ix, dy_))
            draw.text((ix + dw + gap, ry3 + (row_h - ph) // 2),
                      pct_txt, font=font_fc_small, fill=FG_COLOR)
        else:
            centered_text(pct_txt, font_fc_small, 3)

# ---------------------------------------------------------------------------
# Datenabruf
# ---------------------------------------------------------------------------

def fetch_weather():
    global sunrise_time, sunset_time
    if DEBUG_MODE:
        log.info("[DEBUG] fetch_weather -> gibt None zurueck (simuliert Verbindungsfehler)")
        return None, None
    try:
        r = requests.get(OPEN_METEO_URL, params={
            'latitude':      OPEN_METEO_LAT,
            'longitude':     OPEN_METEO_LON,
            'current':       'temperature_2m,weather_code',
            'daily':         'sunrise,sunset',
            'timezone':      'Europe/Berlin',
            'forecast_days': 1,
        }, timeout=10)
        r.raise_for_status()
        data = r.json()

        try:
            sunrise_str  = data['daily']['sunrise'][0]
            sunset_str   = data['daily']['sunset'][0]
            sunrise_time = datetime.fromisoformat(sunrise_str).time()
            sunset_time  = datetime.fromisoformat(sunset_str).time()
            log.info(f"Sonnenaufgang: {sunrise_time}, Sonnenuntergang: {sunset_time}")
            update_color_mode()  # Modus sofort nach Sonnendaten-Update prüfen
        except Exception as e:
            log.warning(f"Sonnenauf-/-untergang nicht parsebar: {e}")

        temp = int(round(data['current']['temperature_2m']))
        wmo  = data['current']['weather_code']
        icon = fetch_weather_icon(wmo_to_icon(wmo))
        return temp, icon
    except Exception as e:
        log.error(f"fetch_weather fehlgeschlagen: {e}")
        return None, None

def fetch_daily_forecast():
    """
    7-Tage Wettervorhersage via Open-Meteo.
    Versucht den Abruf bis zu 3-mal, um WLAN-Aussetzer abzufangen.
    """
    if DEBUG_MODE:
        log.info("[DEBUG] fetch_daily_forecast -> gibt [] zurueck (simuliert Verbindungsfehler)")
        return []
    for attempt in range(3):
        try:
            r = requests.get(OPEN_METEO_URL, params={
                'latitude':    OPEN_METEO_LAT,
                'longitude':   OPEN_METEO_LON,
                'daily':       'weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max',
                'timezone':    'Europe/Berlin',
                'forecast_days': 7,
            }, timeout=10)
            r.raise_for_status()
            data   = r.json()['daily']
            result = []
            for i in range(len(data['time'])):
                from datetime import date as date_type
                day_date  = date_type.fromisoformat(data['time'][i])
                wmo       = data['weather_code'][i]
                icon_name = wmo_to_icon(wmo)
                result.append({
                    'day_label':  WEEKDAYS_DE[day_date.weekday()],
                    'rain_pct':   int(data['precipitation_probability_max'][i] or 0),
                    'icon_codes': [icon_name, icon_name],
                    'temp_max':   int(round(data['temperature_2m_max'][i])),
                    'temp_min':   int(round(data['temperature_2m_min'][i])),
                })
            return result
        except Exception as e:
            log.error(f"fetch_daily_forecast Versuch {attempt+1} fehlgeschlagen: {e}")
            if attempt < 2:
                time.sleep(5)  # 5 Sekunden warten vor dem nächsten Versuch
    return []

def fetch_departures():
    if DEBUG_MODE:
        log.info("[DEBUG] fetch_departures -> gibt None zurueck (simuliert Verbindungsfehler)")
        return None, None
    try:
        r = requests.get(VVO_JSON_URL, timeout=10)
        r.raise_for_status()
        data       = r.json()
        departures = data.get("Departures", [])
        # Lokalzeit des Raspberry Pi (ohne Zeitzonen-Annahmen)
        now_local  = datetime.now()
        # Für Zeitstempel-Vergleich: UTC-Basis der Lokalzeit
        now_utc_ts = datetime.now(tz=timezone.utc).timestamp()
        inw, outw  = [], []

        for dep in departures:
            # Zeitstempel: RealTime bevorzugt, Fallback auf ScheduledTime
            raw_ts = dep.get("RealTime") or dep.get("ScheduledTime", "")
            m = _VVO_DATE_RE.search(raw_ts)
            if not m:
                log.debug(f"Kein Zeitstempel parsebar: {raw_ts!r} – Abfahrt übersprungen")
                continue
            dep_ms    = int(m.group(1))
            dep_utc_s = dep_ms / 1000.0          # Sekunden seit Unix-Epoch (UTC)

            # Verbleibende Sekunden bis zur Abfahrt (Lokalzeit vs. UTC-Timestamp)
            secs_left = dep_utc_s - now_utc_ts

            # Anzeigezeit aus UTC-Timestamp in Lokalzeit umwandeln
            dep_local = datetime.fromtimestamp(dep_utc_s)
            dep_time  = dep_local.strftime("%H:%M")

            line      = dep.get("LineName", "?")
            direction = dep.get("Direction", "?")

            # Plattform-basierte Sortierung: Steig 1 → einwärts, Steig 2 → auswärts
            platform_name = ""
            platform_info = dep.get("Platform")
            if isinstance(platform_info, dict):
                platform_name = str(platform_info.get("Name", "")).strip()
            elif isinstance(platform_info, str):
                platform_name = platform_info.strip()

            # dep_utc_s wird gespeichert; wait_text wird erst beim Zeichnen live berechnet
            row = [line, direction, dep_time, dep_utc_s]

            if platform_name == "1":
                inw.append(row)
            elif platform_name == "2":
                outw.append(row)
            else:
                # Unbekannter Steig: Abfahrt einwärts einreihen als Fallback
                log.debug(f"Unbekannter Steig '{platform_name}' für {line} → {direction}, einwärts eingereiht")
                inw.append(row)

        # Sortierung nach Abfahrts-Timestamp (aufsteigend)
        inw.sort(key=lambda row: row[3])
        outw.sort(key=lambda row: row[3])
        log.info(f"VVO-Abfahrten geladen: {len(inw)} einwärts (Steig 1), {len(outw)} auswärts (Steig 2)")
        return inw[:6], outw[:6]
    except Exception as e:
        log.error(f"fetch_departures fehlgeschlagen: {e}")
        return None, None

# ---------------------------------------------------------------------------
# Gesamt-Neuzeichnung
# ---------------------------------------------------------------------------

def redraw_all(partial, draw, weather, departures, daily_forecast,
               next_weather_ts=None, next_forecast_ts=None):
    temp, icon = weather
    di, do     = departures
    now        = datetime.now()

    draw_date(draw, now)

    # Wetter oben rechts
    draw.rectangle((WEATHER_POS[0] - 20, WEATHER_POS[1] - 10,
                    WIDTH - 1, WEATHER_POS[1] + 80), fill=BG_COLOR)
    if temp is not None:
        if icon:
            partial.paste(icon, WEATHER_POS)
        draw.text((WEATHER_POS[0] + 100, WEATHER_POS[1] + 10), f"{temp}°",
                  font=font_temp, fill=FG_COLOR)
    else:
        _nwts = next_weather_ts if next_weather_ts else (now.timestamp() + WEATHER_INTERVAL_ERR)
        draw_weather_error(draw, _nwts)

    draw_table(draw, TABLE_LEFT_X,  "Stadteinwärts", di, "left")
    draw_table(draw, TABLE_RIGHT_X, "Stadtauswärts", do, "right")

    draw_daily_forecast(partial, draw, daily_forecast, next_fetch_ts=next_forecast_ts)

def do_full_refresh(partial, draw):
    log.info("Nächtlicher Full-Refresh gestartet...")
    epd.init()
    epd.Clear()
    epd.init_part()
    base = Image.new('1', (WIDTH, HEIGHT), BG_COLOR)
    epd.display(epd.getbuffer(base))
    partial.paste(base)
    weather        = fetch_weather()
    departures     = fetch_departures()
    
    # Vorhersage abrufen und bei Erfolg aktualisieren
    new_forecast = fetch_daily_forecast()
    daily_forecast = new_forecast if new_forecast else last_daily_forecast
    
    redraw_all(partial, draw, weather, departures, daily_forecast)
    epd.display_Partial(epd.getbuffer(partial), 0, 0, WIDTH, HEIGHT)
    log.info("Full-Refresh abgeschlossen.")
    return weather, departures, daily_forecast

# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------
# WICHTIG: Im Auto-Modus müssen erst Wetterdaten geholt werden, um sunrise_time/sunset_time zu setzen
# BEVOR das erste Bild gezeichnet wird – sonst ist der Hintergrund falsch!
if COLOR_MODE_FORCED is None:
    log.info("Auto-Modus: Wetterdaten werden vor dem ersten Zeichnen geholt...")
    last_weather = fetch_weather()
    # Nach fetch_weather wird update_color_mode() automatisch Dark-Mode setzen wenn nötig
    update_color_mode()
else:
    last_weather = None  # Wird gleich sowieso überschrieben

base = Image.new('1', (WIDTH, HEIGHT), BG_COLOR)
epd.display(epd.getbuffer(base))
partial = base.copy()
draw    = ImageDraw.Draw(partial)

# Nur wenn Auto-Modus noch nicht geholt hat (würde redundant sein):
if COLOR_MODE_FORCED is not None or last_weather is None:
    last_weather = fetch_weather()

last_departures     = fetch_departures()
last_daily_forecast = fetch_daily_forecast()
now_init            = datetime.now()
last_weather_ts     = now_init.timestamp()
last_departures_ts  = now_init.timestamp()
# Vorhersage um 30 Minuten versetzt, damit Wetter- und Forecast-Abruf
# nie gleichzeitig stattfinden (reduziert Last bei schlechter Verbindung)
last_forecast_ts    = now_init.timestamp() - 1800

# Abruf-Intervalle: bei initialem Fehler sofort auf kurzes Intervall setzen
weather_interval  = WEATHER_INTERVAL_ERR  if last_weather[0]       is None else WEATHER_INTERVAL_OK
forecast_interval = FORECAST_INTERVAL_ERR if not last_daily_forecast       else FORECAST_INTERVAL_OK

next_weather_ts  = now_init.timestamp() + weather_interval
next_forecast_ts = now_init.timestamp() + forecast_interval

log.info("Initialer Zeichendurchlauf gestartet...")
redraw_all(partial, draw, last_weather, last_departures, last_daily_forecast,
           next_weather_ts=next_weather_ts, next_forecast_ts=next_forecast_ts)

save_path = os.path.join(base_dir, "screen.png")
partial.save(save_path)

start_save_path = os.path.join(base_dir, "screen.png")
partial.save(start_save_path)
log.info(f"Initiales Bild gespeichert unter: {start_save_path}")

# last_weather und last_departures behalten ihre None-Werte als Fehlerzustand
# fuer die Hauptschleife - kein Ueberschreiben mit Dummy-Werten
epd.display_Partial(epd.getbuffer(partial), 0, 0, WIDTH, HEIGHT)
log.info("Programm läuft. Hauptschleife startet.")

last_clock_str        = ""
last_date_str         = ""
last_mode_check_str   = ""
needs_full_refresh    = True
last_full_refresh_day = -1

# ---------------------------------------------------------------------------
# Hauptschleife
# ---------------------------------------------------------------------------
while True:
    now    = datetime.now()
    now_ts = now.timestamp()

    # Nächtlicher Full-Refresh (täglich 04:00 Uhr)
    if now.hour == 4 and now.minute == 0 and now.second < 2:
        if last_full_refresh_day != now.day:
            last_full_refresh_day = now.day
            last_weather, last_departures, last_daily_forecast = \
                do_full_refresh(partial, draw)
            last_weather_ts    = now_ts
            last_departures_ts = now_ts
            last_forecast_ts   = now_ts - 1800  # 30min Versatz beibehalten

    # Datum
    date_key = now.strftime("%d.%m.%Y%w")
    if date_key != last_date_str:
        last_date_str = date_key
        draw_date(draw, now)
        needs_full_refresh = True

    # Farbmodus prüfen (jede Minute, nur im Auto-Modus aktiv)
    minute_key = now.strftime("%H:%M")
    if minute_key != last_mode_check_str:
        last_mode_check_str = minute_key
        if update_color_mode():
            log.info("Farbmodus gewechselt – Full-Refresh wird ausgeführt...")
            last_weather, last_departures, last_daily_forecast = \
                do_full_refresh(partial, draw)
            last_weather_ts    = now_ts
            last_departures_ts = now_ts
            last_forecast_ts   = now_ts - 1800
        # Abfahrtstabelle bei jedem Minutenwechsel neu zeichnen (wait_text live berechnet)
        if last_departures[0] is not None:
            di, do = last_departures
            draw_table(draw, TABLE_LEFT_X,  "Stadteinwärts", di, "left")
            draw_table(draw, TABLE_RIGHT_X, "Stadtauswärts", do, "right")
            needs_full_refresh = True

    # Uhr
    now_str = now.strftime("%H:%M:%S")
    if now_str != last_clock_str:
        last_clock_str = now_str
        draw.rectangle((170, 0, WEATHER_POS[0] - 21, CLOCK_Y + 80), fill=BG_COLOR)
        x, y = clock_center_with_margins(draw, now_str, font_clock)
        for dx in [-1, 0, 1]:
            for dy in [-1, 0, 1]:
                draw.text((x + dx, y + dy), now_str, font=font_clock, fill=FG_COLOR)
        needs_full_refresh = True

    # Abfahrten alle 30s
    if now_ts - last_departures_ts > 30:
        new_departures = fetch_departures()
        last_departures_ts = now_ts
        if new_departures[0] is not None:
            last_departures = new_departures
            di, do = last_departures
            draw_table(draw, TABLE_LEFT_X,  "Stadteinwärts", di, "left")
            draw_table(draw, TABLE_RIGHT_X, "Stadtauswärts", do, "right")
        else:
            draw_table(draw, TABLE_LEFT_X,  "Stadteinwärts", None, "left")
            draw_table(draw, TABLE_RIGHT_X, "Stadtauswärts", None, "right")
        needs_full_refresh = True

    # Wetter (Intervall je nach letztem Ergebnis: 1h OK, 10min Fehler)
    if now_ts - last_weather_ts > weather_interval:
        log.info("Wetter wird abgerufen...")
        new_weather = fetch_weather()
        last_weather_ts = now_ts
        draw.rectangle((WEATHER_POS[0] - 20, WEATHER_POS[1] - 10,
                         WIDTH - 1, WEATHER_POS[1] + 80), fill=BG_COLOR)
        if new_weather[0] is not None:
            last_weather     = new_weather
            weather_interval = WEATHER_INTERVAL_OK
            temp, icon = last_weather
            if icon:
                partial.paste(icon, WEATHER_POS)
            draw.text((WEATHER_POS[0] + 100, WEATHER_POS[1] + 10), f"{temp}°",
                      font=font_temp, fill=FG_COLOR)
        else:
            weather_interval = WEATHER_INTERVAL_ERR
            next_weather_ts  = now_ts + weather_interval
            draw_weather_error(draw, next_weather_ts)
        needs_full_refresh = True

    # Tagesvorhersage (Intervall je nach letztem Ergebnis: 1h OK, 10min Fehler)
    if now_ts - last_forecast_ts > forecast_interval:
        log.info("Tagesvorhersage wird abgerufen...")
        new_forecast = fetch_daily_forecast()
        last_forecast_ts = now_ts
        if new_forecast:
            last_daily_forecast = new_forecast
            forecast_interval   = FORECAST_INTERVAL_OK
            next_forecast_ts    = now_ts + forecast_interval
        else:
            forecast_interval = FORECAST_INTERVAL_ERR
            next_forecast_ts  = now_ts + forecast_interval
        draw_daily_forecast(partial, draw, last_daily_forecast,
                            next_fetch_ts=next_forecast_ts if not last_daily_forecast else None)
        needs_full_refresh = True

    # Display aktualisieren
    if needs_full_refresh:
        epd.display_Partial(epd.getbuffer(partial), 0, 0, WIDTH, HEIGHT)
        needs_full_refresh = False
        save_path = os.path.join(base_dir, "debug_screen.png") if DEBUG_MODE else "/dev/shm/screen.png"
        partial.save(save_path)
        if DEBUG_MODE:
            log.info(f"[DEBUG] Screen gespeichert: {save_path}")
            log.info("[DEBUG] Erster Zeichendurchlauf abgeschlossen. Programm beendet.")
            sys.exit(0)

    time.sleep(max(0.1, 1.0 - (datetime.now().microsecond / 1_000_000)))