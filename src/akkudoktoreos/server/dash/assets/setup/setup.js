import { structuredEditor } from "./structured.js";
import { entitySearch, selectedEntity, suggestValues } from "./entities.js";
import { el, button, option } from "./elements.js";
import { deviceResults, newDeviceRow, mergeMappings } from "./devices.js";

const byId = (id) => document.getElementById(id);
const coordinateKeys = ["general.latitude", "general.longitude"];
const deviceMappingKey = "adapter.homeassistant.device_measurement_entity_ids";
const editors = new Map();
const drafts = new Map();
const catalogs = new Map();
let languages;
let language;
let catalog;
let state;
let busy = false;
let pendingHistoryStep = null;
let checkedSuggestions = false;
let automaticSearch = null;
const discovery = {devices: null, filter: "", selectedId: null, networkOpen: false, showSensors: false};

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
  if (!value && automaticSearch?.results) showAutomaticSuggestions();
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
    discovery.showSensors = false;
    render();
    if (focus) {
      byId("content").focus({preventScroll: true});
      window.scrollTo(0, 0);
    }
    if (state.step === "start" && state.homeAssistantAvailable && !checkedSuggestions) {
      checkedSuggestions = true;
      queueMicrotask(() => loadSuggestions(true));
    }
    if (state.step === "devices" && state.homeAssistantAvailable && !discovery.devices) {
      queueMicrotask(() => findDevices(undefined, true));
    }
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
    if (hasDraft(item.id)) {
      link.append(el("small", ui("draft"), "draft-badge"));
    }
    if (item.id === state.step) link.setAttribute("aria-current", "step");
    const li = el("li");
    li.append(link);
    list.append(li);
    const suffix = hasDraft(item.id) ? " · " + ui("draft") : "";
    select.add(option(item.id, (index + 1) + ". " + stepTitle(item.id) + suffix));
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

function hasDraft(step) {
  return [...drafts.values()].some(draft => draft.step === step);
}

function deviceIds(group) {
  return state.fields.filter(field => !group || field.key === group).flatMap(field =>
    drafts.get(field.key)?.value.map(row => row.key) ?? Object.keys(field.value ?? {}));
}

function displayValue(field) {
  if (field.secret) return "";
  if (field.kind === "multiselect") return field.value ?? [];
  if (field.value === null || field.value === undefined) return "";
  if (field.kind === "json") return JSON.stringify(field.value, null, 2);
  return String(field.value);
}

function fieldForm(field) {
  const form = el("form", undefined, "field");
  const label = el("label", fieldLabel(field.key));
  const inputId = "field-" + field.key;
  const freeList = field.key === "measurement.load_emr_keys";
  const entityList = freeList || (field.kind === "multiselect" && field.key.startsWith("adapter.homeassistant."));
  const draft = drafts.get(field.key);
  const {source, ...draftDetails} = draft || {};
  const suggestionHint = source ? el("p", ui(source), "hint") : null;
  let current = draft ? draft.value : displayValue(field);
  const tools = el("div", undefined, "field-tools");
  const feedback = el("p", undefined, "field-feedback");
  feedback.setAttribute("role", "status");
  const dirty = el("small", ui("unapplied"), "sr-only");
  const apply = el("button", ui("apply"), "primary");
  apply.type = "submit";
  const discard = button(ui("discard"), () => {
    drafts.delete(field.key);
    render();
    document.getElementById(inputId)?.focus();
  });
  discard.className = "text-action";
  tools.append(apply, discard, dirty);
  tools.hidden = !draft;
  function edit(value) {
    automaticSearch?.edited.add(field.key);
    current = value;
    const changes = {...draftDetails, step: state.step, value};
    delete changes.suggested;
    if ((field.key === deviceMappingKey || coordinateKeys.includes(field.key)) &&
        !Object.hasOwn(changes, "expectedValue")) {
      changes.expectedValue = field.value;
    }
    const previous = drafts.has(field.key);
    const reverted = !field.secret && (structured
      ? !value.length && !Object.keys(field.value ?? {}).length
      : JSON.stringify(value) === JSON.stringify(displayValue(field)));
    if (reverted) drafts.delete(field.key);
    else drafts.set(field.key, changes);
    suggestionHint?.remove();
    tools.hidden = reverted;
    feedback.textContent = "";
    feedback.classList.remove("error");
    if (previous !== drafts.has(field.key)) {
      navigation();
      refreshActions();
    }
    notice();
  }
  let control;
  let structured;
  if (!field.readonly && field.kind === "json" && !freeList) {
    structured = structuredEditor(field, draft?.value, catalog, edit, {
      entities: state.entities, profiles: state.profiles,
      newDevice: (group, candidate) => newDeviceRow(group, candidate, deviceIds(), state.deviceDefaults?.[group]),
      batteryIds: () => deviceIds("devices.batteries")
    });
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
    }, values, () => field.key.endsWith("_emr_entity_ids") ? "energy" : null, freeList);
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
  if (field.key === "general.timezone_override") {
    suggestValues(control, "zones", Intl.supportedValuesOf?.("timeZone") || []);
    if (state.timezone) control.placeholder = state.timezone;
  } else if (field.key === "pvforecast.homeassistant.entity_id") {
    suggestValues(control, "pv-entities", state.entities || []);
    form.append(el("p", ui("forecastEntityHint"), "hint"));
  } else if (field.key === "general.latitude" || field.key === "general.longitude") {
    const limit = field.key === "general.latitude" ? 90 : 180;
    control.min = -limit;
    control.max = limit;
  } else if (field.key === deviceMappingKey) {
    form.append(el("p", ui("measurementHint"), "hint"));
  }
  if (suggestionHint) form.append(suggestionHint);
  if (control.tagName === "TEXTAREA") {
    form.append(el("p", ui(!freeList && field.kind === "json" ? "jsonHint" : "listHint"), "hint"));
  }
  if (!field.readonly) {
    feedback.id = "feedback-" + field.key;
    form.append(tools, feedback);
  }
  function update() {
    if (!drafts.has(field.key) || !form.reportValidity()) return;
    let value = structured ? structured.value() : current;
    if (!structured) {
      if (value === "" && field.nullable) value = null;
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
    return body;
  }
  function compactActions(compact) {
    apply.textContent = ui(compact ? "keep" : "apply");
    discard.textContent = ui(compact ? "drop" : "discard");
    apply.setAttribute("aria-label", ui("apply"));
    discard.setAttribute("aria-label", ui("discard"));
  }
  editors.set(field.key, {update, compactActions, addRow: structured?.addRow});
  form.onsubmit = event => {
    event.preventDefault();
    if (busy) return;
    const body = update();
    if (body) submit(body);
  };
  return form;
}

function applyStep() {
  const updates = [];
  for (const [key, editor] of editors) {
    if (!drafts.has(key)) continue;
    const update = editor.update();
    if (!update) return;
    updates.push(update);
  }
  const pair = updates.filter(update => coordinateKeys.includes(update.key) && typeof update.value === "number");
  if (pair.length === 2) {
    const coordinates = property => Object.fromEntries(pair.map(update =>
      [update.key.split(".")[1], update[property]]));
    submit({action: "apply_coordinates", step: "location",
      value: coordinates("value"), expectedValue: coordinates("expectedValue")},
      ...updates.filter(update => !pair.includes(update)));
  } else if (updates.length) submit(...updates);
}

async function submit(...updates) {
  let body = updates[0];
  if (busy) return;
  lock(true);
  notice(ui("loading"));
  const importing = body.action === "import_home_location";
  try {
    // Keep using EOS's single-field validation and replacement semantics. On a
    // failed update, leave that field and subsequent changes available to retry.
    for (body of updates) {
      state = await json("./action", body);
      if (automaticSearch && body.key?.endsWith("_emr_entity_ids")) {
        for (const id of body.value ?? []) automaticSearch.meters.add(id);
      }
      if (body.key) drafts.delete(body.key);
      if (importing || body.action === "apply_coordinates") {
        for (const key of coordinateKeys) drafts.delete(key);
      }
    }
    render();
    const feedback = document.getElementById("feedback-" + body.key);
    if (updates.length > 1 || body.action === "apply_coordinates") notice(ui("appliedStep"));
    else if (body.key && feedback) feedback.textContent = ui("applied");
    else notice(ui(importing ? "locationImported" : body.action === "save" ? "saved" : "applied"));
  } catch (error) {
    const conflict = error?.message === "suggestion_conflict";
    if (conflict) {
      // Discarding a conflicting draft must reveal the current server value.
      try {
        state = await json("./state?step=" + encodeURIComponent(state.step));
      } catch {
        notice(ui("loadError"), () => navigate(state.step, false), true);
        return;
      }
    }
    if (updates.length > 1 || conflict) render();
    const feedback = document.getElementById("feedback-" + body.key);
    if (body.key && feedback) {
      notice(updates.length > 1 ? ui("applyStopped") : "", null, true);
      feedback.classList.add("error");
      feedback.scrollIntoView({block: "center"});
      feedback.textContent = ui(conflict ? "suggestionConflict" : "updateError");
    } else if (conflict) notice(ui("suggestionConflict"), null, true);
    else notice(ui(importing ? "locationError" : body.action === "save" ? "saveError" : "updateError"), null, true);
  } finally {
    lock(false);
  }
}

function stageSuggestions(suggestions, usedMeters = new Set()) {
  // The server cannot see manual assignments made while the search was running.
  for (const [key, draft] of drafts) {
    if (key.endsWith("_emr_entity_ids")) {
      for (const id of draft.value) usedMeters.add(id);
    }
  }
  const hasCoordinateDraft = coordinateKeys.some(key => drafts.has(key));
  for (const {key, step, value, expectedValue} of suggestions) {
    if (drafts.has(key) || (hasCoordinateDraft && coordinateKeys.includes(key))) continue;
    let fieldValue, source;
    if (typeof value === "number") {
      fieldValue = String(value);
      source = "suggestedLocationSource";
    } else if (key === "adapter.provider") {
      fieldValue = value;
      source = "suggestedAdapterSource";
    } else if (Array.isArray(value)) {
      fieldValue = value.filter(id => !usedMeters.has(id));
      if (!fieldValue.length) continue;
      for (const id of fieldValue) usedMeters.add(id);
      source = "suggestedEnergySource";
    } else {
      const mapping = mergeMappings(null, {step, value, expectedValue}, "suggestedDeviceSource");
      if (mapping) drafts.set(key, mapping);
      continue;
    }
    const draft = {step, value: fieldValue, suggested: true, source};
    if (expectedValue !== undefined) draft.expectedValue = expectedValue;
    drafts.set(key, draft);
  }
}

// A Home Assistant response can arrive several steps after Welcome. Only redraw
// newly suggested fields so that open searches and unrelated edits stay intact.
function showAutomaticSuggestions() {
  const {results, edited, meters} = automaticSearch;
  automaticSearch = null;
  const focused = document.activeElement?.closest("form");
  for (const field of state.fields) {
    if (focused && focused.contains(byId("field-" + field.key))) edited.add(field.key);
  }
  const keepLocation = coordinateKeys.some(key => edited.has(key));
  const before = new Set(drafts.keys());
  stageSuggestions(results.filter(({key}) =>
    !edited.has(key) && !(keepLocation && coordinateKeys.includes(key))), meters);
  if (state.step === "start") {
    render();
    if (!byId("suggestion-review-title")) notice(ui("noSetupSuggestions"));
    return;
  }
  if (before.size === drafts.size) return;
  const added = key => drafts.has(key) && !before.has(key);
  if (state.step === "finish" || (state.step === "location" && coordinateKeys.some(added))) {
    render();
    return;
  }
  if (state.step === "devices" && added(deviceMappingKey)) {
    const section = document.querySelector(".device-discovery");
    section.querySelector(".device-results")?.remove();
    appendDeviceResults(section);
  }
  for (const field of state.fields) {
    if (added(field.key)) byId("field-" + field.key).closest("form").replaceWith(fieldForm(field));
  }
  navigation();
  refreshActions();
}

async function loadSuggestions(background = false) {
  if (busy) return;
  const start = state;
  const search = background ? {edited: new Set(drafts.keys()), meters: new Set()} : null;
  automaticSearch = search;
  if (!background) lock(true);
  byId("automatic-preselection").disabled = true;
  progressNotice(ui("lookingForSuggestions"));
  try {
    const result = await json("./suggestions");
    if (background && automaticSearch !== search) return;
    if (!result.available) throw new Error("Setup suggestions unavailable");
    if (background) {
      search.results = result.suggestions;
      if (!busy) showAutomaticSuggestions();
      return;
    }
    stageSuggestions(result.suggestions);
    render();
    if (!byId("suggestion-review-title")) notice(ui("noSetupSuggestions"));
  } catch {
    if (automaticSearch === search) automaticSearch = null;
    if (state === start) notice(ui("setupSuggestionsUnavailable"), null, true);
  } finally {
    if (!automaticSearch) byId("automatic-preselection")?.removeAttribute("disabled");
    if (!background) {
      lock(false);
      (byId("suggestion-review-title") || byId("automatic-preselection"))?.focus();
    }
  }
}

async function findDevices(search, background = false) {
  if (busy) return;
  const initial = state;
  // A slow registry response must never replace a later, explicit network search.
  const request = json("./devices", search);
  discovery.request = request;
  if (!background) lock(true);
  byId("find-home-devices")?.setAttribute("disabled", "");
  progressNotice(ui("deviceDiscoveryInProgress"));
  try {
    const result = await request;
    if (request !== discovery.request || initial !== state || (background && busy)) return;
    if (search?.host && discovery.devices) {
      const known = new Map(discovery.devices.map(device => [device.id, device]));
      for (const device of result.devices) known.set(device.id, device);
      discovery.devices = [...known.values()];
    } else {
      discovery.devices = result.devices;
    }
    discovery.filter = "";
    discovery.showSensors = false;
    discovery.selectedId = result.devices[0]?.id ?? discovery.selectedId;
    state.targets = result.targets;
    state.measurementTargets = result.measurementTargets;
    const container = document.querySelector(".device-discovery");
    container.querySelector(".device-results")?.remove();
    appendDeviceResults(container);
    if (!result.devices.length && search?.host) notice(ui("deviceDiscoveryNoHostMatch"));
    else if (!result.devices.length) notice(ui("deviceDiscoveryEmpty"));
    else notice(ui("deviceDiscoveryComplete").replace("{count}", discovery.devices.length));
  } catch (error) {
    if (request === discovery.request && state === initial) {
      notice(ui(error?.message === "invalid_host" ? "deviceDiscoveryInvalidIp" : "deviceDiscoveryError"), null, true);
    }
  } finally {
    if (request === discovery.request) {
      discovery.request = null;
      byId("find-home-devices")?.removeAttribute("disabled");
    }
    if (!background) {
      lock(false);
      byId("device-discovery-heading")?.focus();
    }
  }
}

async function assignSensor(selection) {
  if (busy) return;
  lock(true);
  progressNotice(ui("deviceDiscoveryAssigning"));
  try {
    const result = await json("./action", {step: "devices", ...selection});
    if (!result.available) throw new Error("Sensor assignment unavailable");
    const proposal = result.suggestions.find(suggestion => suggestion.key === deviceMappingKey);
    const source = selection.action === "assign_sensor" ? "deviceDiscoveryAssignedSource" : "suggestedDeviceSource";
    const draft = proposal && mergeMappings(drafts.get(deviceMappingKey), proposal, source);
    if (draft) drafts.set(deviceMappingKey, draft);
    render();
    notice(ui(draft ? "deviceDiscoveryDraftReady" : "deviceDiscoveryAssignmentUnavailable"));
  } catch (error) {
    const message = error?.message === "suggestion_conflict" ? "suggestionConflict" :
      error?.message === "sensor_assignment_unavailable"
      ? "deviceDiscoveryAssignmentUnavailable" : "deviceDiscoveryAssignmentError";
    notice(ui(message), null, true);
  } finally {
    lock(false);
    byId("device-discovery-heading")?.focus();
  }
}

function renderDeviceDiscovery() {
  const section = el("section", undefined, "device-discovery");
  const heading = el("h2", ui("deviceDiscovery"));
  heading.id = "device-discovery-heading";
  heading.tabIndex = -1;
  section.setAttribute("aria-labelledby", heading.id);
  const search = el("div", undefined, "device-discovery-controls");
  const home = button(ui("deviceDiscoverySearchHome"), () => findDevices());
  home.id = "find-home-devices";
  home.disabled = Boolean(discovery.request);
  if (state.homeAssistantAvailable !== false) search.append(home);
  const network = el("details");
  network.open = discovery.networkOpen || state.homeAssistantAvailable === false;
  network.ontoggle = () => { if (network.isConnected) discovery.networkOpen = network.open; };
  network.append(el("summary", ui("otherSearch")),
    button(ui(state.homeAssistantAvailable === false ? "searchNetworkOnly" : "deviceDiscoverySearchNetwork"),
      () => findDevices({include_network: true})));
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
  network.append(manual);
  section.append(heading, search, network);
  appendDeviceResults(section);
  return section;
}

function appendDeviceResults(section) {
  const mapping = drafts.get(deviceMappingKey);
  if (mapping && !section.querySelector(".pending-mapping")) {
    const pending = el("p", ui("deviceDiscoveryPendingDraft") + " ", "hint pending-mapping");
    pending.append(stepLink("homeassistant", ui("deviceDiscoveryReviewMapping")));
    section.append(pending);
  }
  if (!discovery.devices?.length) return;
  section.append(deviceResults(discovery, {
    ui, mapping, targets: state.measurementTargets || [], suggestionTargets: state.targets || [],
    groups: state.fields.filter(field => !field.readonly).map(field => [field.key, fieldLabel(field.key)]),
    assign: assignSensor, add: (key, device) => editors.get(key).addRow(device)
  }));
}

function renderStart(screen) {
  const shortcuts = el("div", undefined, "shortcuts");
  if (state.homeAssistantAvailable !== false) {
    const automatic = button(ui("automaticPreselection"), () => loadSuggestions());
    automatic.id = "automatic-preselection";
    automatic.disabled = Boolean(automaticSearch);
    shortcuts.append(automatic);
  }
  if (state.steps.some(step => step.id === "devices")) {
    shortcuts.append(stepLink("devices", ui("deviceDiscovery")));
  }
  screen.append(shortcuts);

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
    const status = hasDraft(item.id) ? "draft" : item.pending ? "pending" : "ready";
    link.append(el("strong", stepTitle(item.id)), el("span", ui(status), "flag" + (status === "ready" ? "" : " pending")));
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
  if (drafts.size) {
    section.append(el("h2", ui("pendingDrafts")));
    const pending = el("ul", undefined, "draft-list");
    for (const [key, draft] of drafts) {
      const li = el("li");
      li.append(stepLink(draft.step, fieldLabel(key)), button(ui("discard"), () => {
        drafts.delete(key);
        render();
      }, "text-action"));
      pending.append(li);
    }
    section.append(pending);
  }
  section.append(list);
  return section;
}

function refreshActions() {
  const save = byId("save-configuration");
  if (save) save.disabled = drafts.size > 0;
  byId("reset-drafts").hidden = !drafts.size;
  const keys = [...editors.keys()].filter(key => drafts.has(key));
  const apply = byId("apply-step");
  // Switching providers changes the visible fields. Apply those choices separately.
  apply.hidden = keys.length < 2 || keys.some(key => key.endsWith(".provider"));
  apply.textContent = ui("applyStep").replace("{count}", keys.length);
  for (const editor of editors.values()) editor.compactActions(!apply.hidden);
}

function resetDrafts() {
  if (busy || (drafts.size && !window.confirm(ui("confirmResetDrafts")))) return;
  drafts.clear();
  automaticSearch = null;
  checkedSuggestions = true;
  render();
  if (state.step === "start") byId("content").focus();
  else navigate("start");
}

function locationSource() {
  const fromHome = state.canImportHomeLocation;
  if (!fromHome && (!window.isSecureContext || !navigator.geolocation)) return null;
  const source = button(ui(fromHome ? "importLocation" : "useDeviceLocation"), () => {
    const question = ui(fromHome ? "replaceCoordinateDrafts" : "replaceWithDeviceLocation");
    if (coordinateKeys.some(key => drafts.has(key)) && !window.confirm(question)) return;
    if (fromHome) {
      for (const key of coordinateKeys) automaticSearch?.edited.add(key);
      submit({action: "import_home_location", step: "location"});
      return;
    }
    const current = state;
    source.disabled = true;
    const initial = coordinateKeys.map(key => drafts.get(key));
    const failed = () => {
      source.disabled = false;
      if (current === state && source.isConnected) notice(ui("deviceLocationError"), null, true);
    };
    navigator.geolocation.getCurrentPosition(({coords}) => {
      source.disabled = false;
      if (current !== state || !source.isConnected ||
          coordinateKeys.some((key, index) => drafts.get(key) !== initial[index])) return;
      for (const key of coordinateKeys) {
        const field = state.fields.find(field => field.key === key);
        const value = Number(coords[key.split(".")[1]].toFixed(5));
        if (field.value === value) drafts.delete(key);
        else drafts.set(key, {step: "location", value: String(value),
          expectedValue: field.value, source: "deviceLocationSource"});
      }
      render();
      byId("field-general.latitude").focus();
    }, failed, {timeout: 10000});
  });
  return source;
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
  screen.after(byId("notice"));
  screen.replaceChildren(el("h1", step.title), el("p", step.description, "description"));
  if (state.step === "start") renderStart(screen);
  if (state.step === "devices") screen.append(renderDeviceDiscovery());
  if (state.step === "homeassistant" && state.adapterEnabled === false) {
    const hint = el("p", ui("adapterDisabled") + " ", "step-hint");
    hint.append(stepLink("measurements", stepTitle("measurements")));
    screen.append(hint);
  }
  const suggestedLocation = state.step === "location" && coordinateKeys.some(key => drafts.get(key)?.source);
  if (state.step === "location" && !suggestedLocation) {
    const source = locationSource();
    if (source) screen.append(source);
  }
  if (state.steps[index].pending && step.hint && !suggestedLocation && state.step !== "devices") {
    screen.append(el("p", step.hint, "step-hint"));
  }
  editors.clear();
  const fields = el("div", undefined, "fields fields-" + state.step);
  for (const field of state.fields) fields.append(fieldForm(field));
  if (state.fields.length) screen.append(fields);
  if (state.step === "devices") fields.before(byId("notice"));
  const apply = button("", applyStep, "primary");
  apply.id = "apply-step";
  screen.append(apply);
  if (state.step === "finish") screen.append(review());
  const actions = byId("actions");
  actions.replaceChildren();
  if (index > 0) actions.append(button(ui("back"), () => navigate(state.steps[index - 1].id)));
  const reset = button(ui("resetDrafts"), resetDrafts, "text-action");
  reset.id = "reset-drafts";
  actions.append(reset);
  if (index < state.steps.length - 1) {
    actions.append(button(ui(index === 0 ? "begin" : "next"), () => navigate(state.steps[index + 1].id), "primary"));
  } else {
    const save = button(ui("saveFile"), () => {
      if (!drafts.size) submit({ action: "save", step: "finish" });
    }, "primary");
    save.id = "save-configuration";
    actions.append(save);
  }
  refreshActions();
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
