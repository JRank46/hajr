/*
 * pv-stats-chart-card: Saeulen-/Balkendiagramm fuer die PV-Statistik im Dashboard Energie_JR.
 * Liest die Daten aus den Attributen einer Entity (binary_sensor.pv_stats).
 *
 * Konfiguration:
 *   type: custom:pv-stats-chart-card
 *   entity: binary_sensor.pv_stats
 *   title: Text
 *   unit: kWh | EUR          (Standard kWh)
 *   decimals: 1              (Nachkommastellen)
 *   orientation: vertical | horizontal
 *   stacked: true | false    (Reihen uebereinander stapeln)
 *   height: 260
 *   categories_from: buckets            -> eine Kategorie je Eintrag der Attribut-Liste (Label aus "label")
 *   categories:                         -> alternativ feste Kategorien
 *     - {label: Wallbox, base: consumers.wallbox}   (optional "value": ueberschreibt den Reihenpfad)
 *   series:
 *     - {name: PV, color: "#ff9800", value: pv}   -> Pfad relativ zur Kategorie ("" = Kategorie selbst)
 *   color_by_category: [..]             -> optional: Farbe je Kategorie (nur bei einer Reihe)
 *   show_percent: true                  -> bei stacked: Anteil am Saeulentotal in den Segmenten
 */
const PV_STATS_ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };
const pvStatsEscape = (text) => String(text).replace(/[&<>"]/g, (c) => PV_STATS_ESC[c]);

const pvStatsGet = (obj, path) => {
  if (path === undefined || path === null || path === '') return obj;
  return String(path).split('.').reduce((o, k) => (o === undefined || o === null ? undefined : o[k]), obj);
};

const pvStatsScale = (max) => {
  if (!(max > 0)) return { max: 1, step: 0.25 };
  const raw = max / 4;
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const frac = raw / pow;
  const nice = frac <= 1 ? 1 : frac <= 2 ? 2 : frac <= 2.5 ? 2.5 : frac <= 5 ? 5 : 10;
  const step = nice * pow;
  return { max: Math.ceil(max / step - 1e-9) * step, step };
};

class PvStatsChartCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity) throw new Error('entity fehlt');
    if (!Array.isArray(config.series) || !config.series.length) throw new Error('series fehlt');
    if (!config.categories && !config.categories_from) throw new Error('categories oder categories_from fehlt');
    this._config = {
      unit: 'kWh', decimals: 1, orientation: 'vertical', stacked: false, height: 260, ...config,
    };
    if (!this.shadowRoot) {
      this.attachShadow({ mode: 'open' });
      this._observer = new ResizeObserver(() => this._render());
      this._observer.observe(this);
    }
    this._state = undefined;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const state = hass.states[this._config.entity];
    if (state !== this._state) {
      this._state = state;
      this._render();
    }
  }

  getCardSize() {
    return Math.ceil((this._config ? this._config.height : 260) / 50) + 1;
  }

  _categories() {
    const attrs = (this._state && this._state.attributes) || {};
    const cfg = this._config;
    if (cfg.categories_from) {
      const list = pvStatsGet(attrs, cfg.categories_from);
      return Array.isArray(list)
        ? list.map((item, i) => ({ label: item.label, base: `${cfg.categories_from}.${i}` }))
        : [];
    }
    return cfg.categories;
  }

  _format(value) {
    const lang = (this._hass && this._hass.locale && this._hass.locale.language) || 'de';
    const d = this._config.decimals;
    return Number(value).toLocaleString(lang, { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  _render() {
    if (!this._config || !this.shadowRoot) return;
    const cfg = this._config;
    const attrs = (this._state && this._state.attributes) || {};
    const available = this._state && this._state.state !== 'unavailable' && this._state.state !== 'unknown';
    const categories = available ? this._categories() : [];
    const data = categories.map((cat) => ({
      label: cat.label,
      values: cfg.series.map((s) => {
        const path = cat.value !== undefined ? cat.value : s.value;
        const v = Number(pvStatsGet(pvStatsGet(attrs, cat.base), path));
        return Number.isFinite(v) ? Math.max(v, 0) : 0;
      }),
    }));

    const style = `
      :host { display: block; }
      ha-card { display: block; padding: 0 8px 12px; }
      .title { font-size: 1.1em; font-weight: 500; padding: 12px 8px 0; color: var(--primary-text-color); }
      .empty { padding: 24px 8px; color: var(--secondary-text-color); }
      svg { display: block; width: 100%; }
      text { fill: var(--secondary-text-color); font-size: 11px; }
      text.value { fill: var(--primary-text-color); font-size: 10px; }
      text.pct { fill: #fff; font-size: 10px; font-weight: 600; stroke: rgba(0, 0, 0, 0.45); stroke-width: 2.5px;
                 paint-order: stroke; pointer-events: none; }
      .grid { stroke: var(--divider-color, #ccc); stroke-width: 1; stroke-dasharray: 3 3; }
      .legend { display: flex; flex-wrap: wrap; justify-content: center; gap: 4px 14px; padding-top: 4px;
                font-size: 12px; color: var(--primary-text-color); }
      .dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 5px; }
    `;
    const title = cfg.title ? `<div class="title">${pvStatsEscape(cfg.title)}</div>` : '';
    if (!data.length) {
      this.shadowRoot.innerHTML = `<style>${style}</style><ha-card>${title}<div class="empty">Keine Daten</div></ha-card>`;
      return;
    }

    const width = Math.max(this.clientWidth || 600, 240);
    const height = cfg.height;
    const horizontal = cfg.orientation === 'horizontal';
    const totals = data.map((d) => (cfg.stacked ? d.values.reduce((a, b) => a + b, 0) : Math.max(...d.values)));
    const scale = pvStatsScale(Math.max(...totals));
    const unit = pvStatsEscape(cfg.unit);
    const maxLines = horizontal ? 1 : Math.max(...data.map((d) => String(d.label).split('\n').length));
    const labelWidth = Math.max(...data.map((d) => String(d.label).length)) * 6.3 + 14;
    const margin = horizontal
      ? { left: Math.max(90, labelWidth), right: 56, top: 8, bottom: 22 }
      : { left: 44, right: 10, top: 16, bottom: 14 + 12 * maxLines };
    const plotW = width - margin.left - margin.right;
    const plotH = height - margin.top - margin.bottom;
    const n = data.length;
    const slot = (horizontal ? plotH : plotW) / n;
    const groupSize = Math.min(slot * 0.7, horizontal ? 36 : 60);
    const barSize = cfg.stacked ? groupSize : groupSize / cfg.series.length;
    const colorOf = (si, ci) => (cfg.color_by_category && cfg.series.length === 1
      ? cfg.color_by_category[ci] : cfg.series[si].color);
    const toLen = (value) => (value / scale.max) * (horizontal ? plotW : plotH);
    let svg = '';

    for (let t = 0; t * scale.step <= scale.max + 1e-9; t += 1) {
      const value = t * scale.step;
      const tick = this._format(value);
      if (horizontal) {
        const x = margin.left + toLen(value);
        svg += `<line class="grid" x1="${x}" y1="${margin.top}" x2="${x}" y2="${margin.top + plotH}"/>`
          + `<text x="${x}" y="${height - 6}" text-anchor="middle">${tick}</text>`;
      } else {
        const y = margin.top + plotH - toLen(value);
        svg += `<line class="grid" x1="${margin.left}" y1="${y}" x2="${margin.left + plotW}" y2="${y}"/>`
          + `<text x="${margin.left - 6}" y="${y + 4}" text-anchor="end">${tick}</text>`;
      }
    }

    const labelStep = horizontal ? 1 : Math.max(1, Math.ceil(26 / slot));
    data.forEach((d, ci) => {
      const groupStart = (horizontal ? margin.top : margin.left) + slot * ci + (slot - groupSize) / 2;
      let offset = 0;
      d.values.forEach((value, si) => {
        const len = toLen(value);
        if (len <= 0) return;
        const tooltip = `<title>${pvStatsEscape(String(d.label).replace(/\n/g, ' '))} – ${pvStatsEscape(cfg.series[si].name)}: ${this._format(value)} ${unit}</title>`;
        let x; let y; let w; let h;
        if (horizontal) {
          x = margin.left + (cfg.stacked ? offset : 0);
          y = groupStart + (cfg.stacked ? 0 : barSize * si);
          w = len; h = barSize;
        } else {
          x = groupStart + (cfg.stacked ? 0 : barSize * si);
          y = margin.top + plotH - len - (cfg.stacked ? offset : 0);
          w = barSize; h = len;
        }
        svg += `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${colorOf(si, ci)}">${tooltip}</rect>`;
        if (cfg.show_percent && cfg.stacked && totals[ci] > 0 && (horizontal ? w >= 34 : h >= 14)) {
          const pct = `${Math.round((value / totals[ci]) * 100)} %`;
          svg += `<text class="pct" x="${x + w / 2}" y="${y + h / 2 + 4}" text-anchor="middle">${pct}</text>`;
        }
        if (cfg.stacked) offset += len;
      });
      const total = totals[ci];
      if (total > 0 && (horizontal || slot >= 34 || n <= 12)) {
        const text = this._format(total);
        if (horizontal) {
          svg += `<text class="value" x="${margin.left + toLen(total) + 4}" y="${groupStart + groupSize / 2 + 4}">${text}</text>`;
        } else {
          svg += `<text class="value" x="${groupStart + groupSize / 2}" y="${margin.top + plotH - toLen(total) - 4}" text-anchor="middle">${text}</text>`;
        }
      }
      if (horizontal) {
        svg += `<text x="${margin.left - 6}" y="${groupStart + groupSize / 2 + 4}" text-anchor="end">${pvStatsEscape(String(d.label).replace(/\n/g, ' '))}</text>`;
      } else if (ci % labelStep === 0) {
        String(d.label).split('\n').forEach((line, li) => {
          svg += `<text x="${groupStart + groupSize / 2}" y="${margin.top + plotH + 14 + 12 * li}" text-anchor="middle">${pvStatsEscape(line)}</text>`;
        });
      }
    });

    const legend = cfg.series.length > 1
      ? `<div class="legend">${cfg.series.map((s) => `<span><span class="dot" style="background:${s.color}"></span>${pvStatsEscape(s.name)}</span>`).join('')}</div>`
      : '';
    this.shadowRoot.innerHTML = `<style>${style}</style><ha-card>${title}`
      + `<svg viewBox="0 0 ${width} ${height}" height="${height}" role="img">${svg}</svg>${legend}</ha-card>`;
  }
}

/*
 * pv-stats-nav-card: Zeitraum-Navigation mit Pfeilen und einzeiliger, automatisch verkleinerter Beschriftung.
 *   type: custom:pv-stats-nav-card
 *   entity: binary_sensor.pv_stats          (Attribute label und pending)
 *   offset_entity: input_number.pv_stats_offset
 *   day_label: true                         (statt entity: Tag aus dem Offset in Tagen berechnen)
 */
class PvStatsNavCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.offset_entity || (!config.entity && !config.day_label)) {
      throw new Error('offset_entity und entity (oder day_label) fehlen');
    }
    this._config = config;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: 'open' });
      this._observer = new ResizeObserver(() => this._fit());
      this._observer.observe(this);
    }
    this._key = undefined;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const state = this._config.entity ? hass.states[this._config.entity] : undefined;
    const offset = hass.states[this._config.offset_entity];
    const key = JSON.stringify([state && state.attributes.label, state && state.attributes.pending,
      offset && offset.state]);
    if (key !== this._key) {
      this._key = key;
      this._render();
    }
  }

  getCardSize() {
    return 1;
  }

  _step(service) {
    this._hass.callService('input_number', service, { entity_id: this._config.offset_entity });
  }

  _fit() {
    const label = this.shadowRoot && this.shadowRoot.querySelector('.label');
    if (!label) return;
    let size = 20;
    label.style.fontSize = `${size}px`;
    while (size > 9 && label.scrollWidth > label.clientWidth) {
      size -= 1;
      label.style.fontSize = `${size}px`;
    }
  }

  _render() {
    if (!this._config || !this.shadowRoot) return;
    const state = this._hass && this._config.entity ? this._hass.states[this._config.entity] : undefined;
    const offset = this._hass && this._hass.states[this._config.offset_entity];
    const attrs = (state && state.attributes) || {};
    const atEnd = !offset || Number(offset.state) >= 0;
    const pending = Number(attrs.pending) > 0;
    let labelText = attrs.label || 'Lade …';
    if (this._config.day_label) {
      const date = new Date();
      date.setDate(date.getDate() + (offset ? Number(offset.state) || 0 : 0));
      const weekdays = ['Sonntag', 'Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag'];
      const two = (n) => String(n).padStart(2, '0');
      labelText = `${weekdays[date.getDay()]}, ${two(date.getDate())}.${two(date.getMonth() + 1)}.${date.getFullYear()}`;
    }
    this.shadowRoot.innerHTML = `
      <style>
        ha-card { display: block; padding: 4px 4px; }
        .row { display: flex; align-items: center; gap: 4px; }
        button { flex: 0 0 48px; height: 48px; border: 0; border-radius: 12px; cursor: pointer;
                 background: var(--secondary-background-color, #eee); color: var(--primary-text-color); }
        button:disabled { opacity: 0.35; cursor: default; }
        button ha-icon { --mdc-icon-size: 28px; }
        .label { flex: 1 1 0; min-width: 0; text-align: center; white-space: nowrap; overflow: hidden;
                 font-weight: 500; color: var(--primary-text-color); }
        .hint { text-align: center; font-size: 12px; color: var(--secondary-text-color); }
      </style>
      <ha-card>
        <div class="row">
          <button class="prev" aria-label="Zurück"><ha-icon icon="mdi:chevron-left"></ha-icon></button>
          <div class="label">${pvStatsEscape(labelText)}</div>
          <button class="next" aria-label="Weiter" ${atEnd ? 'disabled' : ''}><ha-icon icon="mdi:chevron-right"></ha-icon></button>
        </div>
        ${pending ? '<div class="hint">Berechnung läuft, Werte werden noch ergänzt …</div>' : ''}
      </ha-card>`;
    this.shadowRoot.querySelector('.prev').addEventListener('click', () => this._step('decrement'));
    this.shadowRoot.querySelector('.next').addEventListener('click', () => this._step('increment'));
    this._fit();
  }
}

/*
 * pv-stats-progress-card: Fortschrittsbalken fuer die Amortisation.
 *   type: custom:pv-stats-progress-card
 *   entity: binary_sensor.pv_stats
 *   title: Amortisation PV-Anlage
 *   value: overall.save.sum        (bisher erzielte Ersparnis/Ertraege in EUR)
 *   total: overall.invest          (Investition in EUR)
 */
class PvStatsProgressCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity || !config.value || !config.total) throw new Error('entity, value und total fehlen');
    this._config = config;
    if (!this.shadowRoot) this.attachShadow({ mode: 'open' });
    this._state = undefined;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const state = hass.states[this._config.entity];
    if (state !== this._state) {
      this._state = state;
      this._render();
    }
  }

  getCardSize() {
    return 2;
  }

  _render() {
    if (!this._config || !this.shadowRoot) return;
    const cfg = this._config;
    const attrs = (this._state && this._state.attributes) || {};
    const value = Number(pvStatsGet(attrs, cfg.value));
    const total = Number(pvStatsGet(attrs, cfg.total));
    const ok = Number.isFinite(value) && Number.isFinite(total) && total > 0;
    const lang = (this._hass && this._hass.locale && this._hass.locale.language) || 'de';
    const money = (v) => `${Number(v).toLocaleString(lang, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} €`;
    const percent = ok ? (value / total) * 100 : 0;
    const width = Math.min(Math.max(percent, 0), 100);
    const body = ok
      ? `<div class="bar"><div class="fill" style="width:${width}%"></div><div class="pct">${percent.toLocaleString(lang, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} %</div></div>
         <div class="info"><span>${money(value)} von ${money(total)} amortisiert</span><span>Offen: ${money(Math.max(total - value, 0))}</span></div>`
      : '<div class="empty">Keine Daten</div>';
    this.shadowRoot.innerHTML = `
      <style>
        ha-card { display: block; padding: 12px 16px 16px; }
        .title { font-size: 1.1em; font-weight: 500; color: var(--primary-text-color); margin-bottom: 10px; }
        .bar { position: relative; height: 28px; border-radius: 14px; overflow: hidden;
               background: var(--secondary-background-color, #e0e0e0); }
        .fill { height: 100%; min-width: 4px; background: linear-gradient(90deg, #ff9800, #5c9d4d); border-radius: 14px; }
        .pct { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
               font-size: 13px; font-weight: 500; color: var(--primary-text-color); }
        .info { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; margin-top: 8px;
                font-size: 13px; color: var(--secondary-text-color); }
        .empty { color: var(--secondary-text-color); }
      </style>
      <ha-card>${cfg.title ? `<div class="title">${pvStatsEscape(cfg.title)}</div>` : ''}${body}</ha-card>`;
  }
}

/*
 * pv-stats-summary-card: Verbrauchstabelle und Kennzahlen des gewaehlten Zeitraums.
 *   type: custom:pv-stats-summary-card
 *   entity: binary_sensor.pv_stats
 *   title: Energie im Zeitraum
 */
class PvStatsSummaryCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity) throw new Error('entity fehlt');
    this._config = config;
    if (!this.shadowRoot) this.attachShadow({ mode: 'open' });
    this._state = undefined;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const state = hass.states[this._config.entity];
    if (state !== this._state) {
      this._state = state;
      this._render();
    }
  }

  getCardSize() {
    return 8;
  }

  _render() {
    if (!this._config || !this.shadowRoot) return;
    const attrs = (this._state && this._state.attributes) || {};
    const lang = (this._hass && this._hass.locale && this._hass.locale.language) || 'de';
    const num = (v, d) => Number(v).toLocaleString(lang, { minimumFractionDigits: d, maximumFractionDigits: d });
    const consumers = attrs.consumers;
    const save = attrs.save;
    const storage = attrs.save_storage;
    const gridCost = attrs.grid_cost || { house_kwh: 0, heat_kwh: 0, house: 0, heat: 0 };
    const title = this._config.title ? `<div class="title">${pvStatsEscape(this._config.title)}</div>` : '';
    const style = `
      <style>
        ha-card { display: block; padding: 0 16px 16px; color: var(--primary-text-color); }
        .title { font-size: 1.1em; font-weight: 500; padding: 12px 0 8px; }
        .empty { padding: 12px 0; color: var(--secondary-text-color); }
        table { border-collapse: collapse; width: 100%; }
        th, td { border: 1px solid var(--primary-text-color, #000); padding: 3px 8px; text-align: right; }
        th { font-weight: 700; }
        th.left, td.left { text-align: left; }
        td.left { font-weight: 400; }
        .blank { border: 0 !important; }
        .list { margin-top: 14px; }
        .row { display: flex; justify-content: space-between; gap: 12px; padding: 3px 0; }
        .row.bold span:first-child { font-weight: 700; }
        .row.sub { padding-left: 0; }
        .gap { height: 14px; }
        .warn { margin-top: 10px; font-size: 12px; color: var(--secondary-text-color); }
      </style>`;
    if (!consumers || !save || !storage) {
      this.shadowRoot.innerHTML = `${style}<ha-card>${title}<div class="empty">Keine Daten verfügbar.</div></ha-card>`;
      return;
    }
    const names = [['wallbox', 'Wallbox'], ['heatpump', 'Wärmepumpe'], ['house_1a', 'Haus 1a'], ['house_1b', 'Haus 1b']];
    const rows = names.map(([key, name]) => {
      const c = consumers[key];
      return `<tr><td class="left">${name}</td><td>${num(c.total, 0)}</td><td>${num(c.pv, 0)}</td>`
        + `<td>${num(c.bat, 0)}</td><td>${num(c.grid, 0)}</td></tr>`;
    }).join('');
    const sum = { total: 0, pv: 0, bat: 0, grid: 0 };
    names.forEach(([key]) => Object.keys(sum).forEach((k) => { sum[k] += Number(consumers[key][k]) || 0; }));
    const autarky = sum.total > 0 ? ((sum.total - sum.grid) / sum.total) * 100 : 0;
    const sumRow = `<tr><th class="left">Summe</th><th>${num(sum.total, 0)}</th><th>${num(sum.pv, 0)}</th>`
      + `<th>${num(sum.bat, 0)}</th><th>${num(sum.grid, 0)}</th></tr>`
      + `<tr><th class="left">Autarkiegrad</th><th colspan="4">${num(autarky, 0)} %</th></tr>`;
    const line = (label, value, cls = '') => `<div class="row ${cls}"><span>${label}</span><span>${value}</span></div>`;
    const eur = (v) => `${num(v, 0)} €`;
    const kwh = (v) => `${num(v, 1)} kWh`;
    this.shadowRoot.innerHTML = `${style}<ha-card>${title}
      <table>
        <tr><td class="blank"></td><th colspan="4" style="text-align:center">Verbrauch in kWh</th></tr>
        <tr><th class="left">Verbraucher</th><th>Gesamt</th><th>PV</th><th>Speicher</th><th>Netz</th></tr>
        ${rows}
        ${sumRow}
      </table>
      <div class="list">
        ${line('PV Erzeugung:', kwh(attrs.gen), 'bold')}
        ${line('Speicher geladen:', kwh(attrs.chg), 'bold')}
        ${line('Speicher entladen:', kwh(attrs.dis), 'bold')}
        <div class="gap"></div>
        ${line('Netzbezug:', eur(gridCost.house + gridCost.heat), 'bold')}
        ${line('Hausstrom', eur(gridCost.house))}
        ${line('Wärmestrom', eur(gridCost.heat))}
        <div class="gap"></div>
        ${line('Ersparnis + Einspeisevergütung', eur(save.sum), 'bold')}
        ${line('E-Auto', eur(save.ev))}
        ${line('Wärmepumpe', eur(save.heatpump))}
        ${line('Hausstrom', eur(save.house))}
        ${line('Einspeisevergütung', eur(save.feed))}
        <div class="gap"></div>
        ${line('Ersparnisbeitrag Speicher:', eur(storage.sum), 'bold')}
      </div>
      ${attrs.price_missing ? '<div class="warn">⚠️ Für Teile des Zeitraums fehlt ein Preis in der Verbrauchspreise.csv.</div>' : ''}
    </ha-card>`;
  }
}

[
  ['pv-stats-chart-card', PvStatsChartCard, 'PV Statistik Diagramm',
    'Saeulen- und Balkendiagramm aus den Attributen von binary_sensor.pv_stats'],
  ['pv-stats-nav-card', PvStatsNavCard, 'PV Statistik Navigation',
    'Pfeil-Navigation durch Wochen, Monate und Jahre'],
  ['pv-stats-progress-card', PvStatsProgressCard, 'PV Statistik Amortisation',
    'Fortschrittsbalken fuer die Amortisation der PV-Anlage'],
  ['pv-stats-summary-card', PvStatsSummaryCard, 'PV Statistik Zusammenfassung',
    'Verbrauchstabelle und Kennzahlen des gewaehlten Zeitraums'],
].forEach(([type, klass, name, description]) => {
  if (customElements.get(type)) return;
  customElements.define(type, klass);
  window.customCards = window.customCards || [];
  window.customCards.push({ type, name, description });
});
