const resultLimit = 8;

function entityType(id) {
  return id.split(".", 1)[0];
}

export function selectedEntity(id, entities, words, remove) {
  const name = entities.find(entity => entity.id === id)?.name || id;
  const entry = document.createElement("div");
  entry.className = "selected-entity";
  const label = document.createElement("span");
  label.textContent = name;
  if (name !== id) {
    const identifier = document.createElement("small");
    identifier.textContent = id;
    label.append(identifier);
  }
  entry.append(label);
  if (remove) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "×";
    button.setAttribute("aria-label", words.removeEntity.replace("{name}", () => name));
    button.onclick = remove;
    entry.append(button);
  }
  return entry;
}

export function entitySearch(entities, words, choose, selection) {
  const group = document.createElement("details");
  group.className = "entity-search";
  const toggle = document.createElement("summary");
  toggle.textContent = words.searchEntities;
  const filters = document.createElement("div");
  filters.className = "entity-filters";
  const type = document.createElement("select");
  type.setAttribute("aria-label", words.entityType);
  type.add(new Option(words.allEntityTypes, ""));
  for (const domain of [...new Set(entities.map(({id}) => entityType(id)))].sort()) {
    type.add(new Option(domain, domain));
  }
  const search = document.createElement("input");
  search.type = "search";
  search.autocomplete = "off";
  search.placeholder = words.searchEntityName;
  search.setAttribute("aria-label", words.searchEntityName);
  filters.append(type, search);
  const list = document.createElement("ul");
  const hint = document.createElement("small");
  hint.setAttribute("aria-live", "polite");
  const manual = document.createElement("div");
  manual.className = "entity-manual";
  const manualId = document.createElement("input");
  manualId.type = "text";
  manualId.autocomplete = "off";
  manualId.spellcheck = false;
  manualId.placeholder = words.manualEntityId;
  manualId.setAttribute("aria-label", words.manualEntityId);
  const add = document.createElement("button");
  add.type = "button";
  add.textContent = words.addEntity;
  add.disabled = true;
  manual.append(manualId, add);
  group.append(toggle, filters, list, hint, manual);

  function select(id) {
    choose(id);
    group.open = false;
    search.value = "";
    manualId.value = "";
    add.disabled = true;
    toggle.focus();
  }

  function render() {
    const query = search.value.trim().toLocaleLowerCase();
    const selected = new Set(selection());
    const matches = entities.filter(({id, name}) =>
      !selected.has(id) && (!type.value || entityType(id) === type.value) &&
      (id + " " + name).toLocaleLowerCase().includes(query)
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
      button.onclick = () => select(id);
      row.append(button);
      list.append(row);
    }
    hint.textContent = !matches.length ? words.noMatchingEntities :
      matches.length > resultLimit ? words.refineEntitySearch.replace("{count}", matches.length) : "";
    add.disabled = !manualId.value.trim() || selected.has(manualId.value.trim());
  }
  group.ontoggle = () => {
    if (group.open) render();
  };
  type.onchange = render;
  search.oninput = render;
  manualId.oninput = () => {
    const id = manualId.value.trim();
    add.disabled = !id || selection().includes(id);
  };
  add.onclick = () => select(manualId.value.trim());
  group.onkeydown = event => {
    if (event.key === "Escape" && event.target !== type) {
      group.open = false;
      toggle.focus();
    } else if (event.key === "Enter" && event.target === search) {
      event.preventDefault();
      list.querySelector("button")?.focus();
    } else if (event.key === "Enter" && event.target === manualId) {
      event.preventDefault();
      add.click();
    }
  };
  return group;
}
