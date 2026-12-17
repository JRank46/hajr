# Abrechnung Strom und Wasser (Buchenstraße 1a)

## Zweck

Der Reiter `Abrechnung` im Dashboard `Energie_JR` erstellt eine Strom- und
Wasserabrechnung für den Haushalt 1a. Er ersetzt die frühere
Zeitraum-Auswertung (siehe `docs/energieabrechnung-influxdb.md`). Der Reiter
ist durch eine PIN geschützt.

## Bedienung

1. PIN eingeben (`Sperren` oder 10 Minuten Inaktivität schließt den Reiter wieder;
   ein Neuladen der Seite sperrt ebenfalls).
2. Eingaben: Abrechnungsdatum, Wasserzähler (Hauptzähler), Zähler 3 bis 9,
   Wärmestromanteil 1a (in %) und Grundgebühr Wasserzähler (in €). Die
   Platzhalter zeigen die Stände der letzten Abrechnung, Wärmestromanteil und
   Grundgebühr sind mit den letzten Werten vorbelegt. Dezimalkomma und
   Dezimalpunkt sind erlaubt.
3. `Berechnen` zeigt Deltas und Kosten, ohne etwas zu speichern.
   `Abrechnung speichern` legt Datensatz und HTML ab.
4. Die Liste `Abrechnungen` verlinkt die HTML-Dateien. Das Papierkorb-Symbol
   löscht eine Abrechnung (Debugging); danach gilt die jeweils letzte
   verbleibende Abrechnung als Vorwert, ohne Abrechnung der Referenzdatensatz
   (siehe unten). Der Referenzdatensatz selbst ist nicht löschbar.

| Zähler | Bedeutung |
| --- | --- |
| Zähler 3 | 1b Kaltwasser nicht aufbereitet |
| Zähler 4 / 5 / 6 | 1a Vorlauf warm / Kaltwasser / Rücklauf warm |
| Zähler 7 / 8 / 9 | 1b Kaltwasser / Rücklauf warm / Vorlauf warm |

## Berechnung

Alle Zählerstände sind absolut; gerechnet wird mit den Deltas zur letzten
Abrechnung. Ein kleinerer neuer Stand wird abgelehnt.

- `Verbrauch_1x = Kaltwasser + Warmwasser Vorlauf − Warmwasser Rücklauf`
  (je Delta, für 1a und 1b getrennt; bei 1b zusätzlich
  `+ Kaltwasser nicht aufbereitet` aus Zähler 3)
- `Anteil 1a = Verbrauch_1a / (Verbrauch_1a + Verbrauch_1b)`, `Anteil 1b = 1 − Anteil 1a`
- `Wasserverbrauch 1a = Delta Wasserzähler × Anteil 1a × Wasserpreis`
- `Grundgebühr 1a = 50 % × Grundgebühr Wasserzähler`
- `Gegenrechnung Schmutzwasser = Delta Wasserzähler × Anteil 1b × Schmutzwasserpreis`:
  1a zahlt das Schmutzwasser für das ganze Haus, der Anteil von 1b wird
  abgezogen
- `Wasserkosten 1a = Wasserverbrauch 1a + Grundgebühr 1a − Gegenrechnung Schmutzwasser`
- `Hausstrom 1a = Delta Zähler Haus 1a × Preis Hausstrom`
- `Wärmestrom 1a = Delta Wärmepumpe × Wärmestromanteil 1a / 100 × Preis Wärmestrom`
- `Summe = Hausstrom 1a + Wärmestrom 1a + Wasser 1a`

Die Zähler `Haus 1a` (`shelly3em63g3_e4b063f69434_energie`) und `Wärmepumpe`
(`warmepumpe_shelly3em63g3_48f6eeaa67bc_energie`) liest das Skript aus der
InfluxDB: letzter Wert bis zum Ende des Abrechnungstags. Der Vorwert stammt aus
der letzten gespeicherten Abrechnung (zunächst aus dem Referenzdatensatz).
Liefert die InfluxDB keinen Wert, zeigt der Reiter Felder zur manuellen Eingabe
des aktuellen digitalen Zählerstands.

## Referenzdatensatz

Beim ersten Aufruf schreibt das Skript den Referenzdatensatz (`id: referenz`,
Konstante `REFERENCE` in `tools/abrechnung.py`) als ersten Eintrag in
`/config/abrechnung_1a.json`. Er enthält die Stände der letzten Abrechnung vom
25.10.2025 und ermöglicht die erste Abrechnung direkt im Dashboard.

| Zähler | Referenzwert | Hinweis |
| --- | --- | --- |
| Wasserzähler | 261 | |
| Zähler 3 | 96,6 | |
| Zähler 4 / 5 / 6 | 812,68 / 514,4 / 527,6 | |
| Zähler 7 / 8 / 9 | 341,65 / 964,85 / 1401,8 | |
| Wärmestrom (digital) | −2596 kWh | analog 21795 kWh − 24391 kWh |
| Hausstrom 1a (digital) | 0 kWh | wird erst seit dem digitalen Zähler abgerechnet |
| Wärmestromanteil 1a | 40 % | wird im Formular vorbelegt |
| Grundgebühr Wasserzähler | 51 € | wird im Formular vorbelegt |

Der Wärmestrom besteht aus dem analogen Zähler (bis zum Einbau des digitalen
Zählers) und dem digitalen Zähler in der InfluxDB. Beim Start des digitalen
Zählers (InfluxDB-Wert 0 kWh) stand der analoge Zähler auf 24391 kWh. Zwischen
der letzten Abrechnung (analog 21795 kWh) und dem Start des digitalen Zählers
wurden also 24391 − 21795 = 2596 kWh verbraucht. Alle
Stände werden daher als digitaler Wert gespeichert; der analoge Stand ist
`digital + 24391`. Der analoge Stand vom 25.10.2025 ist damit −2596 kWh
digital, und das Delta zum aktuellen digitalen Zähler stimmt:
`Delta = aktueller digitaler Stand + 2596 kWh` (bei 1664 kWh also 4260 kWh).
HTML-Abrechnungen und im Reiter erscheint der Wärmestromzähler als
Analogäquivalent (`digital + 24391`, Feld `anzeige_offset`); die Deltas bleiben
unverändert.

Annahme: Beide digitalen Zähler (Haus 1a und Wärmestrom) starteten in der
InfluxDB bei 0 kWh. Der erste InfluxDB-Wert lässt sich prüfen mit:

```sql
SELECT FIRST("value") FROM "kWh" WHERE "entity_id" = 'warmepumpe_shelly3em63g3_48f6eeaa67bc_energie'
```

Weicht er von 0 ab, `ANALOG_OFFSET` und `REFERENCE` in `tools/abrechnung.py`
anpassen (analog = digital + Offset) und die Datei `/config/abrechnung_1a.json`
vor der ersten Abrechnung löschen, damit der Referenzdatensatz neu angelegt
wird.

Preise stammen aus `Verbrauchspreise.csv` (Arten `Hausstrom`, `Wärmestrom`,
`Wasser`, `Schmutzwasser`); es gilt der neueste Eintrag mit `gültig ab` ≤
Abrechnungsdatum.
Fehlt ein Preis, wird die Abrechnung abgelehnt. Das Abrechnungsdatum muss nach
der letzten Abrechnung liegen und darf nicht in der Zukunft liegen.

## Ablage

| Was | Wo |
| --- | --- |
| Datensätze (je Abrechnung vollständig: Stände, Deltas, Preise, Kosten) | `/config/abrechnung_1a.json` |
| HTML im Format DIN A4 (Druck über den Browser) | `/config/www/abrechnung/Abrechnung_1a_<ID>.html`, erreichbar unter `/local/abrechnung/...` |
| InfluxDB `HomeAssistant`, Messung `abrechnung_1a` (Tags `haushalt`, `datensatz`) | optional, nur Hinweis im Datensatz bei Fehler (`influx.status`) |

Die ID enthält eine Zufallskennung. Dateien unter `/local/` sind in Home
Assistant ohne Anmeldung abrufbar; nur die Kenntnis des Links schützt sie.

Das Löschen entfernt Datensatz und HTML; den Punkt in der InfluxDB entfernt
das Skript nur, wenn der Influx-Benutzer `DELETE`-Rechte besitzt (sonst bleibt
er bestehen, ohne Fehlermeldung).

## Technik

```
custom:abrechnung-card (www/abrechnung-card.js)
  -> shell_command.abrechnung (WebSocket call_service mit return_response)
  -> tools/abrechnung.py <payload>   (URL-sicheres Base64-JSON mit cmd, pin, Eingaben)
```

Befehle: `state`, `preview`, `save`, `delete`. Das Skript prüft die PIN bei
jedem Aufruf (gesalzener SHA-256-Hash in `tools/abrechnung.py`). Es nutzt
Zeitzone, InfluxDB-Zugang (`secrets.yaml`) und Zählerquellen aus
`tools/pv_statistik.py` mit.

## Bereitstellung

`sensors/pv_statistik_shell_command.yaml` enthält den Befehl `abrechnung` und
ist bereits in `configuration.yaml` eingebunden. Dateien übertragen:

```powershell
python syncPvCharge.py --mode samba --share "\\192.168.2.18\config"
```

Danach Home Assistant neu starten (neuer `shell_command`) und die Browserseite
hart neu laden (Ctrl+F5). Der Influx-Benutzer braucht für die Ablage
Schreibrechte auf `HomeAssistant`.

## Tests

```powershell
cd tools
python -m unittest test_abrechnung -v
```
