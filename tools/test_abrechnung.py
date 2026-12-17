"""Tests fuer tools/abrechnung.py (ohne InfluxDB). Aufruf: python -m unittest test_abrechnung -v (im Ordner tools)"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ['ABRECHNUNG_FILE'] = os.path.join(TMP, 'abrechnung_1a.json')
os.environ['ABRECHNUNG_HTML_DIR'] = os.path.join(TMP, 'www')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import abrechnung as ab  # noqa: E402

ORIGINAL_LOAD_PRICES = ab.load_prices

PRICES = {'house': [(date(2025, 1, 1), 0.3058)], 'heat': [(date(2025, 1, 1), 0.2227)],
          'water': [(date(2025, 1, 1), 3.13)], 'sewage': [(date(2025, 1, 1), 2.35)]}
TODAY = date(2026, 12, 17)
PIN = '7976'
DIGITAL = {'hausstrom_1a': 1500.0, 'waermepumpe': 5000.0}


def form(**overrides):
    data = {'cmd': 'save', 'pin': PIN, 'datum': '2026-12-17', 'wasser': 361,
            'z3': 106.6, 'z4': 862.68, 'z5': 534.4, 'z6': 547.6, 'z7': 351.65, 'z8': 974.85, 'z9': 1421.8,
            'waermestrom_anteil_prozent': 40, 'grundgebuehr_eur': 51}
    data.update(overrides)
    return data


class AbrechnungTest(unittest.TestCase):
    def setUp(self):
        if os.path.exists(ab.DATA_FILE):
            os.remove(ab.DATA_FILE)
        patches = [mock.patch.object(ab, 'influx_counters', return_value=dict(DIGITAL)),
                   mock.patch.object(ab, 'influx_write'), mock.patch.object(ab, 'influx_delete'),
                   mock.patch.object(ab, 'load_prices', return_value=PRICES)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_pin(self):
        with self.assertRaises(ab.UserError):
            ab.run({'cmd': 'state', 'pin': '1234'}, TODAY)
        self.assertFalse(os.path.exists(ab.DATA_FILE))

    def test_reference_record_is_created(self):
        state = ab.run({'cmd': 'state', 'pin': PIN}, TODAY)
        self.assertEqual(state['abrechnungen'], [])
        self.assertEqual(state['letzte']['datum'], '2025-10-25')
        self.assertEqual(state['letzte']['waermestrom_anteil_prozent'], 40)
        self.assertEqual(state['letzte']['grundgebuehr_eur'], 51)
        with open(ab.DATA_FILE, encoding='utf-8') as handle:
            stored = json.load(handle)['abrechnungen']
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]['zaehler']['wasser'], 261)
        self.assertEqual(stored[0]['zaehler']['z3'], 96.6)
        # veralteter Referenzdatensatz in der Datei wird beim naechsten Aufruf aktualisiert
        stale = dict(stored[0], zaehler=dict(stored[0]['zaehler'], wasser=1811.083333))
        with open(ab.DATA_FILE, 'w', encoding='utf-8') as handle:
            json.dump({'abrechnungen': [stale]}, handle)
        ab.run({'cmd': 'state', 'pin': PIN}, TODAY)
        with open(ab.DATA_FILE, encoding='utf-8') as handle:
            stored = json.load(handle)['abrechnungen']
        # analoger Stand 21795 kWh = digital -2596 kWh (analog = digital + 24391)
        self.assertEqual(stored[0]['zaehler']['waermepumpe'], -2596)
        self.assertEqual(stored[0]['zaehler']['hausstrom_1a'], 0)
        with self.assertRaises(ab.UserError):
            ab.run({'cmd': 'delete', 'pin': PIN, 'id': 'referenz'}, TODAY)

    def test_calculation(self):
        record = ab.compute(form(), ab.load_records(), PRICES, TODAY)
        # 1a: 20 + 50 - 20 = 50 m3 ; 1b: 10 + 20 - 10 + 10 (Zaehler 3) = 30 m3 ; Anteil 1a = 5/8 von 100 m3
        self.assertAlmostEqual(record['wasser']['verbrauch_1a_m3'], 50)
        self.assertAlmostEqual(record['wasser']['verbrauch_1b_m3'], 30)
        self.assertAlmostEqual(record['wasser']['menge_1a_m3'], 100 * 50 / 80, places=5)
        self.assertAlmostEqual(record['wasser']['menge_1b_m3'], 100 * 30 / 80, places=5)
        # Verbrauch 62,5 m3 * 3,13 + 50 % von 51 EUR Grundgebuehr - Schmutzwasser 1b 37,5 m3 * 2,35
        self.assertEqual(record['wasser']['verbrauchskosten_eur'], round(62.5 * 3.13, 2))
        self.assertEqual(record['wasser']['grundgebuehr_anteil_eur'], 25.5)
        self.assertEqual(record['wasser']['schmutzwasser_gutschrift_eur'], round(37.5 * 2.35, 2))
        self.assertAlmostEqual(record['wasser']['kosten_eur'], 62.5 * 3.13 + 25.5 - 37.5 * 2.35, places=2)
        # Hausstrom: 1500 - 0 ; Waermestrom: digital 5000 - (-2596) = 7596 kWh, davon 40 %
        self.assertEqual(record['strom']['hausstrom_kosten_eur'], round(1500 * 0.3058, 2))
        self.assertAlmostEqual(record['strom']['waermepumpe_kwh'], 7596)
        self.assertAlmostEqual(record['strom']['waermestrom_kwh'], 7596 * 0.4, places=3)
        self.assertEqual(record['strom']['waermestrom_kosten_eur'], round(7596 * 0.4 * 0.2227, 2))
        total = (record['wasser']['kosten_eur'] + record['strom']['hausstrom_kosten_eur']
                 + record['strom']['waermestrom_kosten_eur'])
        self.assertAlmostEqual(record['summe_eur'], total, places=2)

    def test_waermestrom_delta_with_negative_base(self):
        # digitaler Zaehler steht bei 1664 kWh: 1664 - (-2596) = 4260 kWh Waermepumpe seit der letzten Abrechnung
        with mock.patch.object(ab, 'influx_counters', return_value={'hausstrom_1a': 1006.0, 'waermepumpe': 1664.0}):
            record = ab.compute(form(), ab.load_records(), PRICES, TODAY)
        self.assertEqual(record['strom']['waermepumpe_kwh'], 4260)
        self.assertAlmostEqual(record['strom']['waermestrom_kwh'], 4260 * 0.4)

    def test_price_file_distinguishes_sewage(self):
        path = os.path.join(TMP, 'preise.csv')
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('Art, gültig ab, Preis, Einheit\nHausstrom, 1.1.2025, 30.58, Cent/kWh\n'
                         'Wasser, 1.1.2025, 3.13, Euro/qm\nSchmutzwasser, 1.1.2025, 2.35, Euro/qm\n')
        with mock.patch.object(ab, 'PRICE_FILE', path):
            prices = ORIGINAL_LOAD_PRICES()
        self.assertEqual(prices['water'], [(date(2025, 1, 1), 3.13)])
        self.assertEqual(prices['sewage'], [(date(2025, 1, 1), 2.35)])
    def test_html_shows_digital_counter_only(self):
        record = ab.compute(form(), ab.load_records(), PRICES, TODAY)
        page = ab.render_html(record)
        self.assertIn('-2.596,000', page)
        self.assertIn('5.000,000', page)
        self.assertNotIn('21.795', page)
        self.assertNotIn('anzeige_offset', record)

    def test_save_state_delete(self):
        result = ab.run(form(), TODAY)
        record = result['record']
        self.assertTrue(os.path.exists(os.path.join(ab.HTML_DIR, record['html'])))
        self.assertEqual(record['influx']['status'], 'ok')
        self.assertEqual(len(result['state']['abrechnungen']), 1)
        self.assertEqual(result['state']['letzte']['datum'], '2026-12-17')
        # naechste Abrechnung braucht spaeteres Datum
        with self.assertRaises(ab.UserError):
            ab.run(form(), TODAY)
        state = ab.run({'cmd': 'delete', 'pin': PIN, 'id': record['id']}, TODAY)
        self.assertEqual(state['abrechnungen'], [])
        self.assertFalse(os.path.exists(os.path.join(ab.HTML_DIR, record['html'])))
        self.assertEqual(state['letzte']['datum'], '2025-10-25')

    def test_validation(self):
        for bad in (form(z5=500), form(z3=90), form(datum='2025-10-25'), form(datum='2027-01-01'),
                    form(waermestrom_anteil_prozent=101), form(z4=800, z5=514.4, z6=800)):
            with self.assertRaises(ab.UserError):
                ab.compute(bad, ab.load_records(), PRICES, TODAY)

    def test_missing_strom(self):
        with mock.patch.object(ab, 'influx_counters', return_value={'hausstrom_1a': None, 'waermepumpe': None}):
            with self.assertRaises(ab.UserError) as ctx:
                ab.compute(form(), ab.load_records(), PRICES, TODAY)
        self.assertIn('hausstrom_1a_nachher', ctx.exception.missing)
        manual = form(strom={'nachher': {'hausstrom_1a': 11, 'waermepumpe': 22}})
        with mock.patch.object(ab, 'influx_counters', return_value={}):
            record = ab.compute(manual, ab.load_records(), PRICES, TODAY)
        self.assertEqual(record['delta']['waermepumpe'], 2618)

    def test_delete_rejects_bad_id(self):
        with self.assertRaises(ab.UserError):
            ab.run({'cmd': 'delete', 'pin': PIN, 'id': "x' OR 1=1"}, TODAY)


if __name__ == '__main__':
    unittest.main()
