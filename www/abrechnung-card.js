/*
 * abrechnung-card: PIN-geschuetzte Strom- und Wasserabrechnung Buchenstrasse 1a (Dashboard Energie_JR).
 * Alle Berechnungen und Pruefungen laufen in tools/abrechnung.py (shell_command.abrechnung); die Karte
 * sendet die PIN bei jedem Aufruf mit, der Server prueft sie.
 *
 * Konfiguration:
 *   type: custom:abrechnung-card
 *   title: Abrechnung Buchenstraße 1a   (optional)
 */
const ABR_ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };
const abrEscape = (text) => String(text ?? '').replace(/[&<>"]/g, (c) => ABR_ESC[c]);
const abrNum = (value, decimals = 2) => Number(value).toLocaleString('de-DE', {
  minimumFractionDigits: decimals, maximumFractionDigits: decimals,
});
const abrEur = (value) => `${abrNum(value, 2)} €`;
const abrDate = (iso) => (iso ? iso.split('-').reverse().join('.') : '');

const ABR_METERS = ['wasser', 'z3', 'z4', 'z5', 'z6', 'z7', 'z8', 'z9'];
const ABR_STROM_FIELDS = {
  hausstrom_1a_nachher: ['Hausstrom 1a – aktueller digitaler Zählerstand (kWh)', 'nachher', 'hausstrom_1a'],
  waermepumpe_nachher: ['Wärmestrom – aktueller digitaler Zählerstand (kWh)', 'nachher', 'waermepumpe'],
};
const ABR_IDLE_MS = 10 * 60 * 1000;

// Die PIN bleibt nur im Arbeitsspeicher dieser Seite (Neuladen sperrt) und verfaellt nach Inaktivitaet.
const abrSession = { pin: null, lastUse: 0 };

const abrToUrlSafeBase64 = (text) => {
  const bytes = new TextEncoder().encode(text);
  let binary = '';
  bytes.forEach((b) => { binary += String.fromCharCode(b); });
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_');
};

const abrParse = (text) => {
  const clean = String(text ?? '').trim().replace(',', '.');
  if (clean === '') return null;
  const value = Number(clean);
  return Number.isFinite(value) ? value : NaN;
};

class AbrechnungCard extends HTMLElement {
  setConfig(config) {
    this._config = { title: 'Abrechnung Buchenstraße 1a', ...config };
    if (!this.shadowRoot) this.attachShadow({ mode: 'open' });
    this._info = null;
    this._loadTried = false;
    const now = new Date();
    const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
    this._form = { datum: today, strom: {} };
    this._preview = null;
    this._message = null;
    this._missing = [];
    this._busy = false;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._loadTried && this._unlocked()) {
      this._loadTried = true;
      this._load();
    }
  }

  getCardSize() { return 12; }

  _unlocked() {
    if (abrSession.pin && Date.now() - abrSession.lastUse > ABR_IDLE_MS) abrSession.pin = null;
    return !!abrSession.pin;
  }

  async _call(cmd, data = {}) {
    const payload = abrToUrlSafeBase64(JSON.stringify({ ...data, cmd, pin: abrSession.pin }));
    const result = await this._hass.callWS({
      type: 'call_service',
      domain: 'shell_command',
      service: 'abrechnung',
      service_data: { payload },
      return_response: true,
    });
    const out = result.response || {};
    let parsed;
    try {
      parsed = JSON.parse(out.stdout || '');
    } catch (err) {
      throw new Error(out.stderr || 'Keine gültige Antwort vom Abrechnungsskript');
    }
    abrSession.lastUse = Date.now();
    return parsed;
  }

  async _run(action) {
    this._busy = true;
    this._message = null;
    this._render();
    try {
      await action();
    } catch (err) {
      this._message = { type: 'error', text: err.message || String(err) };
    }
    this._busy = false;
    this._render();
  }

  _lock() {
    abrSession.pin = null;
    this._info = null;
    this._preview = null;
    this._message = null;
    this._loadTried = false;
    this._render();
  }

  _unlock(pin) {
    abrSession.pin = pin;
    abrSession.lastUse = Date.now();
    this._loadTried = true;
    return this._load();
  }

  async _load() {
    await this._run(async () => {
      const result = await this._call('state');
      if (!result.ok) {
        abrSession.pin = null;
        throw new Error(result.error);
      }
      this._applyState(result);
    });
  }

  _applyState(state) {
    this._info = state;
    if (this._form.waermestrom_anteil_prozent === undefined && state.letzte.waermestrom_anteil_prozent != null) {
      this._form.waermestrom_anteil_prozent = String(state.letzte.waermestrom_anteil_prozent).replace('.', ',');
    }
    if (this._form.grundgebuehr_eur === undefined && state.letzte.grundgebuehr_eur != null) {
      this._form.grundgebuehr_eur = String(state.letzte.grundgebuehr_eur).replace('.', ',');
    }
  }

  _payload() {
    const form = this._form;
    const data = { datum: form.datum, strom: { nachher: {} } };
    const invalid = [];
    [...ABR_METERS, 'waermestrom_anteil_prozent', 'grundgebuehr_eur'].forEach((key) => {
      const value = abrParse(form[key]);
      if (value === null || Number.isNaN(value)) invalid.push(key);
      data[key] = value;
    });
    Object.entries(form.strom).forEach(([field, text]) => {
      const meta = ABR_STROM_FIELDS[field];
      const value = abrParse(text);
      if (meta && value !== null) data.strom[meta[1]][meta[2]] = value;
    });
    return { data, invalid };
  }

  async _calculate(save) {
    const { data, invalid } = this._payload();
    if (!data.datum) {
      this._message = { type: 'error', text: 'Bitte ein Abrechnungsdatum wählen.' };
      this._render();
      return;
    }
    if (invalid.length) {
      this._message = { type: 'error', text: 'Bitte alle Zählerstände, den Wärmestromanteil und die Grundgebühr als Zahl eintragen.' };
      this._render();
      return;
    }
    await this._run(async () => {
      this._missing = [];
      const result = await this._call(save ? 'save' : 'preview', data);
      if (!result.ok) {
        this._missing = result.missing || [];
        this._preview = null;
        throw new Error(result.error);
      }
      this._preview = result.record;
      if (save) {
        this._applyState(result.state);
        const influx = result.record.influx && result.record.influx.status;
        this._message = {
          type: 'ok',
          text: `Abrechnung gespeichert.${influx === 'ok' ? '' : ' Hinweis: Ablage in der InfluxDB nicht möglich.'}`,
        };
        this._form = { datum: this._form.datum, waermestrom_anteil_prozent: this._form.waermestrom_anteil_prozent, strom: {} };
      }
    });
  }

  async _delete(id, datum) {
    if (!window.confirm(`Abrechnung vom ${abrDate(datum)} wirklich löschen?`)) return;
    await this._run(async () => {
      const result = await this._call('delete', { id });
      if (!result.ok) throw new Error(result.error);
      this._applyState(result);
      this._preview = null;
      this._message = { type: 'ok', text: 'Abrechnung gelöscht.' };
    });
  }

  _renderLocked() {
    return `
      <div class="lock">
        <div class="lock-title">Geschützter Bereich</div>
        <form id="pin-form">
          <input id="pin" type="password" inputmode="numeric" autocomplete="off" placeholder="PIN" maxlength="12" />
          <button type="submit">Entsperren</button>
        </form>
      </div>`;
  }

  _renderForm() {
    const form = this._form;
    const last = this._info.letzte;
    const labels = this._info.labels;
    const field = (key, label, hint) => `
      <label>${abrEscape(label)}
        <input data-key="${key}" type="text" inputmode="decimal" value="${abrEscape(form[key] ?? '')}"
               placeholder="${hint}" />
      </label>`;
    const meterFields = ABR_METERS.map((key) => field(
      key, labels[key], `zuletzt ${abrNum(last.zaehler[key], 3)}`)).join('');
    const stromFields = this._missing.map((key) => {
      const meta = ABR_STROM_FIELDS[key];
      if (!meta) return '';
      return `
        <label>${abrEscape(meta[0])}
          <input data-strom="${key}" type="text" inputmode="decimal" value="${abrEscape(form.strom[key] ?? '')}" />
        </label>`;
    }).join('');
    return `
      <div class="section">
        <div class="section-title">Neue Abrechnung</div>
        <div class="hint">Letzte Abrechnung (bzw. Referenzstand): ${abrDate(last.datum)}. Alle Zählerstände sind absolute Stände.
          Hausstrom 1a und Wärmestrom liest das System aus der InfluxDB.</div>
        <div class="grid">
          <label>Abrechnungsdatum
            <input data-key="datum" type="date" value="${abrEscape(form.datum)}" />
          </label>
          ${meterFields}
          ${field('waermestrom_anteil_prozent', 'Wärmestromanteil 1a (%)', 'z. B. 50')}
          ${field('grundgebuehr_eur', 'Grundgebühr Wasserzähler (€)', last.grundgebuehr_eur != null ? `zuletzt ${abrNum(last.grundgebuehr_eur, 2)}` : 'z. B. 51')}
        </div>
        ${stromFields ? `<div class="hint warn">Stromzählerstände manuell ergänzen:</div><div class="grid">${stromFields}</div>` : ''}
        <div class="buttons">
          <button id="btn-preview" ${this._busy ? 'disabled' : ''}>Berechnen</button>
          <button id="btn-save" class="primary" ${this._busy ? 'disabled' : ''}>Abrechnung speichern</button>
        </div>
      </div>`;
  }

  _renderPreview() {
    const r = this._preview;
    if (!r) return '';
    const row = (label, value, strong) => `<tr class="${strong ? 'strong' : ''}"><td>${label}</td><td class="n">${value}</td></tr>`;
    const meter = (key) => {
      const shift = (r.anzeige_offset && r.anzeige_offset[key]) || 0;
      const label = this._info.labels[key] || (key === 'hausstrom_1a' ? 'Hausstrom 1a' : 'Wärmestrom (Wärmepumpe)');
      return `
      <tr><td>${abrEscape(label)}</td>
          <td class="n">${abrNum(r.vorher[key] + shift, 3)}</td><td class="n">${abrNum(r.zaehler[key] + shift, 3)}</td>
          <td class="n">${abrNum(r.delta[key], 3)}</td></tr>`;
    };
    return `
      <div class="section">
        <div class="section-title">Ergebnis ${abrDate(r.vorheriges_datum)} – ${abrDate(r.datum)}</div>
        <table>
          <tr><th>Zähler</th><th class="n">Vorher</th><th class="n">Neu</th><th class="n">Delta</th></tr>
          ${[...ABR_METERS, 'hausstrom_1a', 'waermepumpe'].map(meter).join('')}
        </table>
        <table>
          ${row('Verbrauch 1a (m³)', abrNum(r.wasser.verbrauch_1a_m3, 3))}
          ${row('Verbrauch 1b (m³)', abrNum(r.wasser.verbrauch_1b_m3, 3))}
          ${row('Anteil 1a am Wasserzähler', `${abrNum(r.wasser.anteil_1a * 100, 2)} % → ${abrNum(r.wasser.menge_1a_m3, 3)} m³`)}
          ${row(`Wasserverbrauch 1a (${abrNum(r.wasser.menge_1a_m3, 3)} m³ × ${abrNum(r.preise.wasser_eur_m3, 2)} €/m³)`, abrEur(r.wasser.verbrauchskosten_eur))}
          ${row(`Grundgebühr (${abrEur(r.wasser.grundgebuehr_eur)}) – Anteil 1a 50 %`, abrEur(r.wasser.grundgebuehr_anteil_eur))}
          ${row(`Gegenrechnung Schmutzwasser 1b (${abrNum(r.wasser.menge_1b_m3, 3)} m³ × ${abrNum(r.preise.schmutzwasser_eur_m3, 2)} €/m³)`, `− ${abrEur(r.wasser.schmutzwasser_gutschrift_eur)}`)}
          ${row('Wasser 1a gesamt', abrEur(r.wasser.kosten_eur), true)}
          ${row(`Hausstrom 1a (${abrNum(r.strom.hausstrom_kwh, 3)} kWh × ${abrNum(r.preise.hausstrom_eur_kwh * 100, 2)} ct)`, abrEur(r.strom.hausstrom_kosten_eur))}
          ${row(`Wärmestrom 1a (${abrNum(r.strom.waermestrom_kwh, 3)} kWh × ${abrNum(r.preise.waermestrom_eur_kwh * 100, 2)} ct)`, abrEur(r.strom.waermestrom_kosten_eur))}
          ${row('Summe 1a', abrEur(r.summe_eur), true)}
        </table>
      </div>`;
  }

  _renderList() {
    const items = this._info.abrechnungen;
    const rows = items.length ? items.map((item) => `
      <tr>
        <td><a href="${abrEscape(item.url)}" target="_blank" rel="noopener">${abrDate(item.vorheriges_datum)} – ${abrDate(item.datum)}</a></td>
        <td class="n">${abrEur(item.summe_eur)}</td>
        <td class="n small">${item.influx === 'ok' ? 'InfluxDB ✓' : 'InfluxDB –'}</td>
        <td class="n"><button class="del" data-delete="${abrEscape(item.id)}" data-datum="${abrEscape(item.datum)}"
            title="Abrechnung löschen" ${this._busy ? 'disabled' : ''}>🗑</button></td>
      </tr>`).join('') : '<tr><td colspan="4" class="hint">Noch keine Abrechnung gespeichert.</td></tr>';
    const ref = this._info.referenz;
    return `
      <div class="section">
        <div class="section-title">Abrechnungen (HTML, DIN A4)</div>
        <table>${rows}</table>
        <div class="hint" title="${abrEscape(ref.bemerkung)}">Referenzdatensatz: ${abrDate(ref.datum)} (Startwert, nicht löschbar)</div>
      </div>`;
  }

  _render() {
    const unlocked = this._unlocked();
    const message = this._message
      ? `<div class="msg ${this._message.type}">${abrEscape(this._message.text)}</div>` : '';
    const body = !unlocked ? this._renderLocked()
      : this._info ? `${this._renderForm()}${this._renderPreview()}${this._renderList()}`
        : '<div class="hint">Lade …</div>';
    const lockButton = unlocked ? '<button id="btn-lock" class="link">Sperren</button>' : '';
    this.shadowRoot.innerHTML = `
      <style>${ABR_STYLE}</style>
      <ha-card>
        <div class="head"><span>${abrEscape(this._config.title)}</span>${lockButton}</div>
        ${message}${body}
      </ha-card>`;
    this._bind();
  }

  _bind() {
    const root = this.shadowRoot;
    const pinForm = root.getElementById('pin-form');
    if (pinForm) {
      pinForm.addEventListener('submit', (event) => {
        event.preventDefault();
        const pin = root.getElementById('pin').value.trim();
        if (pin) this._unlock(pin);
      });
      const input = root.getElementById('pin');
      if (input) input.focus();
    }
    root.querySelectorAll('input[data-key]').forEach((input) => {
      input.addEventListener('input', () => { this._form[input.dataset.key] = input.value; });
    });
    root.querySelectorAll('input[data-strom]').forEach((input) => {
      input.addEventListener('input', () => { this._form.strom[input.dataset.strom] = input.value; });
    });
    const bind = (id, handler) => {
      const element = root.getElementById(id);
      if (element) element.addEventListener('click', handler);
    };
    bind('btn-preview', () => this._calculate(false));
    bind('btn-save', () => this._calculate(true));
    bind('btn-lock', () => this._lock());
    root.querySelectorAll('button[data-delete]').forEach((button) => {
      button.addEventListener('click', () => this._delete(button.dataset.delete, button.dataset.datum));
    });
  }
}

const ABR_STYLE = `
  ha-card { padding: 0 0 12px; }
  .head { display: flex; justify-content: space-between; align-items: center; padding: 16px 16px 4px;
          font-size: 1.2em; font-weight: 500; }
  .section { padding: 8px 16px; }
  .section-title { font-weight: 500; margin: 8px 0 6px; }
  .hint { color: var(--secondary-text-color); font-size: 0.85em; margin-bottom: 8px; }
  .hint.warn { color: var(--warning-color, #ff9800); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 10px; }
  label { display: flex; flex-direction: column; font-size: 0.85em; color: var(--secondary-text-color); gap: 3px; }
  input { font: inherit; padding: 8px; border-radius: 6px; color: var(--primary-text-color);
          background: var(--card-background-color); border: 1px solid var(--divider-color); }
  button { font: inherit; padding: 8px 14px; border-radius: 6px; border: 1px solid var(--divider-color);
           background: var(--secondary-background-color); color: var(--primary-text-color); cursor: pointer; }
  button.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: transparent; }
  button.link { background: none; border: none; color: var(--primary-color); font-size: 0.8em; }
  button.del { padding: 2px 8px; }
  button[disabled] { opacity: 0.5; cursor: default; }
  .buttons { display: flex; gap: 10px; margin-top: 12px; }
  .lock { padding: 24px 16px; display: flex; flex-direction: column; gap: 12px; align-items: center; }
  .lock-title { font-weight: 500; }
  #pin-form { display: flex; gap: 8px; }
  #pin { width: 8em; text-align: center; letter-spacing: 0.3em; }
  .msg { margin: 8px 16px; padding: 8px 12px; border-radius: 6px; }
  .msg.error { background: var(--error-color, #db4437); color: #fff; }
  .msg.ok { background: var(--success-color, #43a047); color: #fff; }
  table { width: 100%; border-collapse: collapse; margin-bottom: 10px; }
  th, td { padding: 4px 6px; border-bottom: 1px solid var(--divider-color); text-align: left; }
  th { font-size: 0.8em; color: var(--secondary-text-color); font-weight: 500; }
  .n { text-align: right; white-space: nowrap; }
  .small { font-size: 0.8em; color: var(--secondary-text-color); }
  tr.strong td { font-weight: 600; border-top: 2px solid var(--primary-text-color); }
  a { color: var(--primary-color); }
`;

customElements.define('abrechnung-card', AbrechnungCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: 'abrechnung-card', name: 'Abrechnung 1a', description: 'Strom- und Wasserabrechnung Buchenstraße 1a' });
