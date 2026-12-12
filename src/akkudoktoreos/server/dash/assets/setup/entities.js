const pageSize = 30;

// Native suggestions keep the input editable when the catalog is empty or incomplete.
export function suggestValues(input, id, choices) {
  const list = document.createElement("datalist");
  list.id = id;
  for (const choice of choices) {
    const {id, name} = typeof choice === "string" ? {id: choice, name: choice} : choice;
    list.append(new Option(name || id, id));
  }
  input.setAttribute("list", id);
  input.after(list);
}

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

export function entitySearch(entities, words, choose, selection, preferredKind = () => null, keys = false) {
  const group = document.createElement("details");
  group.className = "entity-search";
  const toggle = document.createElement("summary");
  toggle.textContent = keys ? words.searchKeys : words.searchEntities;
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
  type.hidden = keys;
  if (keys) {
    search.placeholder = words.searchKeys;
    search.setAttribute("aria-label", words.searchKeys);
  }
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
  manualId.placeholder = keys ? words.manualKey : words.manualEntityId;
  manualId.setAttribute("aria-label", manualId.placeholder);
  const add = document.createElement("button");
  add.type = "button";
  add.textContent = keys ? words.addKey : words.addEntity;
  add.disabled = true;
  manual.append(manualId, add);
  const more = document.createElement("button");
  more.type = "button";
  more.textContent = words.moreResults;
  group.append(toggle, filters, hint, list, more, manual);

  function select(id) {
    choose(id);
    group.open = false;
    search.value = "";
    type.value = "";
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
    const kind = preferredKind();
    const fits = entity => entity.kind === kind || (kind === "power" && entity.kind === "positive_power");
    const compatible = kind ? matches.filter(fits) : [];
    const ordered = compatible.length ? [...compatible, ...matches.filter(entry => !fits(entry))] : matches;
    hint.textContent = !matches.length ? (keys ? words.noMatchingKeys : words.noMatchingEntities) :
      compatible.length ? words.preferredEntities.replace("{count}", compatible.length) :
      matches.length > pageSize ? words.refineEntitySearch.replace("{count}", matches.length) : "";
    list.replaceChildren();
    list.scrollTop = 0;
    function appendPage() {
      const first = list.childElementCount;
      for (const {id, name} of ordered.slice(first, first + pageSize)) {
        const row = document.createElement("li");
        if (list.childElementCount < compatible.length) row.className = "compatible";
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
      more.hidden = list.childElementCount >= ordered.length;
      if (first) list.children[first].firstChild.focus();
    }
    appendPage();
    more.onclick = appendPage;
    add.disabled = !manualId.value.trim() || selected.has(manualId.value.trim());
  }
  group.addEventListener("refresh", () => { if (group.open) render(); });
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
