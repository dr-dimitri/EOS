// Home Assistant identifies meter units and state classes but does not tag the
// direction of energy flow. Use names only to rank otherwise compatible meters.
const meterNames = {
  load_emr_entity_ids: /verbrauch|consum|household|house.?load/i,
  pv_production_emr_entity_ids: /solar|photovolta|erzeug|production|generation|(?:^|[^a-z])pv/i,
  grid_import_emr_entity_ids: /import|bezug|consum.*grid/i,
  grid_export_emr_entity_ids: /export|einspeis|feed.?in/i
};

const resultLimit = 8;
function measurementKind(key, field) {
  const registeredKeys = field.keys || [];
  if (!registeredKeys.includes(key)) {
    // The adapter accepts a legacy underscore alias only when it is unambiguous.
    const aliases = [...new Set(registeredKeys)].filter(registered => registered.replaceAll("-", "_") === key);
    if (aliases.length !== 1) return null;
    key = aliases[0];
  }
  return field.measurementKinds?.[key];
}

function relevantEntities(field, entities, targetKey) {
  const role = field.key.split(".").pop();
  if (Object.hasOwn(meterNames, role)) {
    const meters = entities.filter(entity => entity.kind === "energy");
    const preferred = entity => meterNames[role].test(entity.id + " " + entity.name);
    return meters.sort((left, right) => Number(preferred(right)) - Number(preferred(left)));
  }
  if (role === "device_measurement_entity_ids") {
    const kind = measurementKind(targetKey, field);
    if (kind === "power") {
      return entities.filter(entity => entity.kind === "power" || entity.kind === "positive_power");
    }
    return kind ? entities.filter(entity => entity.kind === kind) : [];
  }
  if (role === "config_entity_ids") {
    const path = targetKey.replace(/^\/+|\/+$/g, "");
    const type = field.targetTypes?.[path];
    if (type === "integer" || type === "number") {
      // The adapter writes the raw number, so match explicit physical units.
      if (/\/(nominal_capacity_wh|consumption_wh)$/.test(path)) {
        return entities.filter(entity => entity.kind === "positive_integer_wh" ||
          (type === "number" && entity.kind === "energy_wh"));
      }
      if (type === "number" && path.endsWith("_w")) {
        return entities.filter(entity => entity.kind === "positive_power");
      }
      if (type === "number" && path.endsWith("_degc")) {
        return entities.filter(entity => entity.kind === "temperature");
      }
      const deviceLimit = /^devices\/max_(batteries|inverters|electric_vehicles|home_appliances)$/;
      if (type === "integer" && deviceLimit.test(path)) {
        return entities.filter(entity => entity.kind === "integer" || entity.kind === "counter");
      }
    }
    if (type === "boolean") return entities.filter(entity => entity.kind === "boolean");
    // Text settings such as time zones have different value constraints.
    // A selector's text type alone cannot establish compatibility.
    return [];
  }
  return (field.options || []).map(id => ({id, name: id}));
}

export function entitySearch(field, entities, words, choose, selection, {
  measurementKey = () => "", legacySensorIds = []
} = {}) {
  const group = document.createElement("details");
  group.className = "entity-search";
  const toggle = document.createElement("summary");
  toggle.textContent = words.searchEntities;
  const search = document.createElement("input");
  search.type = "search";
  search.autocomplete = "off";
  search.placeholder = words.searchEntityName;
  search.setAttribute("aria-label", words.searchEntityName);
  const list = document.createElement("ul");
  const hint = document.createElement("small");
  hint.setAttribute("aria-live", "polite");
  group.append(toggle, search, list, hint);

  function render() {
    const query = search.value.trim().toLocaleLowerCase();
    const selected = new Set(selection());
    const legacy = legacySensorIds.length && Object.hasOwn(meterNames, field.key.split(".").pop());
    const candidates = legacy && query ? legacySensorIds.map(id => ({id, name: id})) :
      relevantEntities(field, entities, measurementKey());
    const matches = candidates.filter(({id, name}) =>
      !selected.has(id) && (id + " " + name).toLocaleLowerCase().includes(query)
    );
    list.replaceChildren();
    for (const {id, name} of matches.slice(0, resultLimit)) {
      const row = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = name || id;
      if (name && name !== id) {
        const identifier = document.createElement("small");
        identifier.textContent = id;
        button.append(identifier);
      }
      button.onclick = () => {
        choose(id);
        group.open = false;
        search.value = "";
        toggle.focus();
      };
      row.append(button);
      list.append(row);
    }
    hint.textContent = legacy ? words.legacyEntitySearch : !matches.length ? words.noMatchingEntities :
      matches.length > resultLimit ? words.refineEntitySearch.replace("{count}", matches.length) : "";
  }
  group.ontoggle = () => {
    if (group.open) render();
  };
  search.oninput = render;
  search.onkeydown = event => {
    if (event.key === "Escape") {
      group.open = false;
      toggle.focus();
    } else if (event.key === "Enter") {
      // Search never submits the surrounding configuration form.
      event.preventDefault();
      list.querySelector("button")?.focus();
    }
  };
  return group;
}
