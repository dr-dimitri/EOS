// Home Assistant identifies meter units and state classes but does not tag the
// direction of energy flow. Use names only to rank otherwise compatible meters.
const meterNames = {
  load_emr_entity_ids: /verbrauch|consum|household|house.?load/i,
  pv_production_emr_entity_ids: /solar|photovolta|erzeug|production|generation|(?:^|[^a-z])pv/i,
  grid_import_emr_entity_ids: /import|bezug|consum.*grid/i,
  grid_export_emr_entity_ids: /export|einspeis|feed.?in/i
};

const resultLimit = 8;
const powerKeySuffixes = [
  "-charge-power-w", "-discharge-power-w",
  "-power-l1-w", "-power-l2-w", "-power-l3-w", "-power-3-phase-sym-w"
];

function measurementKind(key, registeredKeys) {
  if (!registeredKeys.includes(key)) {
    // The adapter accepts a legacy underscore alias only when it is unambiguous.
    const aliases = registeredKeys.filter(registered => registered.replaceAll("-", "_") === key);
    if (aliases.length !== 1) return null;
    key = aliases[0];
  }
  if (key.endsWith("-soc-factor")) return "soc";
  if (key.endsWith("-temperature-degc")) return "temperature";
  if (powerKeySuffixes.some(suffix => key.endsWith(suffix))) return "power";
  if (key.endsWith("-full-charge-completed") || key.endsWith(".cycles_completed")) return "counter";
  if (key.endsWith(".run_started_at")) return "epoch";
  return null;
}

function relevantEntities(field, entities, targetKey) {
  const role = field.key.split(".").pop();
  if (Object.hasOwn(meterNames, role)) {
    const meters = entities.filter(entity => entity.kind === "energy");
    const preferred = entity => meterNames[role].test(entity.id + " " + entity.name);
    return meters.sort((left, right) => Number(preferred(right)) - Number(preferred(left)));
  }
  if (role === "device_measurement_entity_ids") {
    const kind = measurementKind(targetKey, field.keys || []);
    return kind ? entities.filter(entity => entity.kind === kind) : [];
  }
  if (role === "config_entity_ids") {
    const type = field.targetTypes?.[targetKey];
    if (type === "integer" || type === "number") {
      // The adapter writes the raw number, so match explicit physical units.
      if (/\/(nominal_capacity_wh|consumption_wh)$/.test(targetKey)) {
        return entities.filter(entity => entity.kind === "energy_wh");
      }
      if (type === "number" && targetKey.endsWith("_w")) return entities.filter(entity => entity.kind === "power");
      if (type === "number" && targetKey.endsWith("_degc")) return entities.filter(entity => entity.kind === "temperature");
      if (type === "integer" && /^devices\/max_(batteries|inverters|electric_vehicles|home_appliances)$/.test(targetKey)) {
        return entities.filter(entity => entity.kind === "integer" || entity.kind === "counter");
      }
    }
    if (type === "boolean" || type === "text") return entities.filter(entity => entity.kind === type);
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
