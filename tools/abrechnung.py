#!/usr/bin/env python3
"""Strom- und Wasserabrechnung Buchenstrasse 1a fuer das Dashboard Energie_JR.

Aufruf: abrechnung.py <payload>
payload = URL-sicheres Base64 eines JSON-Objekts {"cmd": ..., "pin": ..., ...}.

Befehle (alle erfordern die PIN):
  state    Liste der Abrechnungen und Vorwerte fuer das Formular
  preview  Abrechnung berechnen, nichts speichern
  save     Abrechnung berechnen, HTML (DIN A4) und JSON-Datensatz ablegen, Datensatz in InfluxDB schreiben
  delete   Abrechnung (JSON-Datensatz, HTML, InfluxDB-Punkt) loeschen; {"id": ...}

Das Ergebnis ist ein JSON auf stdout. Der Datensatz steht in /config/abrechnung_1a.json, die HTML-Dateien
liegen in /config/www/abrechnung/ (erreichbar unter /local/abrechnung/).

Berechnung (alle Zaehlerstaende absolut, Deltas zur letzten Abrechnung):
  Verbrauch_1x = Kaltwasser + Warmwasser_Vorlauf - Warmwasser_Ruecklauf
                 (1b zusaetzlich + Kaltwasser nicht aufbereitet, Zaehler 3)
  Wasserkosten 1a = Delta Wasserzaehler * Anteil 1a * Wasserpreis + 50 % Grundgebuehr
                    - Delta Wasserzaehler * Anteil 1b * Schmutzwasserpreis (Gegenrechnung, 1a zahlt das Schmutzwasser)
  Hausstrom 1a    = Delta Zaehler Haus 1a * Preis Hausstrom
  Waermestrom 1a  = Delta Waermepumpe * Waermestromanteil 1a * Preis Waermestrom
Die Stromzaehlerstaende stammen aus der InfluxDB (letzter Wert bis Ende des Abrechnungstags).
"""
import base64
import csv
import hashlib
import hmac
import html
import json
import math
import os
import re
import secrets
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pv_statistik as pv  # noqa: E402 - Zeitzone, InfluxDB-Zugang und Zaehlerquellen wiederverwenden

CONFIG_DIR = pv.CONFIG_DIR
DATA_FILE = os.environ.get('ABRECHNUNG_FILE', os.path.join(CONFIG_DIR, 'abrechnung_1a.json'))
HTML_DIR = os.environ.get('ABRECHNUNG_HTML_DIR', os.path.join(CONFIG_DIR, 'www', 'abrechnung'))
HTML_URL = '/local/abrechnung/'
PRICE_FILE = pv.PRICE_FILE
MEASUREMENT = 'abrechnung_1a'

# Die PIN wird nur als gesalzener Hash abgelegt; geprueft wird serverseitig bei jedem Aufruf.
PIN_SALT = 'energie_jr_abrechnung'
PIN_HASH = hashlib.sha256((PIN_SALT + '7976').encode()).hexdigest()

ADDRESS = 'Buchenstraße 1a'
SCHEMA_VERSION = 1
WATER_FEE_SHARE_1A = 0.5

# Wärmestrom: Bis zum Einbau des digitalen Zählers gab es nur den analogen Zähler. Der Stand des analogen Zählers
# bei Start des digitalen Zählers (digitaler Zähler = 0 kWh in der InfluxDB) war 24391 kWh. Alle Stände werden als
# digitaler Zählerstand gespeichert; der analoge Stand ergibt sich als digital + ANALOG_OFFSET. Der analoge Stand
# der letzten Abrechnung (21795 kWh am 25.10.2025) liegt damit bei 21795 - 24391 = -2596 kWh digital.
ANALOG_OFFSET = {'hausstrom_1a': 0.0, 'waermepumpe': 24391.0}

# Referenzdatensatz (letzte Abrechnung vor Einfuehrung dieses Reiters). Er wird beim ersten Aufruf in die JSON-Datei
# geschrieben, dient der ersten Abrechnung als Vorwert und laesst sich nicht loeschen.
# Hausstrom 1a wird erst seit Einbau des digitalen Zaehlers abgerechnet, daher Vorwert 0 kWh.
REFERENCE = {
    'id': 'referenz',
    'typ': 'referenz',
    'haushalt': '1a',
    'adresse': ADDRESS,
    'datum': '2025-10-25',
    'zaehler': {
        'wasser': 261,
        'z3': 96.6,
        'z4': 812.68,
        'z5': 514.4,
        'z6': 527.6,
        'z7': 341.65,
        'z8': 964.85,
        'z9': 1401.8,
        'hausstrom_1a': 0.0,
        'waermepumpe': round(21795 - ANALOG_OFFSET['waermepumpe'], 6),
    },
    'anzeige_offset': ANALOG_OFFSET,
    'waermestrom_anteil_prozent': 40.0,
    'grundgebuehr_eur': 51.0,
    'bemerkung': 'Referenzstand der letzten Abrechnung vom 25.10.2025. Wärmestrom: analoger Zähler 21795 kWh, '
                 'digitaler Zähler = analog - 24391 kWh (daher negativ). Hausstrom wird erst ab dem digitalen Zähler '
                 'abgerechnet (0 kWh).',
}

WATER_METERS = ['wasser', 'z3', 'z4', 'z5', 'z6', 'z7', 'z8', 'z9']
STROM_METERS = ['hausstrom_1a', 'waermepumpe']
METER_LABELS = {
    'wasser': 'Wasserzähler (Hauptzähler)',
    'z3': 'Zähler 3 – 1b Kaltwasser nicht aufbereitet',
    'z4': 'Zähler 4 – 1a Vorlauf warm',
    'z5': 'Zähler 5 – 1a Kaltwasser',
    'z6': 'Zähler 6 – 1a Rücklauf warm',
    'z7': 'Zähler 7 – 1b Kaltwasser',
    'z8': 'Zähler 8 – 1b Rücklauf warm',
    'z9': 'Zähler 9 – 1b Vorlauf warm',
    'hausstrom_1a': 'Hausstrom 1a',
    'waermepumpe': 'Wärmestrom (Wärmepumpe)',
}
STROM_SOURCES = {'hausstrom_1a': pv.SOURCES['house_1a'], 'waermepumpe': pv.SOURCES['heatpump']}
ID_PATTERN = re.compile(r'^\d{4}-\d{2}-\d{2}-[0-9a-f]{6}$')


class UserError(Exception):
    def __init__(self, message, missing=None):
        super().__init__(message)
        self.missing = missing or []


# --- Hilfsfunktionen ------------------------------------------------------------

def to_float(value, name):
    try:
        number = float(str(value).strip().replace(',', '.'))
    except (TypeError, ValueError):
        raise UserError(f'{name}: ungültige Zahl') from None
    if not math.isfinite(number):
        raise UserError(f'{name}: ungültige Zahl')
    return number


def to_date(value, name):
    try:
        return datetime.strptime(str(value).strip(), '%Y-%m-%d').date()
    except ValueError:
        raise UserError(f'{name}: ungültiges Datum') from None


def de(value, decimals=2):
    text = f'{value:,.{decimals}f}'
    return text.replace(',', '\0').replace('.', ',').replace('\0', '.')


def de_date(day):
    return day.strftime('%d.%m.%Y')


def eur(value):
    return f'{de(value, 2)} €'


def check_pin(pin):
    candidate = hashlib.sha256((PIN_SALT + str(pin)).encode()).hexdigest()
    if not hmac.compare_digest(candidate, PIN_HASH):
        raise UserError('Falsche PIN')


# --- Datensatz ---------------------------------------------------------------

def load_records():
    """Alle Datensaetze; der Referenzdatensatz ist immer enthalten."""
    try:
        with open(DATA_FILE, encoding='utf-8') as handle:
            data = json.load(handle)
    except FileNotFoundError:
        data = {}
    records = [r for r in data.get('abrechnungen', []) if r.get('typ') != 'referenz']
    return [dict(REFERENCE)] + records


def save_records(records):
    records = sorted(records, key=lambda r: r['datum'])
    os.makedirs(os.path.dirname(DATA_FILE) or '.', exist_ok=True)
    tmp = DATA_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump({'version': SCHEMA_VERSION, 'haushalt': '1a', 'abrechnungen': records},
                  handle, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


def ensure_data_file(records):
    """Legt die Datei an bzw. aktualisiert den gespeicherten Referenzdatensatz, falls er abweicht."""
    try:
        with open(DATA_FILE, encoding='utf-8') as handle:
            stored = [r for r in json.load(handle).get('abrechnungen', []) if is_reference(r)]
    except FileNotFoundError:
        stored = None
    if stored is None or stored != [REFERENCE]:
        save_records(records)


def is_reference(record):
    return record.get('typ') == 'referenz'


def previous_point(records):
    """Letzte Abrechnung (oder Referenz): (Datum, Zaehlerstaende, Waermestromanteil, Grundgebuehr)."""
    last = max(records, key=lambda r: r['datum'])
    return (to_date(last['datum'], 'Datensatz'), dict(last['zaehler']),
            last.get('waermestrom_anteil_prozent'), last.get('grundgebuehr_eur'))


# --- Preise ----------------------------------------------------------------------

def load_prices():
    """Preise aus Verbrauchspreise.csv als EUR je kWh bzw. EUR je m3, je Art als Liste (gueltig ab, Preis)."""
    prices = {'house': [], 'heat': [], 'water': [], 'sewage': []}
    try:
        with open(PRICE_FILE, 'rb') as handle:
            raw = handle.read()
    except OSError:
        return prices
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp1252')
    lines = text.splitlines()
    if not lines:
        return prices
    delimiter = ';' if ';' in lines[0] else ','
    for row in csv.reader(lines[1:], delimiter=delimiter):
        if len(row) < 3:
            continue
        kind_text = row[0].strip().lower()
        if 'wärme' in kind_text or 'waerme' in kind_text:
            kind = 'heat'
        elif 'haus' in kind_text:
            kind = 'house'
        elif 'schmutz' in kind_text:
            kind = 'sewage'
        elif 'wasser' in kind_text:
            kind = 'water'
        else:
            continue
        try:
            valid = datetime.strptime(row[1].strip(), '%d.%m.%Y').date()
            value = float(row[2].strip().replace(',', '.'))
        except ValueError:
            continue
        unit = row[3].strip().lower() if len(row) > 3 else ''
        prices[kind].append((valid, value / 100 if unit.startswith('cent') else value))
    for rows in prices.values():
        rows.sort()
    return prices


def price_on(prices, kind, day):
    value = None
    for valid, price in prices[kind]:
        if valid <= day:
            value = price
    if value is None:
        names = {'house': 'Hausstrom', 'heat': 'Wärmestrom', 'water': 'Wasser', 'sewage': 'Schmutzwasser'}
        raise UserError(f'Kein Preis „{names[kind]}“ in Verbrauchspreise.csv für {de_date(day)}')
    return value


# --- InfluxDB -----------------------------------------------------------------

def influx_counters(day):
    """Stromzaehlerstaende (kWh) am Ende des Tages `day`; None wenn InfluxDB keinen Wert liefert."""
    end = pv.local_midnight_epoch(day + timedelta(days=1))
    keys = list(STROM_SOURCES)
    statements = [
        f'SELECT LAST("value") FROM "{STROM_SOURCES[k][0]}" '
        f'WHERE "entity_id" = \'{STROM_SOURCES[k][1]}\' AND time < {end}s'
        for k in keys
    ]
    results = pv.influx_query(statements)
    values = {}
    for key, result in zip(keys, results):
        rows = pv._series_values(result)
        values[key] = round(float(rows[0][1]) * STROM_SOURCES[key][2], 3) if rows and rows[0][1] is not None else None
    return values


def _influx_request(path, params, body=None):
    token = base64.b64encode(
        f"{pv._secret('influxdb_username')}:{pv._secret('influxdb_password')}".encode()).decode()
    base = pv.INFLUX_URL.rsplit('/', 1)[0]
    url = f'{base}/{path}?{urllib.parse.urlencode(params, quote_via=urllib.parse.quote)}'
    request = urllib.request.Request(
        url, data=body if body is not None else b'', method='POST', headers={'Authorization': f'Basic {token}'})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read()


def influx_timestamp(day):
    """12:00 Ortszeit des Abrechnungstags als Epoch-Sekunden."""
    return pv.local_midnight_epoch(day) + 12 * 3600


def influx_write(record):
    fields = {
        'summe_eur': record['summe_eur'],
        'hausstrom_eur': record['strom']['hausstrom_kosten_eur'],
        'waermestrom_eur': record['strom']['waermestrom_kosten_eur'],
        'wasser_eur': record['wasser']['kosten_eur'],
        'wasser_grundgebuehr_eur': record['wasser']['grundgebuehr_anteil_eur'],
        'schmutzwasser_gutschrift_eur': record['wasser']['schmutzwasser_gutschrift_eur'],
        'hausstrom_kwh': record['strom']['hausstrom_kwh'],
        'waermestrom_kwh': record['strom']['waermestrom_kwh'],
        'wasser_m3': record['wasser']['menge_1a_m3'],
        'waermestrom_anteil_prozent': record['waermestrom_anteil_prozent'],
    }
    for key in WATER_METERS + STROM_METERS:
        fields[f'zaehler_{key}'] = record['zaehler'][key]
        fields[f'delta_{key}'] = record['delta'][key]
    body = ','.join(f'{k}={float(v)!r}' for k, v in fields.items())
    line = f'{MEASUREMENT},haushalt=1a,datensatz={record["id"]} {body} {influx_timestamp(to_date(record["datum"], "Datum"))}'
    _influx_request('write', {'db': pv.INFLUX_DB, 'precision': 's'}, line.encode())


def influx_delete(record_id):
    query = f'DELETE FROM "{MEASUREMENT}" WHERE "datensatz" = \'{record_id}\''
    _influx_request('query', {'db': pv.INFLUX_DB, 'q': query})


# --- Berechnung ------------------------------------------------------------------

def resolve_strom(day, previous, override):
    """Stromzaehlerstaende vorher (aus der letzten Abrechnung) und nachher (manuell oder aus der InfluxDB)."""
    before, after, missing = {}, {}, []
    try:
        influx_values = influx_counters(day)
    except Exception:  # noqa: BLE001 - InfluxDB nicht erreichbar: manuelle Eingabe anbieten
        influx_values = {}

    for key in STROM_METERS:
        before[key] = float(previous[key])
        manual = (override.get('nachher') or {}).get(key)
        if manual not in (None, ''):
            after[key] = to_float(manual, f'{METER_LABELS[key]} (Stand)')
        elif influx_values.get(key) is not None:
            after[key] = influx_values[key]
        else:
            missing.append(f'{key}_nachher')
    if missing:
        raise UserError(
            'Stromzählerstände nicht verfügbar (InfluxDB liefert keinen Wert). Bitte manuell eintragen.', missing)
    return before, after


def compute(data, records, prices, today):
    """Berechnet eine Abrechnung aus den Eingaben; wirft UserError bei ungueltigen Werten."""
    day = to_date(data.get('datum'), 'Abrechnungsdatum')
    previous_day, previous, _, _ = previous_point(records)
    if day <= previous_day:
        raise UserError(f'Das Abrechnungsdatum muss nach der letzten Abrechnung ({de_date(previous_day)}) liegen')
    if day > today:
        raise UserError('Das Abrechnungsdatum darf nicht in der Zukunft liegen')
    if any(r['datum'] == day.isoformat() for r in records):
        raise UserError('Für dieses Datum existiert bereits eine Abrechnung')

    water = {key: to_float(data.get(key), METER_LABELS[key]) for key in WATER_METERS}
    share = to_float(data.get('waermestrom_anteil_prozent'), 'Wärmestromanteil 1a')
    if not 0 <= share <= 100:
        raise UserError('Wärmestromanteil 1a muss zwischen 0 und 100 % liegen')
    base_fee = to_float(data.get('grundgebuehr_eur'), 'Grundgebühr Wasserzähler')
    if base_fee < 0:
        raise UserError('Die Grundgebühr darf nicht negativ sein')

    before_strom, after_strom = resolve_strom(day, previous, data.get('strom') or {})
    current = {**water, **after_strom}
    before = {**{key: float(previous[key]) for key in WATER_METERS}, **before_strom}
    delta = {key: round(current[key] - before[key], 6) for key in current}
    for key, value in delta.items():
        if value < 0:
            raise UserError(f'{METER_LABELS[key]}: neuer Stand liegt unter dem Stand der letzten Abrechnung')

    usage_1a = delta['z5'] + delta['z4'] - delta['z6']
    usage_1b = delta['z7'] + delta['z9'] - delta['z8'] + delta['z3']
    if usage_1a < 0 or usage_1b < 0:
        raise UserError('Der berechnete Wasserverbrauch ist negativ – bitte Zählerstände prüfen')
    if usage_1a + usage_1b <= 0:
        raise UserError('Der Wasserverbrauch von 1a und 1b ist 0 – Verhältnis nicht berechenbar')
    ratio_1a = usage_1a / (usage_1a + usage_1b)

    price_water = price_on(prices, 'water', day)
    price_sewage = price_on(prices, 'sewage', day)
    price_house = price_on(prices, 'house', day)
    price_heat = price_on(prices, 'heat', day)

    # 1a zahlt Frisch- und Schmutzwasser fuer das ganze Haus; der Schmutzwasseranteil von 1b wird gutgeschrieben.
    water_m3 = delta['wasser'] * ratio_1a
    water_1b_m3 = delta['wasser'] - water_m3
    water_usage_cost = round(water_m3 * price_water, 2)
    fee_share = round(base_fee * WATER_FEE_SHARE_1A, 2)
    sewage_credit = round(water_1b_m3 * price_sewage, 2)
    water_cost = round(water_usage_cost + fee_share - sewage_credit, 2)
    house_kwh = delta['hausstrom_1a']
    house_cost = round(house_kwh * price_house, 2)
    heat_kwh = delta['waermepumpe'] * share / 100
    heat_cost = round(heat_kwh * price_heat, 2)

    record_id = f'{day.isoformat()}-{secrets.token_hex(3)}'
    return {
        'id': record_id,
        'haushalt': '1a',
        'adresse': ADDRESS,
        'erstellt': datetime.now().astimezone().isoformat(timespec='seconds'),
        'datum': day.isoformat(),
        'vorheriges_datum': previous_day.isoformat(),
        'zaehler': {key: round(current[key], 6) for key in current},
        'vorher': {key: round(before[key], 6) for key in before},
        'delta': {key: round(delta[key], 6) for key in delta},
        'anzeige_offset': ANALOG_OFFSET,
        'waermestrom_anteil_prozent': share,
        'grundgebuehr_eur': base_fee,
        'preise': {
            'wasser_eur_m3': price_water,
            'schmutzwasser_eur_m3': price_sewage,
            'hausstrom_eur_kwh': round(price_house, 6),
            'waermestrom_eur_kwh': round(price_heat, 6),
        },
        'wasser': {
            'verbrauch_1a_m3': round(usage_1a, 6),
            'verbrauch_1b_m3': round(usage_1b, 6),
            'anteil_1a': round(ratio_1a, 6),
            'anteil_1b': round(1 - ratio_1a, 6),
            'menge_gesamt_m3': round(delta['wasser'], 6),
            'menge_1a_m3': round(water_m3, 6),
            'menge_1b_m3': round(water_1b_m3, 6),
            'verbrauchskosten_eur': water_usage_cost,
            'grundgebuehr_eur': base_fee,
            'grundgebuehr_anteil_eur': fee_share,
            'schmutzwasser_gutschrift_eur': sewage_credit,
            'kosten_eur': water_cost,
        },
        'strom': {
            'hausstrom_kwh': round(house_kwh, 3),
            'hausstrom_kosten_eur': house_cost,
            'waermepumpe_kwh': round(delta['waermepumpe'], 3),
            'waermestrom_kwh': round(heat_kwh, 3),
            'waermestrom_kosten_eur': heat_cost,
        },
        'summe_eur': round(house_cost + heat_cost + water_cost, 2),
    }


# --- HTML (DIN A4) ---------------------------------------------------------------------

CSS = """
@page { size: A4; margin: 0; }
* { box-sizing: border-box; }
body { margin: 0; background: #e8e8e8; font-family: Arial, Helvetica, sans-serif; font-size: 10.5pt; color: #1a1a1a; }
.page { width: 210mm; min-height: 297mm; margin: 8mm auto; padding: 18mm 18mm 14mm; background: #fff; box-shadow: 0 0 6px #0004; }
h1 { font-size: 20pt; margin: 0 0 2mm; }
h2 { font-size: 12.5pt; margin: 8mm 0 2mm; padding-bottom: 1mm; border-bottom: 1.5px solid #333; }
.sub { color: #555; margin: 0 0 6mm; }
table { width: 100%; border-collapse: collapse; margin: 1mm 0; }
th, td { padding: 1.4mm 2mm; border-bottom: 0.5px solid #bbb; }
th { background: #f0f0f0; text-align: left; font-size: 9.5pt; }
.n { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
.sum td { font-weight: bold; border-top: 1px solid #333; border-bottom: none; }
.total { margin-top: 8mm; padding: 4mm 5mm; border: 2px solid #1a1a1a; display: flex; justify-content: space-between; font-size: 14pt; font-weight: bold; }
.note { margin-top: 6mm; font-size: 8.5pt; color: #555; }
.footer { margin-top: 10mm; font-size: 8pt; color: #777; border-top: 0.5px solid #bbb; padding-top: 2mm; }
.print { position: fixed; top: 8px; right: 12px; padding: 6px 12px; font-size: 10pt; cursor: pointer; }
@media print { body { background: #fff; } .page { margin: 0; box-shadow: none; } .print { display: none; } }
"""


def render_html(record):
    e = html.escape
    day = to_date(record['datum'], 'Datum')
    previous_day = to_date(record['vorheriges_datum'], 'Datum')
    water, strom, prices = record['wasser'], record['strom'], record['preise']
    share = record['waermestrom_anteil_prozent']

    offsets = record.get('anzeige_offset') or {}

    def meter_row(key):
        shift = offsets.get(key, 0.0)
        return (f'<tr><td>{e(METER_LABELS[key])}</td><td class="n">{de(record["vorher"][key] + shift, 3)}</td>'
                f'<td class="n">{de(record["zaehler"][key] + shift, 3)}</td><td class="n">{de(record["delta"][key], 3)}</td></tr>')

    water_rows = ''.join(meter_row(key) for key in WATER_METERS)
    strom_rows = ''.join(meter_row(key) for key in STROM_METERS)
    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<title>Abrechnung {e(ADDRESS)} {de_date(day)}</title>
<style>{CSS}</style>
</head>
<body>
<button class="print" onclick="window.print()">Drucken</button>
<div class="page">
<h1>Strom- und Wasserabrechnung</h1>
<p class="sub">{e(ADDRESS)} &middot; Abrechnungsdatum {de_date(day)} &middot; Zeitraum {de_date(previous_day)} bis {de_date(day)}</p>

<h2>1. Wasser</h2>
<table>
<tr><th>Zähler</th><th class="n">Stand {de_date(previous_day)}</th><th class="n">Stand {de_date(day)}</th><th class="n">Verbrauch (m³)</th></tr>
{water_rows}
</table>
<table>
<tr><th>Verbrauch je Wohnung (Kaltwasser + Warmwasser Vorlauf − Warmwasser Rücklauf; 1b zusätzlich + Kaltwasser nicht aufbereitet)</th><th class="n">m³</th><th class="n">Anteil</th></tr>
<tr><td>Wohnung 1a</td><td class="n">{de(water['verbrauch_1a_m3'], 3)}</td><td class="n">{de(water['anteil_1a'] * 100, 2)} %</td></tr>
<tr><td>Wohnung 1b</td><td class="n">{de(water['verbrauch_1b_m3'], 3)}</td><td class="n">{de(water['anteil_1b'] * 100, 2)} %</td></tr>
</table>
<table>
<tr><td>Wasserverbrauch laut Hauptzähler</td><td class="n">{de(water['menge_gesamt_m3'], 3)} m³</td></tr>
<tr><td>Anteil 1a ({de(water['anteil_1a'] * 100, 2)} %)</td><td class="n">{de(water['menge_1a_m3'], 3)} m³</td></tr>
<tr><td>Wasserverbrauch 1a: {de(water['menge_1a_m3'], 3)} m³ &times; {de(prices['wasser_eur_m3'], 2)} €/m³</td><td class="n">{eur(water['verbrauchskosten_eur'])}</td></tr>
<tr><td>Grundgebühr Wasserzähler {eur(water['grundgebuehr_eur'])}, Anteil 1a 50 %</td><td class="n">{eur(water['grundgebuehr_anteil_eur'])}</td></tr>
<tr><td>Gegenrechnung Schmutzwasser 1b: {de(water['menge_1b_m3'], 3)} m³ &times; {de(prices['schmutzwasser_eur_m3'], 2)} €/m³ (von 1a gezahlt)</td><td class="n">&minus; {eur(water['schmutzwasser_gutschrift_eur'])}</td></tr>
<tr class="sum"><td>Wasserkosten 1a</td><td class="n">{eur(water['kosten_eur'])}</td></tr>
</table>

<h2>2. Strom</h2>
<table>
<tr><th>Zähler</th><th class="n">Stand {de_date(previous_day)}</th><th class="n">Stand {de_date(day)}</th><th class="n">Verbrauch (kWh)</th></tr>
{strom_rows}
</table>
<table>
<tr><td>Hausstrom 1a</td><td class="n">{de(strom['hausstrom_kwh'], 3)} kWh &times; {de(prices['hausstrom_eur_kwh'] * 100, 2)} ct/kWh</td><td class="n">{eur(strom['hausstrom_kosten_eur'])}</td></tr>
<tr><td>Wärmestrom 1a (Anteil {de(share, 2)} % von {de(strom['waermepumpe_kwh'], 3)} kWh)</td><td class="n">{de(strom['waermestrom_kwh'], 3)} kWh &times; {de(prices['waermestrom_eur_kwh'] * 100, 2)} ct/kWh</td><td class="n">{eur(strom['waermestrom_kosten_eur'])}</td></tr>
</table>

<h2>3. Zusammenstellung</h2>
<table>
<tr><td>Hausstrom 1a</td><td class="n">{eur(strom['hausstrom_kosten_eur'])}</td></tr>
<tr><td>Wärmestrom 1a</td><td class="n">{eur(strom['waermestrom_kosten_eur'])}</td></tr>
<tr><td>Wasserverbrauch 1a</td><td class="n">{eur(water['kosten_eur'])}</td></tr>
</table>
<div class="total"><span>Gesamtbetrag 1a</span><span>{eur(record['summe_eur'])}</span></div>

<p class="note">Alle Zählerstände sind absolute Stände; die Verbräuche ergeben sich aus der Differenz zur letzten Abrechnung.
Die Stromzählerstände stammen aus der Messdatenerfassung (Stand am Ende des Abrechnungstags).</p>
<div class="footer">Abrechnung {e(record['id'])} &middot; erstellt am {de_date(to_date(record['erstellt'][:10], 'Datum'))}</div>
</div>
</body>
</html>
"""


def html_filename(record):
    return f'Abrechnung_1a_{record["id"]}.html'


# --- Befehle --------------------------------------------------------------------

def build_state(records):
    previous_day, previous, share, fee = previous_point(records)
    ordered = sorted(records, key=lambda r: r['datum'], reverse=True)
    return {
        'ok': True,
        'adresse': ADDRESS,
        'letzte': {
            'datum': previous_day.isoformat(),
            'zaehler': {key: previous[key] for key in WATER_METERS},
            'waermestrom_anteil_prozent': share,
            'grundgebuehr_eur': fee,
        },
        'labels': {key: METER_LABELS[key] for key in WATER_METERS},
        'abrechnungen': [
            {
                'id': r['id'],
                'datum': r['datum'],
                'vorheriges_datum': r['vorheriges_datum'],
                'summe_eur': r['summe_eur'],
                'hausstrom_eur': r['strom']['hausstrom_kosten_eur'],
                'waermestrom_eur': r['strom']['waermestrom_kosten_eur'],
                'wasser_eur': r['wasser']['kosten_eur'],
                'influx': r.get('influx', {}).get('status', ''),
                'url': HTML_URL + r['html'],
            }
            for r in ordered if not is_reference(r)
        ],
        'referenz': {'datum': REFERENCE['datum'], 'bemerkung': REFERENCE['bemerkung']},
    }


def cmd_save(data, records, prices, today):
    record = compute(data, records, prices, today)
    record['html'] = html_filename(record)
    os.makedirs(HTML_DIR, exist_ok=True)
    html_path = os.path.join(HTML_DIR, record['html'])
    with open(html_path, 'w', encoding='utf-8') as handle:
        handle.write(render_html(record))
    try:
        influx_write(record)
        record['influx'] = {'status': 'ok'}
    except Exception as err:  # noqa: BLE001 - Ablage in InfluxDB ist optional
        record['influx'] = {'status': 'fehler', 'detail': f'{type(err).__name__}: {err}'}
    try:
        save_records(records + [record])
    except Exception:
        os.remove(html_path)
        raise
    return record


def cmd_delete(data, records):
    record_id = str(data.get('id', ''))
    if record_id == REFERENCE['id']:
        raise UserError('Der Referenzdatensatz kann nicht gelöscht werden')
    if not ID_PATTERN.match(record_id):
        raise UserError('Ungültige Abrechnungs-ID')
    record = next((r for r in records if r['id'] == record_id), None)
    if record is None:
        raise UserError('Abrechnung nicht gefunden')
    save_records([r for r in records if r['id'] != record_id])
    try:
        os.remove(os.path.join(HTML_DIR, os.path.basename(record['html'])))
    except OSError:
        pass
    try:
        influx_delete(record_id)
    except Exception:  # noqa: BLE001 - Loeschen in InfluxDB braucht Admin-Rechte, daher nur best effort
        pass


def run(payload, today=None):
    today = today or date.today()
    check_pin(payload.get('pin'))
    command = payload.get('cmd')
    records = load_records()
    ensure_data_file(records)
    if command == 'state':
        return build_state(records)
    if command == 'preview':
        return {'ok': True, 'record': compute(payload, records, load_prices(), today)}
    if command == 'save':
        record = cmd_save(payload, records, load_prices(), today)
        return {'ok': True, 'record': record, 'state': build_state(load_records())}
    if command == 'delete':
        cmd_delete(payload, records)
        return build_state(load_records())
    raise UserError(f'Unbekannter Befehl {command}')


def main(argv):
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        raw = argv[1] + '=' * (-len(argv[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(raw).decode('utf-8'))
        result = run(payload)
        code = 0
    except UserError as err:
        result, code = {'ok': False, 'error': str(err), 'missing': err.missing}, 0
    except Exception as err:  # noqa: BLE001 - Fehler als JSON an die Karte melden
        result, code = {'ok': False, 'error': f'{type(err).__name__}: {err}'}, 1
    print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv))
