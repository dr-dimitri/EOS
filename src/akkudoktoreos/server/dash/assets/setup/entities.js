// Home Assistant identifies meter units and state classes but does not tag the
// direction of energy flow. Use names only to rank otherwise compatible meters.
const meterNames = {
  load_emr_entity_ids: /verbrauch|consum|household|house.?load/i,
  pv_production_emr_entity_ids: /solar|photovolta|erzeug|production|generation|(?:^|[^a-z])pv/i,
  grid_import_emr_entity_ids: /import|bezug|consum.*grid/i,
  grid_export_emr_entity_ids: /export|einspeis|feed.?in/i
};

const resultLimit = 8;

function relevantEntities(field, entities, measurementKey) {
  const role = field.key.split(".").pop();
  if (Object.hasOwn(meterNames, role)) {
    const meters = entities.filter(entity => entity.kind === "energy");
    const preferred = entity => meterNames[role].test(entity.id + " " + entity.name);
    return meters.sort((left, right) => Number(preferred(right)) - Number(preferred(left)));
  }
  if (role === "device_measurement_entity_ids") {
    const key = measurementKey.replaceAll("_", "-");
    if (key.endsWith("-soc-factor")) return entities.filter(entity => entity.kind === "soc");
    if (key.endsWith("-temperature-degc")) return entities.filter(entity => entity.kind === "temperature");
    if (key.includes("-power-") && key.endsWith("-w")) return entities.filter(entity => entity.kind === "power");
    return entities.filter(entity => entity.kind !== "state");
  }
  if (role === "config_entity_ids") return entities;
  return (field.options || []).map(id => ({id, name: id}));
}

export function entitySearch(field, entities, words, choose, selection, measurementKey = () => "") {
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
    const matches = relevantEntities(field, entities, measurementKey()).filter(({id, name}) =>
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
    hint.textContent = !matches.length ? words.noMatchingEntities :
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
