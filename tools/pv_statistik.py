#!/usr/bin/env python3
"""PV-Statistik fuer das Dashboard Energie_JR.

Liest die Energiezaehler aus der InfluxDB, bildet 15-Minuten-Scheiben und ordnet
den Verbrauch von Wallbox, Waermepumpe sowie Haus 1a/1b den Quellen Netz,
Speicher und PV zu. Ergebnis ist ein JSON auf stdout.

Aufruf: pv_statistik.py <day|week|month|year> <offset> [--budget SEKUNDEN]

Offset 0 ist der aktuelle Zeitraum, -1 der vorherige usw.

Zuordnung je 15-Minuten-Scheibe (Verbrauch = Wallbox + Waermepumpe + Haus 1a + Haus 1b):
  Netz     = min(Netzbezug, Verbrauch)
  Speicher = min(Speicher-Entladung, Verbrauch - Netz)
  PV       = Verbrauch - Netz - Speicher
Der Netzanteil wird gleichmaessig auf die gleichzeitig verbrauchenden Verbraucher
verteilt (Verbraucher mit kleinerem Bedarf werden zuerst voll bedient, der Rest
wird neu verteilt). Den verbleibenden Bedarf decken Speicher und PV anteilig.
"""
import base64
import csv
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, time as dtime, timedelta, timezone

CONFIG_DIR = os.environ.get('PV_STATS_CONFIG_DIR', '/config')
CACHE_FILE = os.environ.get('PV_STATS_CACHE', os.path.join(CONFIG_DIR, 'pv_statistik_cache.json'))
PRICE_FILE = os.environ.get('PV_STATS_PRICES', os.path.join(CONFIG_DIR, 'Verbrauchspreise.csv'))
INFLUX_URL = os.environ.get('PV_STATS_INFLUX_URL', 'http://192.168.2.18:8086/query')
INFLUX_DB = 'HomeAssistant'

CACHE_VERSION = 1
SLICE_SECONDS = 900
MAX_CHUNK_DAYS = 31
TODAY_MAX_AGE = 120

# key: (Messung, entity_id, Faktor nach kWh)
SOURCES = {
    'house_1a': ('kWh', 'shelly3em63g3_e4b063f69434_energie', 1),
    'house_1b_meter': ('kWh', 'shelly_3em_2_energie', 1),
    'heatpump': ('kWh', 'warmepumpe_shelly3em63g3_48f6eeaa67bc_energie', 1),
    'wallbox': ('Wh', 'go_echarger_325099_total_energy_charged', 0.001),
    'chg': ('kWh', 'geladene_energie', 1),
    'dis': ('kWh', 'entladene_energie', 1),
    'gen': ('kWh', 'pv_energie', 1),
    'exp': ('Wh', 'smart_meter_ts_65a_3_eingespeiste_wirkenergie', 0.001),
    'imp': ('Wh', 'smart_meter_ts_65a_3_bezogene_wirkenergie', 0.001),
}
CONSUMERS = ['wallbox', 'heatpump', 'house_1a', 'house_1b']
PARTS = ['pv', 'bat', 'grid']
FLAT_KEYS = ['gen', 'chg', 'dis', 'exp', 'imp'] + [f'{c}_{p}' for c in CONSUMERS for p in PARTS]
# Preisart je Verbraucher; die Wallbox haengt hinter dem Hausstromzaehler 1b.
PRICE_KIND = {'wallbox': 'house', 'heatpump': 'heat', 'house_1a': 'house', 'house_1b': 'house'}
SAVING_GROUPS = {'ev': ['wallbox'], 'heatpump': ['heatpump'], 'house': ['house_1a', 'house_1b'], 'feed': []}
INVESTMENT_EUR = 23350

WEEKDAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So']
WEEKDAYS_LONG = ['Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag']
MONTHS = ['Jan', 'Feb', 'Mär', 'Apr', 'Mai', 'Jun', 'Jul', 'Aug', 'Sep', 'Okt', 'Nov', 'Dez']
MONTHS_LONG = ['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August',
               'September', 'Oktober', 'November', 'Dezember']


# --- Zeitzone Europe/Berlin (EU-Sommerzeitregel, unabhaengig von tzdata) ---------

def _last_sunday(year, month):
    last = date(year, month, 31)
    return last - timedelta(days=(last.weekday() + 1) % 7)


def utc_offset_hours(utc_dt):
    year = utc_dt.year
    start = datetime.combine(_last_sunday(year, 3), dtime(1), tzinfo=timezone.utc)
    end = datetime.combine(_last_sunday(year, 10), dtime(1), tzinfo=timezone.utc)
    return 2 if start <= utc_dt < end else 1


def local_midnight_epoch(day):
    naive = datetime.combine(day, dtime(0))
    for offset in (1, 2):
        candidate = (naive - timedelta(hours=offset)).replace(tzinfo=timezone.utc)
        if utc_offset_hours(candidate) == offset:
            return int(candidate.timestamp())
    return int((naive - timedelta(hours=1)).replace(tzinfo=timezone.utc).timestamp())


def _local_datetime(epoch):
    utc_dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
    return utc_dt + timedelta(hours=utc_offset_hours(utc_dt))


def local_date(epoch):
    return _local_datetime(epoch).date()


def local_hour(epoch):
    return _local_datetime(epoch).hour


# --- InfluxDB ---------------------------------------------------------------

def _secret(key):
    pattern = re.compile(r'^\s*%s\s*:\s*(.*?)\s*$' % re.escape(key))
    with open(os.path.join(CONFIG_DIR, 'secrets.yaml'), encoding='utf-8') as handle:
        for line in handle:
            match = pattern.match(line)
            if match:
                return match.group(1).strip('"\'')
    raise RuntimeError(f'Secret {key} fehlt')


def influx_query(statements):
    token = base64.b64encode(
        f"{_secret('influxdb_username')}:{_secret('influxdb_password')}".encode()).decode()
    query = urllib.parse.urlencode(
        {'db': INFLUX_DB, 'epoch': 's', 'q': ';'.join(statements)}, quote_via=urllib.parse.quote)
    request = urllib.request.Request(f'{INFLUX_URL}?{query}', headers={'Authorization': f'Basic {token}'})
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    results = payload.get('results', [])
    if len(results) != len(statements) or any('error' in r for r in results):
        raise RuntimeError('InfluxDB-Abfrage fehlgeschlagen')
    return results


def _series_values(result):
    series = result.get('series')
    return series[0]['values'] if series else []


def detect_data_start():
    """Erster Tag, ab dem alle Quellen Daten liefern."""
    statements = [
        f'SELECT "value" FROM "{m}" WHERE "entity_id" = \'{e}\' ORDER BY time ASC LIMIT 1'
        for m, e, _ in SOURCES.values()
    ]
    firsts = []
    for result in influx_query(statements):
        values = _series_values(result)
        if values:
            firsts.append(values[0][0])
    if not firsts:
        return None
    return local_date(max(firsts)).isoformat()


def slice_deltas(t0, t1):
    """Energiedifferenzen in kWh je Quelle und 15-Minuten-Scheibe im Bereich [t0, t1)."""
    names = list(SOURCES)
    statements = []
    for name in names:
        measurement, entity, _ = SOURCES[name]
        base = f'FROM "{measurement}" WHERE "entity_id" = \'{entity}\''
        statements.append(f'SELECT LAST("value") {base} AND time < {t0}s')
        statements.append(f'SELECT LAST("value") {base} AND time >= {t0}s AND time < {t1}s '
                          f'GROUP BY time({SLICE_SECONDS}s)')
    results = influx_query(statements)
    starts = list(range(t0, t1, SLICE_SECONDS))
    deltas = {}
    for index, name in enumerate(names):
        seed_values = _series_values(results[2 * index])
        previous = seed_values[0][1] if seed_values else None
        buckets = {t: v for t, v in _series_values(results[2 * index + 1]) if v is not None}
        factor = SOURCES[name][2]
        current = previous
        series = []
        for start in starts:
            if start in buckets:
                current = buckets[start]
            if previous is None or current is None:
                delta = 0.0
            else:
                delta = max(current - previous, 0.0) * factor
            series.append(delta)
            previous = current
        deltas[name] = series
    return starts, deltas


# --- Zuordnung ---------------------------------------------------------------

def attribute(demand, grid_import, discharge):
    """Verteilt den Verbrauch einer Scheibe auf PV, Speicher und Netz."""
    total = sum(demand.values())
    shares = {c: {'pv': 0.0, 'bat': 0.0, 'grid': 0.0} for c in demand}
    if total <= 0:
        return shares
    grid = min(grid_import, total)
    battery = min(discharge, total - grid)
    battery_ratio = battery / (total - grid) if total - grid > 0 else 0.0

    grid_part = {c: 0.0 for c in demand}
    remaining = grid
    open_consumers = sorted((c for c in demand if demand[c] > 0), key=lambda c: demand[c])
    while open_consumers and remaining > 1e-12:
        consumer = open_consumers.pop(0)
        take = min(demand[consumer], remaining / (len(open_consumers) + 1))
        grid_part[consumer] = take
        remaining -= take
    for consumer, value in demand.items():
        rest = value - grid_part[consumer]
        shares[consumer]['grid'] = grid_part[consumer]
        shares[consumer]['bat'] = rest * battery_ratio
        shares[consumer]['pv'] = rest - rest * battery_ratio
    return shares


def compute_slices(day_from, day_to):
    """Zeitscheiben fuer die lokalen Tage [day_from, day_to)."""
    t0 = local_midnight_epoch(day_from)
    t1 = local_midnight_epoch(day_to)
    starts, deltas = slice_deltas(t0, t1)
    slices = []
    carry = 0.0
    current_day = None
    for i, start in enumerate(starts):
        day = local_date(start)
        if day != current_day:
            current_day = day
            carry = 0.0
        wallbox = deltas['wallbox'][i]
        # Die Wallbox liegt hinter Zaehler 1b; Zeitversatz zwischen beiden Zaehlern wird
        # innerhalb des Tages in die naechste Scheibe uebertragen.
        house_1b = deltas['house_1b_meter'][i] - wallbox + carry
        carry = min(house_1b, 0.0)
        demand = {
            'wallbox': wallbox,
            'heatpump': deltas['heatpump'][i],
            'house_1a': deltas['house_1a'][i],
            'house_1b': max(house_1b, 0.0),
        }
        shares = attribute(demand, deltas['imp'][i], deltas['dis'][i])
        flat = {key: 0.0 for key in FLAT_KEYS}
        for key in ('gen', 'chg', 'dis', 'exp', 'imp'):
            flat[key] = deltas[key][i]
        for consumer, parts in shares.items():
            for part, value in parts.items():
                flat[f'{consumer}_{part}'] = value
        slices.append((start, day, flat))
    return slices


def empty_flat():
    return {key: 0.0 for key in FLAT_KEYS}


def add_flat(target, source):
    for key in FLAT_KEYS:
        target[key] += source.get(key, 0.0)


# --- Cache -------------------------------------------------------------------

def load_cache():
    try:
        with open(CACHE_FILE, encoding='utf-8') as handle:
            cache = json.load(handle)
        if cache.get('version') == CACHE_VERSION:
            return cache
    except (OSError, ValueError):
        pass
    return {'version': CACHE_VERSION, 'data_start': None, 'days': {}}


def save_cache(cache):
    temp = f'{CACHE_FILE}.{os.getpid()}.tmp'
    with open(temp, 'w', encoding='utf-8') as handle:
        json.dump(cache, handle, separators=(',', ':'))
    os.replace(temp, CACHE_FILE)


def is_fresh(entry, day, today):
    if entry is None:
        return False
    computed_at = entry.get('at', 0)
    if day >= today:
        return time.time() - computed_at < TODAY_MAX_AGE
    return computed_at >= local_midnight_epoch(day + timedelta(days=1)) + SLICE_SECONDS


def ensure_days(cache, days, today, deadline, hourly_days=()):
    """Berechnet fehlende oder veraltete Tage. Gibt (Stundenwerte, Anzahl offener Tage) zurueck."""
    hourly = {}
    data_start = cache['data_start']
    todo = []
    for day in sorted(days):
        if day > today or (data_start and day.isoformat() < data_start):
            continue
        if day in hourly_days or not is_fresh(cache['days'].get(day.isoformat()), day, today):
            todo.append(day)

    index = 0
    while index < len(todo) and time.time() <= deadline:
        chunk = [todo[index]]
        while (index + len(chunk) < len(todo) and len(chunk) < MAX_CHUNK_DAYS
               and todo[index + len(chunk)] == chunk[-1] + timedelta(days=1)):
            chunk.append(todo[index + len(chunk)])
        per_day = {}
        for start, day, flat in compute_slices(chunk[0], chunk[-1] + timedelta(days=1)):
            add_flat(per_day.setdefault(day, empty_flat()), flat)
            if day in hourly_days:
                add_flat(hourly.setdefault(day, {}).setdefault(local_hour(start), empty_flat()), flat)
        now = time.time()
        for day, flat in per_day.items():
            cache['days'][day.isoformat()] = {'at': now, 'v': {k: round(v, 5) for k, v in flat.items()}}
        index += len(chunk)
        save_cache(cache)
    return hourly, len(todo) - index


# --- Preise ------------------------------------------------------------------

def load_prices():
    prices = {'house': [], 'heat': [], 'feed': []}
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
        elif 'einspeis' in kind_text:
            kind = 'feed'
        else:
            continue
        try:
            valid = datetime.strptime(row[1].strip(), '%d.%m.%Y').date()
            value = float(row[2].strip().replace(',', '.'))
        except ValueError:
            continue
        unit = row[3].strip().lower() if len(row) > 3 else 'cent'
        prices[kind].append((valid, value / 100 if unit.startswith('cent') else value))
    for rows in prices.values():
        rows.sort()
    return prices


def price_for(prices, kind, day):
    value = None
    for valid, price in prices[kind]:
        if valid <= day:
            value = price
    return value


def day_savings(flat, day, prices):
    """Ersparnis in EUR je Gruppe: PV + Speicher und nur Speicher; dazu Flag fuer fehlende Preise.

    Die Einspeiseverguetung zaehlt nur zur Ersparnis durch PV + Speicher.
    """
    both = {}
    storage = {}
    missing = False
    for group, consumers in SAVING_GROUPS.items():
        both[group] = 0.0
        storage[group] = 0.0
        for consumer in consumers:
            price = price_for(prices, PRICE_KIND[consumer], day)
            if price is None:
                missing = True
                continue
            both[group] += (flat[f'{consumer}_pv'] + flat[f'{consumer}_bat']) * price
            storage[group] += flat[f'{consumer}_bat'] * price
    feed_price = price_for(prices, 'feed', day)
    if feed_price is None:
        missing = True
    else:
        both['feed'] = flat['exp'] * feed_price
    return both, storage, missing


def add_grid_cost(total, flat, day, prices):
    """Netzbezug-Kosten: Waermestrom = Netzanteil der Waermepumpe, Hausstrom = restlicher Netzbezug."""
    heat_kwh = flat['heatpump_grid']
    house_kwh = max(flat['imp'] - heat_kwh, 0.0)
    total['heat_kwh'] += heat_kwh
    total['house_kwh'] += house_kwh
    total['heat'] += heat_kwh * (price_for(prices, 'heat', day) or 0.0)
    total['house'] += house_kwh * (price_for(prices, 'house', day) or 0.0)


# --- Zeitraeume --------------------------------------------------------------

def month_start(year, month, offset):
    index = year * 12 + (month - 1) + offset
    return date(index // 12, index % 12 + 1, 1)


def period_range(period, offset, today):
    if period == 'day':
        start = today + timedelta(days=offset)
        return start, start
    if period == 'week':
        start = today - timedelta(days=today.weekday()) + timedelta(weeks=offset)
        return start, start + timedelta(days=6)
    if period == 'month':
        start = month_start(today.year, today.month, offset)
        return start, month_start(start.year, start.month, 1) - timedelta(days=1)
    start = date(today.year + offset, 1, 1)
    return start, date(start.year, 12, 31)


def period_label(period, start, end):
    if period == 'day':
        return f'{WEEKDAYS_LONG[start.weekday()]}, {start:%d.%m.%Y}'
    if period == 'week':
        return f'KW {start.isocalendar()[1]} · {start:%d.%m.}–{end:%d.%m.%Y}'
    if period == 'month':
        return f'{MONTHS_LONG[start.month - 1]} {start.year}'
    return str(start.year)


def build_buckets(period, start, end):
    """Liste von (Label, Tage); Tage ist None bei Stundenbuckets der Tagessicht."""
    if period == 'day':
        return [(f'{hour:02d}', None) for hour in range(24)]
    if period == 'week':
        days = [start + timedelta(days=i) for i in range(7)]
        return [(f'{WEEKDAYS[d.weekday()]}\n{d:%d.%m.}', [d]) for d in days]
    if period == 'month':
        buckets = []
        day = start
        while day <= end:
            week = [d for d in (day + timedelta(days=i) for i in range(7 - day.weekday())) if d <= end]
            buckets.append((f'KW {day.isocalendar()[1]}', week))
            day = week[-1] + timedelta(days=1)
        return buckets
    buckets = []
    for month in range(1, 13):
        first = date(start.year, month, 1)
        last = month_start(start.year, month, 1) - timedelta(days=1)
        buckets.append((MONTHS[month - 1], [first + timedelta(days=i) for i in range((last - first).days + 1)]))
    return buckets


# --- Ausgabe -----------------------------------------------------------------

def r3(value):
    return round(value + 0.0, 3)


def consumer_totals(flat):
    result = {}
    for consumer in CONSUMERS:
        pv, bat, grid = (flat[f'{consumer}_{p}'] for p in PARTS)
        result[consumer] = {'total': r3(pv + bat + grid), 'pv': r3(pv), 'bat': r3(bat), 'grid': r3(grid)}
    return result


def bucket_entry(label, flat, both, storage):
    return {
        'label': label,
        'gen': r3(flat['gen']),
        'chg': r3(flat['chg']),
        'dis': r3(flat['dis']),
        'use': {c: r3(sum(flat[f'{c}_{p}'] for p in PARTS)) for c in CONSUMERS},
        'save': {g: round(v, 2) for g, v in both.items()},
        'save_storage': {g: round(v, 2) for g, v in storage.items()},
    }


def savings_block(values):
    block = {g: round(v, 2) for g, v in values.items()}
    block['sum'] = round(sum(values.values()), 2)
    return block


def build_result(period, offset, budget):
    deadline = time.time() + budget
    now_epoch = int(time.time())
    today = local_date(now_epoch)
    cache = load_cache()
    if not cache['data_start']:
        cache['data_start'] = detect_data_start() or today.isoformat()
        save_cache(cache)
    data_start = datetime.strptime(cache['data_start'], '%Y-%m-%d').date()
    prices = load_prices()

    start, end = period_range(period, offset, today)
    buckets = build_buckets(period, start, end)
    period_days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    overall_days = [data_start + timedelta(days=i) for i in range(max((today - data_start).days + 1, 0))]

    hourly, pending = ensure_days(cache, period_days, today, deadline, (start,) if period == 'day' else ())
    pending += ensure_days(cache, overall_days, today, deadline)[1]

    def flat_of(day):
        entry = cache['days'].get(day.isoformat())
        return entry['v'] if entry else empty_flat()

    period_flat = empty_flat()
    period_both = {g: 0.0 for g in SAVING_GROUPS}
    period_storage = {g: 0.0 for g in SAVING_GROUPS}
    grid_cost = {'house_kwh': 0.0, 'heat_kwh': 0.0, 'house': 0.0, 'heat': 0.0}
    price_missing = False
    entries = []

    for label, days in buckets:
        flat = empty_flat()
        both = {g: 0.0 for g in SAVING_GROUPS}
        storage = {g: 0.0 for g in SAVING_GROUPS}
        if days is None:
            flat = hourly.get(start, {}).get(int(label), empty_flat())
            both, storage, missing = day_savings(flat, start, prices)
            price_missing = price_missing or missing
            add_grid_cost(grid_cost, flat, start, prices)
        else:
            for day in days:
                day_flat = flat_of(day)
                add_flat(flat, day_flat)
                day_both, day_storage, missing = day_savings(day_flat, day, prices)
                price_missing = price_missing or (missing and any(day_flat[k] for k in FLAT_KEYS))
                add_grid_cost(grid_cost, day_flat, day, prices)
                for group in SAVING_GROUPS:
                    both[group] += day_both[group]
                    storage[group] += day_storage[group]
        add_flat(period_flat, flat)
        for group in SAVING_GROUPS:
            period_both[group] += both[group]
            period_storage[group] += storage[group]
        entries.append(bucket_entry(label, flat, both, storage))

    overall_both = {g: 0.0 for g in SAVING_GROUPS}
    overall_storage = {g: 0.0 for g in SAVING_GROUPS}
    for day in overall_days:
        day_both, day_storage, _ = day_savings(flat_of(day), day, prices)
        for group in SAVING_GROUPS:
            overall_both[group] += day_both[group]
            overall_storage[group] += day_storage[group]

    return {
        'ok': True,
        'period': period,
        'offset': offset,
        'label': period_label(period, start, end),
        'start': start.isoformat(),
        'end': end.isoformat(),
        'pending': pending,
        'price_missing': price_missing,
        'updated': datetime.fromtimestamp(now_epoch, tz=timezone.utc).isoformat(timespec='seconds'),
        'gen': r3(period_flat['gen']),
        'chg': r3(period_flat['chg']),
        'dis': r3(period_flat['dis']),
        'exp': r3(period_flat['exp']),
        'imp': r3(period_flat['imp']),
        'grid_cost': {k: (r3(v) if k.endswith('_kwh') else round(v, 2)) for k, v in grid_cost.items()},
        'consumers': consumer_totals(period_flat),
        'save': savings_block(period_both),
        'save_storage': savings_block(period_storage),
        'buckets': entries,
        'overall': {
            'since': data_start.isoformat(),
            'save': savings_block(overall_both),
            'save_storage': savings_block(overall_storage),
            'invest': INVESTMENT_EUR,
            'payback_percent': round(sum(overall_both.values()) / INVESTMENT_EUR * 100, 1),
        },
    }


def main(argv):
    period = argv[1] if len(argv) > 1 else 'week'
    offset = int(argv[2]) if len(argv) > 2 else 0
    budget = float(argv[argv.index('--budget') + 1]) if '--budget' in argv else 40
    if period not in ('day', 'week', 'month', 'year'):
        print(json.dumps({'ok': False, 'error': f'Unbekannter Zeitraum {period}'}))
        return 2
    try:
        result = build_result(period, min(offset, 0), budget)
    except Exception as err:  # noqa: BLE001 - Fehler als JSON an Home Assistant melden
        print(json.dumps({'ok': False, 'error': f'{type(err).__name__}: {err}'}))
        return 1
    sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
