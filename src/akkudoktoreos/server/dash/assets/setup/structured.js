import { entitySearch, selectedEntity } from "./entities.js";

// Expose common settings as labelled inputs and keep other properties when editing a row.
const deviceColumns = {
  "devices.batteries": [["capacity", "profile_adjustment.nominal_capacity_wh", "number"]],
  "devices.electric_vehicles": [["capacity", "profile_adjustment.nominal_capacity_wh", "number"]],
  "devices.inverters": [
    ["power", "profile_adjustment.nominal_power_w", "number"],
    ["connectedBattery", "battery_id", "text"]
  ],
  "devices.home_appliances": [
    ["consumption", "consumption_wh", "number"],
    ["duration", "duration_h", "number"]
  ]
};

const planeColumns = [
  ["peakpower", "peakpower", "number"],
  ["tilt", "surface_tilt", "number"],
  ["azimuth", "surface_azimuth", "number"],
  ["inverterPower", "inverter_paco", "number"]
];

const windowColumns = [
  ["startTime", "start_time", "text"],
  ["windowDuration", "duration", "text"],
  ["value", "value", "number"]
];

function button(text, className, action) {
  const element = document.createElement("button");
  element.type = "button";
  element.className = className;
  element.textContent = text;
  element.addEventListener("click", action);
  return element;
}

function control(parent, label, type, value, change) {
  const wrapper = document.createElement("label");
  const caption = document.createElement("span");
  caption.textContent = label;
  const input = document.createElement("input");
  input.type = type;
  if (type === "number") input.step = "any";
  input.value = value ?? "";
  input.addEventListener("input", () => change(input.value));
  wrapper.append(caption, input);
  parent.append(wrapper);
  return input;
}

function updateProperty(record, path, value) {
  const [property, child] = path.split(".");
  if (child) {
    return {...record, [property]: {...record[property], [child]: value}};
  }
  return {...record, [property]: value};
}

export function structuredEditor(field, draftRows, catalog, onChange, entities, suggestionSource) {
  const device = Object.hasOwn(deviceColumns, field.key);
  const mapped = field.widget === "map";
  const indexed = device || mapped;
  const plane = field.key === "pvforecast.planes";
  const windows = field.widget === "time_windows";
  if (!device && !mapped && !plane && !windows) return null;
  const words = catalog.editor;
  const editor = document.createElement("div");
  editor.className = "setup-collection";
  // Keep the editable rows until submission: two temporarily identical IDs
  // cannot be represented in the object that the EOS API expects.
  const rows = draftRows ?? (indexed
    ? Object.entries(field.value ?? {}).map(([key, data]) => ({key, data}))
    : (field.value ?? []).map(data => ({data})));
  const columns = device ? deviceColumns[field.key] : plane ? planeColumns : windowColumns;

  function emit() {
    onChange(rows);
  }

  function validateRows() {
    const keys = editor.querySelectorAll("input[data-row-key]");
    keys.forEach((input, i) => {
      const {key, data} = rows[i];
      const duplicate = rows.some((row, j) => i !== j && row.key === key);
      input.setCustomValidity(duplicate ? words.duplicate : mapped && key && !data ?
        catalog.ui.entityRequired : "");
    });
  }

  function draw() {
    editor.replaceChildren();
    const keys = document.createElement("datalist");
    keys.id = field.key + "-measurement-keys";
    for (const key of field.keys || []) keys.append(new Option(key, key));
    if (keys.options.length) editor.append(keys);
    rows.forEach((row, index) => {
      const group = document.createElement("fieldset");
      group.className = "setup-row";
      const legend = document.createElement("legend");
      legend.textContent = words.row + " " + (index + 1);
      const inputs = document.createElement("div");
      inputs.className = "setup-row-fields";
      group.append(legend, inputs);
      const hint = row.suggested && suggestionSource ? document.createElement("p") : null;
      if (hint) {
        hint.className = "hint";
        hint.textContent = suggestionSource;
      }
      function clearSuggestion() {
        if (hint) {
          row.suggested = false;
          hint.remove();
        }
      }
      function removeRow() {
        rows.splice(index, 1);
        draw();
        emit();
        editor.querySelector(".setup-add").focus();
      }
      if (indexed) {
        const input = control(inputs, device ? words.id : words.key, "text", row.key, key => {
          row.key = key.trim();
          clearSuggestion();
          if (device) row.data = {...row.data, device_id: row.key};
          validateRows();
          emit();
        });
        input.required = true;
        input.pattern = ".*\\S.*";
        input.dataset.rowKey = "";
        if (keys.options.length) input.setAttribute("list", keys.id);
      }
      if (mapped) {
        const selected = document.createElement("div");
        selected.className = "selected-entities";
        const removeEmptyRow = button(words.remove, "setup-remove", removeRow);
        function drawEntity() {
          selected.replaceChildren();
          if (row.data) selected.append(selectedEntity(row.data, entities, catalog.ui, removeRow));
          if (hint && row.suggested) selected.after(hint);
          removeEmptyRow.hidden = Boolean(row.data);
        }
        const picker = entitySearch(entities, catalog.ui, id => {
          row.data = id;
          clearSuggestion();
          drawEntity();
          validateRows();
          emit();
        }, () => [row.data]);
        group.append(selected, picker, removeEmptyRow);
        drawEntity();
      } else {
        for (const [label, path, type] of columns) {
          const value = path.split(".").reduce((object, key) => object?.[key], row.data);
          control(inputs, words[label], type, value, raw => {
            const updated = raw === "" ? null : type === "number" ? Number(raw) : raw;
            row.data = updateProperty(row.data, path, updated);
            emit();
          });
        }
        group.append(button(words.remove, "setup-remove", removeRow));
      }
      editor.append(group);
    });
    validateRows();
    editor.append(button(words.add, "setup-add", () => {
      if (!editor.closest("form")?.reportValidity()) return;
      rows.push({key: "", data: mapped ? "" : plane ? {surface_tilt: 30, surface_azimuth: 180} : {}});
      draw();
      emit();
      editor.querySelectorAll("fieldset:last-of-type input")[0]?.focus();
    }));
  }
  draw();
  return {
    control: editor,
    value: () => indexed ? Object.fromEntries(rows.map(row => [row.key, row.data])) : rows.map(row => row.data)
  };
}
