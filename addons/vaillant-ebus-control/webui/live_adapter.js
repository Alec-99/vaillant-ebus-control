/* Read-only Home Assistant Ingress adapter.
 * This file is served ONLY by the add-on, never embedded in standalone HTML.
 * Browser speaks same-origin HTTPS Ingress; MQTT credentials remain server-side.
 * All normal thermostat/curve controls remain simulated and cannot write MQTT.
 */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const GET = async (path, signal) => {
    const response = await fetch(path, { method: "GET", credentials: "same-origin",
      signal, cache: "no-store", headers: { "Accept": "application/json" } });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "API " + response.status);
    return body;
  };
  const FIELDS = [
    ["flow_actual_c", "Aanvoer"], ["return_actual_c", "Retour"],
    ["boiler_target_c", "Ketel-setpoint"], ["flame", "Brander"],
    ["pump", "Pomp"], ["boiler_state", "Toestand"],
    ["modulation_desired_pct", "Modulatievraag"],
    ["remaining_boiler_block_min", "Branderblokkering"]
  ];
  let lastId = 0;
  let stream = null;

  window.VaillantLive = {
    enabled: true,
    readCommand: async command => {
      const text = command.trim();
      const allowed = /^(help|info|state|read -c bai (FlowTemp|ReturnTemp|FlowTempDesired|Flame|WP|Statenumber|ModulationDesired|RemainingBoilerblocktime))$/;
      if (!allowed.test(text)) throw new Error("NIET UITGEVOERD: alleen read-only BAI-cacheregisters toegestaan.");
      const reply = await GET("api/v1/terminal?command=" + encodeURIComponent(text));
      return reply.output || "Geen beschikbare uitvoer.";
    }
  };

  function markConnection(label, state) {
    const element = $("live-connection");
    if (element) element.textContent = label;
    const badge = $("live-overview-status");
    if (badge) badge.textContent = label;
    if (window.VaillantMqttViewer) window.VaillantMqttViewer.setConnection(state);
  }

  const seconds = value => Number.isFinite(value) ? Math.floor(value) + " s" : "—";

  function asField(key, item) {
    const node = $("live-" + key);
    if (!node) return;
    const query = item?.read_at ? " · opgevraagd " + item.read_at : "";
    if (item?.quality !== "cache_unverified" || item.freshness_verified !== false ||
        item.observed_at !== null || !item.read_at ||
        !(Number.isFinite(item.value) || ["on", "off"].includes(item.value))) {
      node.textContent = "— · " + (item?.reason || item?.quality || "geen telemetrie") + query;
      return;
    }
    node.textContent = String(item.value) + (item.unit ? " " + item.unit : "") +
      " · cache_unverified" + query;
  }

  let expiryTimer;
  let rawAllowed = false, rawPreviewEpoch = 0, rawPreviewPending = false;
  function rawCaptureState(enabled) {
    const card = $("raw-capture-card"), button = $("raw-capture-download"), note = $("raw-capture-state");
    const preview = $("raw-decode-preview"), download = $("raw-decode-download"), result = $("raw-decode-result");
    if (!card || !button || !note || !preview || !download || !result) return;
    if (!enabled) {
      rawPreviewEpoch++;
      rawPreviewPending = false;
      result.textContent = "";
      result.hidden = true;
    }
    rawAllowed = enabled;
    card.hidden = !enabled;
    button.disabled = !enabled;
    preview.disabled = !enabled || rawPreviewPending;
    download.disabled = !enabled;
    note.textContent = "Opt-in geconfigureerd; opname en volledigheid niet bevestigd. Alleen beheerder kan downloaden.";
  }

  async function previewRawDecode() {
    if (!rawAllowed || rawPreviewPending || !window.confirm("Bekijk privé historische decode? Niet geschikt voor regeling.")) return;
    const run = ++rawPreviewEpoch, result = $("raw-decode-result");
    rawPreviewPending = true;
    $("raw-decode-preview").disabled = true;
    result.textContent = "Opname lokaal decoderen…";
    result.hidden = false;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    try {
      const body = await GET("api/v1/raw-capture/decoded-preview", controller.signal);
      if (run !== rawPreviewEpoch || !rawAllowed) return;
      if (body?.summary?.runtime_approved !== false || body.summary.physical_accuracy_verified !== false ||
          !Array.isArray(body.sample_current_file)) throw Error("Onbekend decoderresultaat");
      result.textContent = "Historische observaties uit de huidige log; geen actuele ketelwaarden.\n" +
        JSON.stringify({herkende_families: body.summary.decoded_families, aantallen: body.summary.counts,
          laatste_record_per_familie_in_huidig_bestand: body.sample_current_file.map(row => ({
            familie: row.family, lokale_ontvangsttijd: row.native_receipt_end_local_unzoned,
            velden: row.fields
          }))}, null, 2);
    } catch (_) {
      if (run === rawPreviewEpoch && rawAllowed) result.textContent = "Geen stabiele passieve decode beschikbaar of toegang geweigerd.";
    } finally {
      clearTimeout(timeout);
      if (run === rawPreviewEpoch) {
        rawPreviewPending = false;
        $("raw-decode-preview").disabled = !rawAllowed;
      }
    }
  }

  function clearStatus() {
    rawCaptureState(false);
    clearTimeout(expiryTimer);
    for (const [key] of FIELDS) asField(key, null);
    markConnection("Geen actuele verbinding met Ingress-backend", false);
    $("live-bus-state").textContent = "Adapterstatus onbekend";
    $("live-controller-state").textContent = $("live-producer").textContent = "Producent onbekend";
    $("live-inputs").textContent = "Geen actuele evaluatie beschikbaar";
    $("live-snapshot-time").textContent = "Geen actuele status beschikbaar";
  }

  function applyStatus(status, elapsed) {
    clearTimeout(expiryTimer);
    const connected = status.mqtt_connected === true;
    const enabled = status.boiler_bus_enabled === true;
    rawCaptureState(enabled && status.raw_capture_opt_in === true);
    const received = status.received_age_s;
    const produced = status.produced_age_s;
    const remaining = key => status.max_age_s - produced[key] - elapsed;
    const ready = connected && status.controller_availability === "online" &&
      status.producer_ready === true && remaining("runtime") > 0;
    markConnection(connected ? "MQTT verbonden · alleen lezen" :
      "Ingress actief · MQTT niet verbonden", connected);
    $("live-bus-state").textContent = enabled
      ? "Adapter geconfigureerd · decoderstatus onbekend" : "Adapter uitgeschakeld";
    const producer = "Producent meldt " + status.controller_availability +
      " (ontvangst " + seconds(received.availability) + " geleden) · " +
      (ready ? "recente monitorstatus" : "geen actuele monitorstatus") +
      " · runtime ontvangen / geëvalueerd " + seconds(received.runtime) + " / " +
      seconds(produced.runtime) + " geleden";
    $("live-controller-state").textContent = producer;
    $("live-producer").textContent = producer + " · " + $("live-bus-state").textContent;
    const sensors = Object.entries(status.sensor_status);
    const validFor = sensor => (Date.parse(sensor.expires_at) - Date.parse(status.status_at)) / 1000 - elapsed;
    const inputTtl = Math.min(...sensors.filter(([, sensor]) => sensor.reason === "ok")
      .map(([, sensor]) => validFor(sensor)));
    function showInputs(current) {
      const inputs = sensors.map(([role, sensor]) =>
        role + " · " + (current ? sensor.reason : "historiek") + " · leeftijd bij status " +
        seconds(sensor.age_s) + " · vervalt " + (sensor.expires_at || "—"));
      $("live-inputs").textContent = [
        current ? "Evaluatie " + status.runtime.timestamp + " · " + status.runtime.reason :
          "Geen actuele evaluatie · laatst geëvalueerd " + (status.last_evaluated_at || "—"), ...inputs
      ].join(" | ");
    }
    showInputs(ready && status.runtime && inputTtl > 0);
    const batch = ready && enabled && remaining("telemetry") > 0 &&
      status.telemetry_v2?.schema_version === 2 && status.telemetry_v2.bus_enabled === true && status.telemetry_v2.data_freshness_verified === false
      ? status.telemetry_v2 : null;
    for (const [key] of FIELDS) asField(key, batch?.measurements?.[key]);
    const ages = " · telemetrie ontvangen / gestart " + seconds(received.telemetry) +
      " / " + seconds(produced.telemetry) + " geleden";
    $("live-snapshot-time").textContent = !enabled ? "Adapter uitgeschakeld · geen cachelezing" :
      !batch ? "Geen actuele cachebatch" + ages :
      "Cachebatch " + status.cache_value_count + "/" + FIELDS.length + " · " + batch.sampled_at + " – " +
      batch.completed_at + ages + " · fysieke meettijd onbekend";
    // Expiring one input or batch need not imply loss of MQTT or the producer.
    const ttl = Math.min(ready ? remaining("runtime") : Infinity,
      batch ? remaining("telemetry") : Infinity, ready && inputTtl > 0 ? inputTtl : Infinity);
    if (elapsed + ttl < 10) {
      const started = Date.now();
      expiryTimer = setTimeout(() => {
        const age = elapsed + Math.max(ttl, (Date.now() - started) / 1000);
        if (age >= 10) clearStatus();
        else applyStatus(status, age + 0.001);
      }, ttl * 1000);
    } else {
      expiryTimer = setTimeout(clearStatus, (10 - elapsed) * 1000);
    }
  }

  function showEvents(data) {
    const target = $("live-events");
    if (!target) return;
    target.textContent = "";
    const items = Array.isArray(data.events) ? data.events.slice(-20).reverse() : [];
    if (!items.length) {
      target.textContent = "Nog geen backend-gebeurtenissen ontvangen.";
      return;
    }
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "event";
      const date = document.createElement("span");
      date.className = "time";
      date.textContent = new Date(item.timestamp).toLocaleTimeString("nl-BE", {hour12:false});
      const topic = document.createElement("span");
      topic.className = "description";
      topic.textContent = item.topic;
      row.append(date, topic);
      target.appendChild(row);
    }
  }

  function addMessage(item) {
    if (!item || !Number.isInteger(item.id) || item.id <= lastId) return;
    lastId = item.id;
    if (window.VaillantMqttViewer) window.VaillantMqttViewer.appendLive(item);
  }

  async function loadInitial() {
    try {
      const data = await GET("api/v1/mqtt");
      for (const msg of data.messages || []) addMessage(msg);
    } catch (error) {
      $("live-stream-status").textContent = "Berichtgeschiedenis niet bereikbaar";
    }
  }

  function openStream() {
    if (!window.EventSource) {
      $("live-stream-status").textContent = "Geen EventSource-ondersteuning in browser";
      return;
    }
    stream = new EventSource("api/v1/mqtt/stream?after=" + lastId);
    stream.onopen = () => { $("live-stream-status").textContent = "Read-only MQTT-stream actief"; };
    stream.onmessage = event => {
      try { addMessage(JSON.parse(event.data)); }
      catch (_) { $("live-stream-status").textContent = "Ongeldig bericht ontvangen"; }
    };
    stream.onerror = () => {
      $("live-stream-status").textContent = "Stream herverbindt automatisch";
    };
  }

  async function refreshStatus() {
    const controller = new AbortController();
    const started = Date.now();
    const timeout = setTimeout(() => controller.abort(), 4000);
    try {
      const status = await GET("api/v1/status", controller.signal);
      const elapsed = (Date.now() - started) / 1000;
      if (elapsed < 0 || elapsed > 4) clearStatus();
      else applyStatus(status, elapsed);
    } catch (_) {
      clearStatus();
    } finally {
      clearTimeout(timeout);
      window.setTimeout(refreshStatus, 5000);
    }
  }

  async function refreshEvents() {
    try { showEvents(await GET("api/v1/events")); }
    catch (_) { $("live-events").textContent = "Backend-gebeurtenissen niet beschikbaar"; }
  }

  async function init() {
    if (window.VaillantMqttViewer) window.VaillantMqttViewer.setLive();
    $("live-mode-label").textContent = "HA Ingress · read-only backend";
    $("terminal-live-caption").textContent = "Ingress · read-only ebusd-cacheterminal";
    $("live-footer").textContent = "HA Ingress · read-only backend · geen ketelsturing";
    if (window.VaillantTerminalRefresh) window.VaillantTerminalRefresh();
    $("live-stream-status").textContent = "MQTT-stream verbinden…";
    const rawButton = $("raw-capture-download");
    if (rawButton) rawButton.addEventListener("click", () => {
      if (!rawButton.disabled && window.confirm("Download privé eBUS-bytegegevens? Bewaar ze lokaal en deel ze niet publiek.")) {
        window.location.assign("api/v1/raw-capture/download");
      }
    });
    const decodePreview = $("raw-decode-preview"), decodeDownload = $("raw-decode-download");
    if (decodePreview) decodePreview.addEventListener("click", previewRawDecode);
    if (decodeDownload) decodeDownload.addEventListener("click", () => {
      if (!decodeDownload.disabled && window.confirm("Download privé gedecodeerde eBUS-observaties? Bewaar lokaal en deel niet publiek.")) {
        window.location.assign("api/v1/raw-capture/decoded");
      }
    });
    refreshStatus();
    refreshEvents();
    await loadInitial();
    openStream();
    window.setInterval(refreshEvents, 10000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
