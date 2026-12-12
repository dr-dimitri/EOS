import { el, button, option } from "./elements.js";

const measurementLabels = new Map([
  ["soc", "deviceReadingSoc"], ["temperature", "deviceReadingTemperature"],
  ["energy", "deviceReadingEnergy"], ["energy_wh", "deviceReadingEnergy"],
  ["positive_integer_wh", "deviceReadingEnergy"], ["power", "deviceReadingPower"],
  ["positive_power", "deviceReadingPower"], ["counter", "deviceReadingCounter"],
  ["epoch", "deviceReadingTimestamp"]
]);
const assignableMeasurementKinds = new Set(["soc", "temperature", "power", "counter", "epoch"]);

const prefixes = {
  "devices.batteries": "battery", "devices.inverters": "inverter",
  "devices.electric_vehicles": "ev", "devices.home_appliances": "appliance"
};

function identity(key) { return key.replaceAll("-", "_"); }

function foldDeviceName(name) {
  return name.normalize("NFKD").toLowerCase().replace(/\p{M}/gu, "").replace(/ß/g, "ss");
}

export function newDeviceRow(group, candidate, existing, defaults) {
  const name = foldDeviceName(candidate?.name || "").replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
  const base = name || prefixes[group];
  const occupied = new Set(existing.map(id => identity(id).toLowerCase()));
  let index = 1;
  let key = name || base + index;
  while (occupied.has(key)) key = base + (name ? "_" : "") + ++index;
  const data = {...defaults, device_id: key};
  const kind = group === "devices.inverters" ? "inverter" : "battery";
  const matches = candidate?.profiles.filter(profile => profile.kind === kind) || [];
  if (group !== "devices.home_appliances" && matches.length === 1) {
    data[kind + "_profile"] = matches[0].name;
  }
  return {key, data};
}

// Each server proposal starts from the saved mapping. Add only its new rows, keeping
// local edits, removals and the original conflict check intact.
export function mergeMappings(draft, proposal, source) {
  const saved = proposal.expectedValue ?? {};
  if (draft) {
    const original = draft.expectedValue;
    if (original !== proposal.expectedValue && (!original || !proposal.expectedValue ||
        Object.keys(original).length !== Object.keys(saved).length ||
        Object.keys(saved).some(key => original[key] !== saved[key]))) {
      throw new Error("suggestion_conflict");
    }
  }
  const rows = draft?.value ?? Object.entries(saved).map(([key, data]) => ({key, data}));
  const usedKeys = new Set(rows.map(row => identity(row.key)));
  const usedSensors = new Set(rows.map(row => row.data));
  const additions = Object.entries(proposal.value)
    .filter(([key, data]) => !Object.hasOwn(saved, key) && !usedKeys.has(identity(key)) &&
      (source !== "suggestedDeviceSource" || !usedSensors.has(data)))
    .map(([key, data]) => ({key, data, suggested: true, source}));
  if (!additions.length) return null;
  return {step: proposal.step, suggested: true, expectedValue: proposal.expectedValue,
    value: [...rows, ...additions]};
}

function sensorAssignment(deviceId, entityId, entityName, targets, {ui, assign}) {
  const controls = el("div", undefined, "device-discovery-controls");
  const select = el("select");
  select.setAttribute("aria-label", ui("deviceDiscoveryMeasurementTarget").replace("{sensor}", () => entityName));
  select.append(option("", ui("deviceDiscoveryChooseMeasurement")), ...targets.map(({deviceId, key}, index) =>
    option(String(index), deviceId + " · " + key)));
  const apply = button(ui("deviceDiscoveryAssign"), () => {
    const target = targets[select.selectedIndex - 1];
    if (target) assign({action: "assign_sensor", deviceId, entityId, targetId: target.deviceId, measurementKey: target.key});
  });
  apply.disabled = true;
  select.onchange = () => { apply.disabled = select.selectedIndex < 1; };
  controls.append(select, apply);
  return controls;
}

function sensors(device, targets, context, discovery) {
  const {ui} = context;
  const details = el("details");
  details.open = discovery.showSensors;
  details.ontoggle = () => { if (details.isConnected) discovery.showSensors = details.open; };
  const entities = el("ul", undefined, "device-discovery-entities");
  let hasMatchingTarget = false;
  for (const {name, id, kind} of device.entities) {
    const label = ui(measurementLabels.get(kind) || "deviceReadingOther");
    const entityName = name === id ? id : name + " (" + id + ")";
    const entity = el("li");
    entity.append(el("span", entityName + " · " + label));
    const targetKind = kind === "positive_power" ? "power" : kind;
    if (device.source === "homeassistant" && id.startsWith("sensor.") && assignableMeasurementKinds.has(targetKind)) {
      const matches = targets.filter(target => target.kind === targetKind);
      if (matches.length) {
        hasMatchingTarget = true;
        entity.append(sensorAssignment(device.id, id, entityName, matches, context));
      }
    }
    entities.append(entity);
  }
  details.append(el("summary", ui("deviceDiscoveryEntities")), entities);
  if (!hasMatchingTarget) details.append(el("p", ui("deviceDiscoveryNoMeasurementTargets"), "hint"));
  return details;
}

function deviceAction(device, targets, {ui, groups, add, assign, suggestionTargets}) {
  const controls = el("div", undefined, "device-discovery-controls");
  const select = el("select");
  select.setAttribute("aria-label", ui("deviceAction"));
  select.add(option("", ui("deviceAction")));
  const actions = new Map();
  for (const [key, title] of groups) {
    select.add(option(key, ui("newDevice").replace("{type}", title)));
    actions.set(key, () => add(key, device));
  }
  const kinds = new Set(device.entities.map(entity => entity.kind));
  // The server can allow explicit measurement assignment on a device whose
  // name is ambiguous for automatic sensor matching.
  const targetIds = new Set(targets.filter(target =>
    suggestionTargets.includes(target.deviceId) && ["soc", "temperature"].includes(target.kind) &&
    kinds.has(target.kind)).map(target => target.deviceId));
  if (device.source === "homeassistant") {
    for (const targetId of targetIds) {
      const value = "target:" + targetId;
      select.add(option(value, ui("existingDevice").replace("{id}", () => targetId)));
      actions.set(value, () => assign({action: "suggest_device", deviceId: device.id, targetId}));
    }
  }
  if (!actions.size) return null;
  const apply = button("", () => actions.get(select.value)?.());
  select.onchange = () => {
    apply.hidden = !select.value;
    apply.textContent = ui(select.value.startsWith("target:") ? "suggestSensors" : "addDevice");
  };
  const normalize = name => foldDeviceName(name).replace(/[^\p{L}\p{N}]/gu, "");
  const name = normalize(device.name);
  const matches = [...targetIds].filter(id => name && name === normalize(id));
  if (matches.length === 1 && actions.has("target:" + matches[0])) {
    select.value = "target:" + matches[0];
  } else if (device.profiles.length === 1) {
    select.value = device.profiles[0].kind === "battery" ? "devices.batteries" : "devices.inverters";
  }
  select.onchange();
  controls.append(select, apply);
  return controls;
}

export function deviceResults(discovery, context) {
  const {ui, mapping} = context;
  const {devices, filter} = discovery;
  const occupied = new Set((mapping?.value || []).map(row => identity(row.key)));
  const targets = context.targets.filter(target => !occupied.has(identity(target.key)));
  const results = el("div", undefined, "device-results");
  const picker = el("select");
  picker.setAttribute("aria-label", ui("foundDevices"));
  const search = el("input");
  search.type = "search";
  search.placeholder = ui("deviceFilter");
  search.setAttribute("aria-label", search.placeholder);
  search.value = filter;
  const info = el("div", undefined, "device-info");
  function describe() {
    const device = devices.find(item => item.id === picker.value);
    info.replaceChildren();
    if (!device) {
      info.append(el("p", ui("noMatchingDevice"), "hint"));
      return;
    }
    const source = ui(device.source === "homeassistant" ? "deviceDiscoveryHomeAssistant" : "deviceDiscoveryNetwork");
    const identity = [...new Set([device.manufacturer, device.model, device.host, source]
      .filter(value => value && value !== device.name))];
    info.append(el("p", identity.join(" · "), "hint"));
    if (device.profiles.length) {
      const names = device.profiles.map(profile => profile.name).join(", ");
      info.append(el("p", ui("deviceDiscoveryProfiles").replace("{profiles}", () => names)));
    }
    const action = deviceAction(device, targets, context);
    if (action) info.append(action);
    if (device.entities.length) info.append(sensors(device, targets, context, discovery));
    else info.append(el("p", ui(device.source === "network" ? "deviceDiscoveryIdentityOnly" : "deviceDiscoveryNoReadings"), "hint"));
  }
  function populate() {
    const query = search.value.toLocaleLowerCase().trim();
    const matches = devices.filter(device => !query ||
      [device.name, device.manufacturer, device.model, device.host, ...device.entities.flatMap(({name, id}) => [name, id])]
        .join(" ").toLocaleLowerCase().includes(query));
    picker.replaceChildren(...matches.map(device => option(device.id, device.name)));
    picker.hidden = !matches.length;
    if (matches.some(device => device.id === discovery.selectedId)) picker.value = discovery.selectedId;
    if (picker.value) discovery.selectedId = picker.value;
    describe();
  }
  picker.onchange = () => { discovery.selectedId = picker.value; describe(); };
  search.oninput = () => { discovery.filter = search.value; populate(); };
  if (devices.length > 5 || filter) results.append(search);
  results.append(picker, info);
  populate();
  return results;
}
