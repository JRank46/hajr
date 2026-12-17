# PV Statistik

## Zweck

Der Reiter `PV Statistik` im Dashboard `Energie_JR` zeigt fuer Tag, Woche, Monat
oder Jahr, woher Wallbox, Waermepumpe sowie Haus 1a und Haus 1b ihren Strom
beziehen (PV, Speicher, Netz) und wie viel Geld PV und Speicher dabei sparen.
Die Tagessicht ist zusaetzlich im Reiter `Energiefluss` (24h Statistik)
vorhanden.

## Bedienung

- `Ansicht` (`input_select.pv_stats_period`) waehlt Tag, Woche, Monat oder Jahr.
- Die Pfeile blaettern ueber `input_number.pv_stats_offset` (0 = aktueller
  Zeitraum, -1 = vorheriger usw.). Beim Wechsel der Ansicht springt der Offset
  auf 0 zurueck.
- Diagramme: Verbrauch (Saeulen je Verbraucher nach PV, Speicher, Netz mit
  Prozentanteilen in den Segmenten), PV Erzeugung und Speicher,
  Verbrauch im Verlauf (Woche: Tage zweizeilig als Wochentag/Datum, Monat:
  Kalenderwochen, Jahr: Monate, Tag: Stunden), Ersparnis im Verlauf (E-Auto,
  Waermepumpe, Hausstrom, Einspeiseverguetung), die Gesamtersparnis durch PV +
  Speicher + Einspeiseverguetung und durch den Speicher allein ueber den
  gesamten Datenbestand (jeweils mit zusaetzlichem Balken "Gesamt") sowie ein Fortschrittsbalken zur Amortisation der
  PV-Anlage (Investition `INVESTMENT_EUR` = 23.350 EUR in
  `tools/pv_statistik.py`).
- Die Navigation (Pfeile und einzeilige, automatisch verkleinerte
  Zeitraum-Beschriftung) ist die Karte `custom:pv-stats-nav-card`.

## Datenfluss

```
InfluxDB -> tools/pv_statistik.py -> shell_command.pv_statistik
         -> automations/pv_statistik.yaml (Event pv_stats_updated)
         -> binary_sensor.pv_stats (Attribute) -> custom:pv-stats-chart-card
```

- `automations/pv_statistik.yaml` laeuft im Modus `restart` bei Wechsel von
  Ansicht oder Offset, alle 5 Minuten und beim Start von Home Assistant.
- Das Ergebnis steht als Attribute in `binary_sensor.pv_stats` (Domain
  `binary_sensor`, damit die InfluxDB-Anbindung die grossen Attribute nicht
  mitschreibt; zusaetzlich ist die Entity vom Recorder ausgeschlossen).
- `www/pv-stats-chart-card.js` ist eine eigene Lovelace-Karte (SVG) fuer
  Saeulen und Balken, eingebunden ueber `dashboards/resources.yaml`.

## Datenquellen (InfluxDB `HomeAssistant`)

Gleiche Zaehler wie in `docs/energieabrechnung-influxdb.md`:

| Groesse | Messung | `entity_id`-Tag | Umrechnung |
| --- | --- | --- | --- |
| Haus 1a | `kWh` | `shelly3em63g3_e4b063f69434_energie` | keine |
| Haus 1b (Zaehler) | `kWh` | `shelly_3em_2_energie` | Wallbox abziehen |
| Waermepumpe | `kWh` | `warmepumpe_shelly3em63g3_48f6eeaa67bc_energie` | keine |
| Wallbox | `Wh` | `go_echarger_325099_total_energy_charged` | durch 1000 |
| Speicher geladen | `kWh` | `geladene_energie` | keine |
| Speicher entladen | `kWh` | `entladene_energie` | keine |
| PV Erzeugung | `kWh` | `pv_energie` | keine |
| Einspeisung | `Wh` | `smart_meter_ts_65a_3_eingespeiste_wirkenergie` | durch 1000 |
| Netzbezug | `Wh` | `smart_meter_ts_65a_3_bezogene_wirkenergie` | durch 1000 |

## Zuordnung der Quellen

Das Skript bildet aus den Zaehlerstaenden 15-Minuten-Scheiben (Zeitzone
Europe/Berlin) und rechnet je Scheibe:

1. Verbrauch = Wallbox + Waermepumpe + Haus 1a + Haus 1b
   (Haus 1b = Zaehler 1b - Wallbox; ein Zeitversatz zwischen beiden Zaehlern
   wird innerhalb des Tages in die naechste Scheibe uebertragen).
2. Netz = min(Netzbezug, Verbrauch); Speicher = min(Entladung, Verbrauch - Netz);
   PV = Rest.
3. Der Netzanteil wird gleichmaessig auf die gleichzeitig verbrauchenden
   Verbraucher verteilt. Hat ein Verbraucher weniger Bedarf als sein Anteil,
   wird er voll bedient und der Rest auf die uebrigen verteilt.
4. Den danach offenen Bedarf jedes Verbrauchers decken Speicher und PV im
   Verhaeltnis ihrer Anteile an der Scheibe.

Die Auswertung beginnt am ersten Tag, ab dem alle Zaehler Daten liefern
(aktuell 24.09.2026).

## Cache

Fertige Tage werden in `/config/pv_statistik_cache.json` abgelegt; nur der
aktuelle Tag wird laufend neu berechnet. Beim ersten Lauf werden alle Tage
nachgeholt (Zeitbudget 40 s je Aufruf, `shell_command` bricht nach 60 s ab;
bleiben Tage offen, zeigt der Reiter einen Hinweis und der naechste Lauf macht
weiter). Wird die Zuordnung geaendert, `CACHE_VERSION` in
`tools/pv_statistik.py` erhoehen oder die Cache-Datei loeschen.

## Preise

`Verbrauchspreise.csv` (wird mit `syncPvCharge.py` nach `/config` kopiert;
ersetzt die frueheren `Strompreis.csv`):

```
Art, gültig ab, Preis, Einheit
Hausstrom, 1.1.2026, 30.58, Cent/kWh
Wärmestrom, 1.1.2026, 22.27, Cent/kWh
Einspeisung, 1.1.2026, 0, Cent/kWh
Einspeisung, 16.10.2026,7.11, Cent/kWh
Wasser, 1.1.2026, 2.5, Euro/qm
```

- Einheit `Cent...` wird durch 100 geteilt, `Euro...` unveraendert uebernommen.
  Zeilen anderer Arten (z.B. `Wasser`) ignoriert die PV-Statistik.
- Je Tag gilt der neueste Eintrag mit `gültig ab` <= Tag. Preisaenderungen
  werden als zusaetzliche Zeilen mit neuem Datum eingetragen.
- Wallbox, Haus 1a und Haus 1b werden mit `Hausstrom`, die Waermepumpe mit
  `Wärmestrom` bewertet.
- Ersparnis = Energie aus PV und Speicher x Preis, dazu die
  Einspeiseverguetung = eingespeiste Energie x Preis `Einspeisung`. Die
  Ersparnis durch den Speicher allein beruecksichtigt nur die Energie aus dem
  Speicher (ohne Einspeiseverguetung).
- Netzbezug-Kosten (Block "Netzbezug" in "Energie im Zeitraum"): Waermestrom =
  Netzanteil der Waermepumpe x Preis `Wärmestrom`; Hausstrom = (gesamter
  Netzbezug laut Smart Meter - Netzanteil der Waermepumpe) x Preis `Hausstrom`,
  je Tag mit dem an diesem Tag gueltigen Preis.
- Die Amortisation setzt die Summe aus Ersparnis und Einspeiseverguetung seit
  Datenbeginn ins Verhaeltnis zur Investition.
- Fehlt fuer einen Tag mit Daten ein Preis, wird die Ersparnis dort mit 0
  gerechnet und der Reiter zeigt einen Hinweis.

## Bereitstellung

`configuration.yaml` benoetigt (Neustart von Home Assistant erforderlich):

```yaml
shell_command: !include sensors/pv_statistik_shell_command.yaml
recorder:
  exclude:
    entities:
      - binary_sensor.pv_stats
```

Dateien uebertragen:

```powershell
python syncPvCharge.py --mode samba --share "\\192.168.2.18\config"
```

Danach Home Assistant neu starten und die Browserseite hart neu laden
(Ctrl+F5), damit die neue Karte aus `resources.yaml` geladen wird.

Manueller Test auf dem Rechner (liest `secrets.yaml` aus dem angegebenen
Verzeichnis, schreibt den Cache nach `PV_STATS_CACHE`):

```powershell
$env:PV_STATS_CONFIG_DIR = '\\192.168.2.18\config'
$env:PV_STATS_CACHE = "$env:TEMP\pv_stats_cache.json"
$env:PV_STATS_PRICES = 'C:\GitRepos\hajr\Verbrauchspreise.csv'
python tools\pv_statistik.py week 0
```
