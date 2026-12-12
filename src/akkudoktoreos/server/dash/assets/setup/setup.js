import { structuredEditor } from "./structured.js";
import { entitySearch, selectedEntity } from "./entities.js";

const byId = (id) => document.getElementById(id);
const coordinateKeys = ["general.latitude", "general.longitude"];
const deviceMappingKey = "adapter.homeassistant.device_measurement_entity_ids";
const measurementLabels = new Map([
  ["soc", "deviceReadingSoc"], ["temperature", "deviceReadingTemperature"],
  ["energy", "deviceReadingEnergy"], ["energy_wh", "deviceReadingEnergy"],
  ["positive_integer_wh", "deviceReadingEnergy"], ["power", "deviceReadingPower"],
  ["positive_power", "deviceReadingPower"], ["counter", "deviceReadingCounter"],
  ["epoch", "deviceReadingTimestamp"]
]);
const assignableMeasurementKinds = new Set(["soc", "temperature", "power", "counter", "epoch"]);
const drafts = new Map();
const catalogs = new Map();
let languages;
let language;
let catalog;
let state;
let busy = false;
let pendingHistoryStep = null;
let deviceDiscovery;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, handler, className) {
  const node = el("button", label, className);
  node.type = "button";
  node.addEventListener("click", handler);
  return node;
}

function preference(name, value) {
  try {
    const key = "eos.guidedSetup." + name;
    if (value !== undefined) localStorage.setItem(key, value);
    return localStorage.getItem(key);
  } catch {
    return null; // Navigation also works when the browser blocks storage.
  }
}

function ui(key) { return catalog.ui[key]; }
function stepTitle(id) { return catalog.steps[id].title; }
function fieldLabel(key) { return catalog.fields[key] || key; }
function optionLabel(value) { return catalog.options?.[value] || value; }
function option(value, label) { return new Option(label, value); }

async function json(url, body) {
  const options = { cache: "no-store" };
  if (body) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  const result = await response.json().catch(error => {
    if (response.ok) throw error;
    return null;
  });
  if (result?.error) throw new Error(result.error);
  if (!response.ok) throw new Error("Request failed: " + response.status);
  return result;
}

function loadLocale(name) {
  return json(new URL("./locale/" + encodeURIComponent(name) + ".json", import.meta.url));
}

function notice(message = "", retry, failed = false) {
  const box = byId("notice");
  box.classList.toggle("error", failed);
  box.replaceChildren(message);
  if (retry) box.append(button(catalog ? ui("retry") : "Retry / Erneut versuchen", retry));
}

function progressNotice(message) {
  const spinner = el("span", undefined, "setup-spinner");
  spinner.setAttribute("aria-hidden", "true");
  notice(message);
  byId("notice").prepend(spinner);
}

function lock(value) {
  busy = value;
  for (const id of ["navigation", "step", "actions", "language"]) byId(id).inert = value;
  byId("step").setAttribute("aria-busy", String(value));
  if (!value && pendingHistoryStep !== null) {
    const target = pendingHistoryStep;
    pendingHistoryStep = null;
    queueMicrotask(() => navigate(target, false));
  }
}

async function changeLanguage(code) {
  if (!catalogs.has(code)) catalogs.set(code, await loadLocale(code));
  language = code;
  catalog = catalogs.get(code);
  document.documentElement.lang = code;
  document.title = "EOS · " + ui("title");
  byId("app-title").textContent = ui("title");
  byId("language-label").textContent = ui("language");
  byId("dashboard").textContent = ui("dashboard");
  byId("skip").textContent = ui("skipToContent");
  byId("language").value = code;
}

function writeStepURL(id, push) {
  const url = new URL(location.href);
  url.hash = id;
  if (location.hash === url.hash) return;
  if (push) history.pushState(null, "", url);
  else history.replaceState(null, "", url);
}

async function navigate(id, push = true, focus = true) {
  if (busy) return;
  if (!Object.hasOwn(catalog.steps, id)) id = "start";
  lock(true);
  if (push) writeStepURL(id, true);
  notice(ui("loading"));
  try {
    state = await json("./state?step=" + encodeURIComponent(id));
    if (pendingHistoryStep === null) writeStepURL(state.step, false);
    preference("step", state.step);
    render();
    if (focus) byId("content").focus();
  } catch {
    if (state && pendingHistoryStep === null) writeStepURL(state.step, false);
    notice(ui("loadError"), () => navigate(id), true);
  } finally {
    lock(false);
  }
}

function stepLink(id, label) {
  const link = el("a", label);
  link.href = "#" + id;
  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(id);
  });
  return link;
}

function navigation() {
  const nav = byId("navigation");
  nav.hidden = false;
  nav.setAttribute("aria-label", ui("navigation"));
  const desktop = el("div", undefined, "rail-desktop");
  const list = el("ol");
  const select = el("select");
  select.id = "step-jump";
  for (const [index, item] of state.steps.entries()) {
    const link = stepLink(item.id);
    const number = el("span", String(index + 1), "number");
    number.setAttribute("aria-hidden", "true");
    link.append(number, stepTitle(item.id));
    if (item.id === state.step) link.setAttribute("aria-current", "step");
    const li = el("li");
    li.append(link);
    list.append(li);
    select.add(option(item.id, (index + 1) + ". " + stepTitle(item.id)));
  }
  desktop.append(el("h2", ui("navigation")), list);
  const mobile = el("div", undefined, "rail-mobile");
  const label = el("label", ui("navigation"));
  label.htmlFor = select.id;
  select.value = state.step;
  select.onchange = () => navigate(select.value);
  mobile.append(label, select);
  nav.replaceChildren(desktop, mobile);
}

function displayValue(field) {
  if (field.secret) return "";
  if (field.value === null || field.value === undefined) return "";
  if (field.kind === "multiselect" || field.key === "measurement.load_emr_keys") return field.value;
  if (field.kind === "json") return JSON.stringify(field.value, null, 2);
  return String(field.value);
}

function fieldForm(field) {
  const form = el("form", undefined, "field");
  const label = el("label", fieldLabel(field.key));
  const inputId = "field-" + field.key;
  const freeList = field.key === "measurement.load_emr_keys";
  const entityList = field.kind === "multiselect" && field.key.startsWith("adapter.homeassistant.");
  const draft = drafts.get(field.key);
  const {source, ...draftDetails} = draft || {};
  const suggestionHint = source ? el("p", ui(source), "hint") : null;
  let current = draft ? draft.value : displayValue(field);
  const tools = el("div", undefined, "field-tools");
  const feedback = el("p", undefined, "field-feedback");
  feedback.setAttribute("role", "status");
  const dirty = el("small", ui("unapplied"));
  const apply = el("button", ui("apply"), "primary");
  apply.type = "submit";
  const discard = button(ui("discard"), () => {
    drafts.delete(field.key);
    render();
    document.getElementById(inputId)?.focus();
  });
  tools.append(apply, discard, dirty);
  tools.hidden = !draft;
  function edit(value) {
    current = value;
    drafts.set(field.key, { ...draftDetails, step: state.step, value });
    suggestionHint?.remove();
    tools.hidden = false;
    feedback.textContent = "";
    refreshSaveButton();
    notice();
  }
  let control;
  let structured;
  if (!field.readonly && field.kind === "json" && !freeList) {
    structured = structuredEditor(field, draft?.value, catalog, edit, state.entities || [],
      ui(draft?.mappingSource || "suggestedDeviceSource"));
    control = structured?.control;
  }
  if (entityList) {
    const entities = field.key.endsWith("_emr_entity_ids") ? state.entities || [] :
      (field.options || []).map(id => ({id, name: id}));
    const entries = el("div", undefined, "selected-entities");
    control = el("div");
    control.append(entries);
    const values = () => Array.isArray(current) ? current : [];
    const picker = field.readonly ? null : entitySearch(entities, catalog.ui, id => {
      edit([...values(), id]);
      drawEntities();
    }, values);
    function drawEntities() {
      entries.replaceChildren(...values().map((id, index) => selectedEntity(id, entities, catalog.ui,
        picker && (() => {
          edit(values().filter((_, position) => position !== index));
          drawEntities();
          picker.open = false;
          const buttons = entries.querySelectorAll("button");
          (buttons[index] || buttons[index - 1] || picker.querySelector("summary")).focus();
        })
      )));
    }
    if (picker) control.append(picker);
    drawEntities();
  }
  if (structured || entityList) {
    const heading = el("div", label.textContent, "field-title");
    heading.id = inputId + "-label";
    control.setAttribute("role", "group");
    control.setAttribute("aria-labelledby", heading.id);
    form.append(heading);
  } else {
    label.htmlFor = inputId;
    form.append(label);
  }

  if (!control && field.kind === "multiselect" && !freeList && !field.readonly) {
    control = el("div", undefined, "choice-list");
    control.setAttribute("role", "group");
    control.setAttribute("aria-label", fieldLabel(field.key));
    const values = Array.isArray(current) ? current : [];
    for (const name of new Set([...(field.options || []), ...values])) {
      const row = el("label");
      const checkbox = el("input");
      checkbox.type = "checkbox";
      checkbox.value = name;
      checkbox.checked = values.includes(name);
      checkbox.onchange = () => edit(Array.from(control.querySelectorAll(":checked"), (box) => box.value));
      row.append(checkbox, optionLabel(name));
      control.append(row);
    }
    if (control.childElementCount) {
      label.htmlFor = inputId + "-first";
      control.firstElementChild.firstElementChild.id = label.htmlFor;
    }
    if (control.childElementCount > 10) {
      const filter = el("input");
      filter.type = "search";
      filter.placeholder = ui("searchOptions");
      filter.setAttribute("aria-label", ui("searchOptions"));
      filter.oninput = () => {
        const query = filter.value.toLocaleLowerCase().trim();
        for (const row of control.children) row.hidden = !row.textContent.toLocaleLowerCase().includes(query);
      };
      form.append(filter);
      control.classList.add("filter-choices");
    }
  }
  if (!control && (field.kind === "boolean" || field.kind === "select")) {
    control = el("select");
    if (field.nullable || current === "") control.add(option("", ui("emptyOption")));
    if (field.kind === "boolean") {
      control.add(option("true", ui("yes")));
      control.add(option("false", ui("no")));
    } else {
      const options = new Set(field.options || []);
      if (current) options.add(current);
      for (const name of options) control.add(option(name, optionLabel(name)));
    }
  }
  if (!control && (field.kind === "json" || field.kind === "multiselect")) {
    control = el("textarea");
    control.rows = !freeList && field.kind === "json" ? 5 : 3;
    control.spellcheck = false;
  }
  if (!control) {
    control = el("input");
    control.type = field.secret ? "password" : field.kind === "number" ? "number" : "text";
    if (field.kind === "number") control.step = "any";
    if (field.secret) {
      control.autocomplete = "new-password";
      if (field.configured) control.placeholder = ui("secretPlaceholder");
    }
  }
  control.id = inputId;
  if (control.matches("input,textarea,select")) {
    control.disabled = Boolean(field.readonly);
    control.value = Array.isArray(current) ? current.join("\n") : current;
    control.oninput = () => {
      control.setCustomValidity("");
      edit(control.value);
    };
  }
  form.append(control);
  if (suggestionHint) form.append(suggestionHint);
  if (control.tagName === "TEXTAREA") {
    form.append(el("p", ui(!freeList && field.kind === "json" ? "jsonHint" : "listHint"), "hint"));
  }
  if (!field.readonly) {
    feedback.id = "feedback-" + field.key;
    form.append(tools, feedback);
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    if (busy || !drafts.has(field.key) || !form.reportValidity()) return;
    let value = structured ? structured.value() : current;
    if (!structured) {
      if (value === "" && field.nullable) value = null;
      else if (freeList) value = current.split("\n").map((line) => line.trim()).filter(Boolean);
      else if (field.kind === "json") {
        try { value = JSON.parse(current); }
        catch {
          control.setCustomValidity(ui("invalidJson"));
          control.reportValidity();
          return;
        }
      } else if (field.kind === "number") {
        if (value === "" || !Number.isFinite(Number(value))) {
          control.setCustomValidity(ui("updateError"));
          control.reportValidity();
          return;
        }
        value = Number(value);
      } else if (field.kind === "boolean") value = value === "true";
      else if (field.kind === "multiselect" && !Array.isArray(value)) {
        value = current.split("\n").map((line) => line.trim()).filter(Boolean);
      }
    }
    const body = { action: "update", step: state.step, key: field.key, value };
    const changes = drafts.get(field.key);
    if (Object.hasOwn(changes, "expectedValue")) body.expectedValue = changes.expectedValue;
    submit(body);
  };
  return form;
}

async function submit(body) {
  if (busy) return;
  lock(true);
  notice(ui("loading"));
  const importing = body.action === "import_home_location";
  try {
    state = await json("./action", body);
    if (body.key) drafts.delete(body.key);
    if (importing) {
      for (const key of coordinateKeys) drafts.delete(key);
    }
    render();
    const feedback = document.getElementById("feedback-" + body.key);
    if (body.key && feedback) feedback.textContent = ui("applied");
    else notice(ui(importing ? "locationImported" : body.action === "save" ? "saved" : "applied"));
  } catch (error) {
    const feedback = document.getElementById("feedback-" + body.key);
    if (body.key && feedback) {
      notice();
      feedback.classList.add("error");
      feedback.textContent = ui(error?.message === "suggestion_conflict" ? "suggestionConflict" : "updateError");
    } else notice(ui(importing ? "locationError" : body.action === "save" ? "saveError" : "updateError"), null, true);
  } finally {
    lock(false);
  }
}

function stageSuggestions(suggestions) {
  const hasCoordinateDraft = coordinateKeys.some(key => drafts.has(key));
  for (const {key, step, value, expectedValue} of suggestions) {
    if (drafts.has(key) || (hasCoordinateDraft && coordinateKeys.includes(key))) continue;
    let fieldValue, source;
    if (typeof value === "number") {
      fieldValue = String(value);
      source = "suggestedLocationSource";
    } else if (Array.isArray(value)) {
      fieldValue = value;
      source = "suggestedEnergySource";
    } else {
      fieldValue = Object.entries(value).map(([key, data]) => ({
        key, data, suggested: !Object.hasOwn(expectedValue ?? {}, key)
      }));
    }
    const draft = {step, value: fieldValue, suggested: true, source};
    if (expectedValue !== undefined) draft.expectedValue = expectedValue;
    drafts.set(key, draft);
  }
}

async function loadSuggestions() {
  if (busy) return;
  lock(true);
  progressNotice(ui("lookingForSuggestions"));
  try {
    const result = await json("./suggestions");
    if (!result.available) throw new Error("Setup suggestions unavailable");
    stageSuggestions(result.suggestions);
    render();
    if (!byId("suggestion-review-title")) notice(ui("noSetupSuggestions"));
  } catch {
    notice(ui("setupSuggestionsUnavailable"), null, true);
  } finally {
    lock(false);
    (byId("suggestion-review-title") || byId("automatic-preselection"))?.focus();
  }
}

async function findDevices(search) {
  if (busy) return;
  lock(true);
  progressNotice(ui("deviceDiscoveryInProgress"));
  try {
    const result = await json("./devices", search);
    if (search?.host && deviceDiscovery) {
      const devices = new Map(deviceDiscovery.devices.map(device => [device.id, device]));
      for (const device of result.devices) devices.set(device.id, device);
      deviceDiscovery = {...result, devices: [...devices.values()]};
    } else {
      deviceDiscovery = result;
    }
    state.measurementTargets = result.measurementTargets;
    render();
    if (!result.devices.length && search?.host) notice(ui("deviceDiscoveryNoHostMatch"));
    else if (!result.devices.length) notice(ui("deviceDiscoveryEmpty"));
    else notice(ui("deviceDiscoveryComplete").replace("{count}", result.devices.length));
  } catch (error) {
    notice(ui(error?.message === "invalid_host" ? "deviceDiscoveryInvalidIp" : "deviceDiscoveryError"), null, true);
  } finally {
    lock(false);
    byId("device-discovery-heading")?.focus();
  }
}

async function assignSensor(deviceId, entityId, target) {
  if (busy || drafts.has(deviceMappingKey)) return;
  lock(true);
  progressNotice(ui("deviceDiscoveryAssigning"));
  try {
    const result = await json("./action", {
      action: "assign_sensor", step: "devices", deviceId, entityId,
      targetId: target.deviceId, measurementKey: target.key
    });
    if (!result.available) throw new Error("Sensor assignment unavailable");
    stageSuggestions(result.suggestions);
    const draft = drafts.get(deviceMappingKey);
    if (draft) draft.mappingSource = "deviceDiscoveryAssignedSource";
    render();
    notice(ui(draft ? "deviceDiscoveryDraftReady" : "deviceDiscoveryAssignmentUnavailable"));
  } catch (error) {
    const message = error?.message === "sensor_assignment_unavailable"
      ? "deviceDiscoveryAssignmentUnavailable" : "deviceDiscoveryAssignmentError";
    notice(ui(message), null, true);
  } finally {
    lock(false);
    byId("device-discovery-heading")?.focus();
  }
}

function renderSensorAssignment(deviceId, entityId, entityName, targets) {
  const controls = el("div", undefined, "device-discovery-controls");
  const select = el("select");
  select.setAttribute("aria-label", ui("deviceDiscoveryMeasurementTarget").replace("{sensor}", () => entityName));
  select.append(option("", ui("deviceDiscoveryChooseMeasurement")), ...targets.map(({deviceId, key}, index) =>
    option(String(index), `${deviceId} · ${key}`)));
  const assign = button(ui("deviceDiscoveryAssign"), () => {
    const target = targets[select.selectedIndex - 1];
    if (target) assignSensor(deviceId, entityId, target);
  });
  assign.disabled = true;
  select.onchange = () => { assign.disabled = select.selectedIndex < 1; };
  controls.append(select, assign);
  return controls;
}

function renderDiscoveredEntities(device, targets, hasMappingDraft) {
  const details = el("details");
  const entities = el("ul", undefined, "device-discovery-entities");
  const canAssign = device.source === "homeassistant" && !hasMappingDraft;
  let hasMatchingTarget = false;
  for (const {name, id, kind} of device.entities) {
    const label = ui(measurementLabels.get(kind) || "deviceReadingOther");
    const entityName = name === id ? id : `${name} (${id})`;
    const entity = el("li");
    entity.append(el("span", `${entityName} · ${label}`));
    const targetKind = kind === "positive_power" ? "power" : kind;
    if (canAssign && id.startsWith("sensor.") && assignableMeasurementKinds.has(targetKind)) {
      const matches = targets.filter(target => target.kind === targetKind);
      if (matches.length) {
        hasMatchingTarget = true;
        entity.append(renderSensorAssignment(device.id, id, entityName, matches));
      }
    }
    entities.append(entity);
  }
  details.append(el("summary", ui("deviceDiscoveryEntities")), entities);
  if (canAssign && !hasMatchingTarget) details.append(el("p", ui("deviceDiscoveryNoMeasurementTargets"), "hint"));
  return details;
}

function renderDeviceDiscovery(screen) {
  const section = el("section", undefined, "device-discovery");
  const heading = el("h2", ui("deviceDiscovery"));
  heading.id = "device-discovery-heading";
  heading.tabIndex = -1;
  section.setAttribute("aria-labelledby", heading.id);
  const search = el("div", undefined, "device-discovery-controls");
  search.append(
    button(ui("deviceDiscoverySearchHome"), () => findDevices()),
    button(ui("deviceDiscoverySearchNetwork"), () => findDevices({include_network: true}))
  );
  const manual = el("form", undefined, "device-discovery-controls");
  const label = el("label", ui("deviceDiscoveryIp"));
  label.htmlFor = "device-discovery-ip";
  const input = el("input");
  input.id = label.htmlFor;
  input.required = true;
  input.spellcheck = false;
  input.autocomplete = "off";
  const check = el("button", ui("deviceDiscoveryCheckIp"));
  check.type = "submit";
  manual.append(label, input, check);
  manual.addEventListener("submit", event => {
    event.preventDefault();
    const host = input.value.trim();
    if (host) findDevices({host});
    else notice(ui("deviceDiscoveryInvalidIp"), null, true);
  });
  section.append(heading, search, manual);
  screen.append(section);
  if (!deviceDiscovery?.devices.length) return;

  const {devices} = deviceDiscovery;
  const {measurementTargets = []} = state;
  const hasMappingDraft = drafts.has(deviceMappingKey);
  if (hasMappingDraft) {
    const pending = el("p", ui("deviceDiscoveryPendingDraft") + " ", "hint");
    pending.append(stepLink("homeassistant", ui("deviceDiscoveryReviewMapping")));
    section.append(pending);
  }
  const results = el("ul", undefined, "device-discovery-results");
  for (const device of devices) {
    const item = el("li");
    const title = el("h3", device.name);
    const source = ui(device.source === "homeassistant" ? "deviceDiscoveryHomeAssistant" : "deviceDiscoveryNetwork");
    const identity = [...new Set([device.manufacturer, device.model, device.host, source]
      .filter(value => value && value !== device.name))];
    item.append(title, el("p", identity.join(" · "), "hint"));
    if (device.profiles.length) {
      const names = device.profiles.map(profile => profile.name).join(", ");
      item.append(el("p", ui("deviceDiscoveryProfiles").replace("{profiles}", names)));
    }
    if (device.entities.length) {
      item.append(renderDiscoveredEntities(device, measurementTargets, hasMappingDraft));
    } else {
      item.append(el("p", ui(device.source === "network" ? "deviceDiscoveryIdentityOnly" : "deviceDiscoveryNoReadings"), "hint"));
    }
    results.append(item);
  }
  section.append(results);
}

function renderStart(screen) {
  const automatic = button(ui("automaticPreselection"), loadSuggestions);
  automatic.id = "automatic-preselection";
  screen.append(automatic);
  if (state.steps.some(step => step.id === "devices")) {
    const discovery = el("p");
    discovery.append(stepLink("devices", ui("deviceDiscovery")));
    screen.append(discovery);
  }

  const steps = new Set([...drafts.values()].filter(draft => draft.suggested).map(draft => draft.step));
  if (!steps.size) return;
  const review = el("section", undefined, "suggestion-review");
  const heading = el("h2", ui("reviewSuggestions"));
  heading.id = "suggestion-review-title";
  heading.tabIndex = -1;
  review.setAttribute("aria-labelledby", heading.id);
  const links = el("ul");
  for (const {id} of state.steps) {
    if (!steps.has(id)) continue;
    const item = el("li");
    item.append(stepLink(id, stepTitle(id)));
    links.append(item);
  }
  review.append(heading, el("p", ui("reviewSuggestionsHint")), links);
  screen.append(review);
}

function review() {
  const section = el("section");
  section.append(el("h2", ui("review")));
  const list = el("ul", undefined, "review-list");
  for (const item of state.steps.filter(({ id }) => id !== "start" && id !== "finish")) {
    const li = el("li");
    const link = stepLink(item.id);
    link.className = "review-link";
    link.append(el("strong", stepTitle(item.id)), el("span", ui(item.pending ? "pending" : "ready"), "flag" + (item.pending ? " pending" : "")));
    li.append(link);
    const values = el("dl", undefined, "review-values");
    for (const entry of state.summary?.[item.id] || []) {
      let shown;
      if ("count" in entry) {
        shown = ui("entryCount").replace("{count}", entry.count);
      } else if (Array.isArray(entry.value)) {
        shown = entry.value.map(optionLabel).join(", ");
      } else if (typeof entry.value === "number") {
        shown = new Intl.NumberFormat(language, {maximumFractionDigits: 8}).format(entry.value);
      } else if (typeof entry.value === "boolean") {
        shown = ui(entry.value ? "yes" : "no");
      } else {
        shown = optionLabel(entry.value);
      }
      values.append(el("dt", fieldLabel(entry.key)), el("dd", shown || ui("emptyOption")));
    }
    if (values.childElementCount) li.append(values);
    if (item.pending && catalog.steps[item.id].hint) li.append(el("p", catalog.steps[item.id].hint, "hint"));
    list.append(li);
  }
  section.append(list);
  if (drafts.size) {
    section.append(el("h2", ui("pendingDrafts")));
    const pending = el("ul", undefined, "draft-list");
    for (const [key, draft] of drafts) {
      const li = el("li");
      li.append(stepLink(draft.step, fieldLabel(key)), button(ui("discard"), () => {
        drafts.delete(key);
        render();
      }));
      pending.append(li);
    }
    section.append(pending);
  }
  return section;
}

function refreshSaveButton() {
  const save = byId("save-configuration");
  if (save) save.disabled = drafts.size > 0;
}

function resetDrafts() {
  if (busy || (drafts.size && !window.confirm(ui("confirmResetDrafts")))) return;
  drafts.clear();
  render();
  if (state.step === "start") byId("content").focus();
  else navigate("start");
}

function render() {
  navigation();
  const index = state.steps.findIndex((item) => item.id === state.step);
  const step = catalog.steps[state.step];
  byId("step-count").textContent = ui("stepCount").replace("{current}", index + 1).replace("{total}", state.steps.length);
  const progress = byId("progress");
  progress.hidden = false;
  progress.max = state.steps.length;
  progress.value = index + 1;
  progress.setAttribute("aria-label", ui("progress"));
  const screen = byId("step");
  screen.replaceChildren(el("h1", step.title), el("p", step.description, "description"));
  if (state.step === "start") renderStart(screen);
  if (state.step === "devices") renderDeviceDiscovery(screen);
  if (state.step === "location" && state.canImportHomeLocation) {
    screen.append(button(ui("importLocation"), () => {
      const hasDraft = coordinateKeys.some(key => drafts.has(key));
      if (!hasDraft || window.confirm(ui("replaceCoordinateDrafts"))) {
        submit({action: "import_home_location", step: "location"});
      }
    }));
  }
  if (state.steps[index].pending && step.hint) screen.append(el("p", step.hint, "hint"));
  for (const field of state.fields) screen.append(fieldForm(field));
  if (state.step === "finish") screen.append(review());
  const actions = byId("actions");
  actions.replaceChildren();
  if (index > 0) actions.append(button(ui("back"), () => navigate(state.steps[index - 1].id)));
  if (state.step !== "start" || drafts.size) actions.append(button(ui("resetDrafts"), resetDrafts));
  if (index < state.steps.length - 1) {
    actions.append(button(ui(index === 0 ? "begin" : "next"), () => navigate(state.steps[index + 1].id), "primary"));
  } else {
    const save = button(ui("saveFile"), () => {
      if (!drafts.size) submit({ action: "save", step: "finish" });
    }, "primary");
    save.id = "save-configuration";
    actions.append(save);
    refreshSaveButton();
  }
  notice();
}

async function start() {
  try {
    languages = await loadLocale("languages");
    const codes = Object.keys(languages);
    const requested = [preference("language"), ...(navigator.languages || [navigator.language]), "en"];
    const code = requested.map((tag) => tag?.toLowerCase().split("-")[0]).find((tag) => codes.includes(tag)) || codes[0];
    const select = byId("language");
    select.replaceChildren(...codes.map((key) => option(key, languages[key])));
    await changeLanguage(code);
    select.hidden = false;
    await navigate(location.hash.slice(1) || preference("step") || "start", false, false);
  } catch {
    notice("Setup could not be loaded. Einrichtung konnte nicht geladen werden.", start, true);
  }
}

byId("language").addEventListener("change", async (event) => {
  if (busy) return;
  lock(true);
  try {
    await changeLanguage(event.target.value);
    preference("language", language);
    if (state) render();
  } catch {
    byId("language").value = language;
    notice(ui("loadError"), null, true);
  } finally {
    lock(false);
  }
});
byId("skip").onclick = (event) => { event.preventDefault(); byId("content").focus(); };
window.addEventListener("popstate", () => {
  if (busy) pendingHistoryStep = location.hash.slice(1) || "start";
  else if (catalog) navigate(location.hash.slice(1) || "start", false);
});
window.addEventListener("beforeunload", (event) => {
  if (drafts.size) {
    event.preventDefault();
    event.returnValue = "";
  }
});
start();
