import { button } from "./elements.js";
import { entitySearch, selectedEntity, suggestValues } from "./entities.js";

// Expose common settings as labelled inputs and keep other properties when editing a row.
const batteryColumns = [
  ["profile", "battery_profile", "text"],
  ["capacity", "profile_adjustment.nominal_capacity_wh", "number"]
];
const deviceColumns = {
  "devices.batteries": batteryColumns,
  "devices.electric_vehicles": batteryColumns,
  "devices.inverters": [
    ["profile", "inverter_profile", "text"],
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

export function structuredEditor(field, draftRows, catalog, onChange, {entities = [], profiles, newDevice, batteryIds}) {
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

  const identity = key => field.measurementKinds ? key.replaceAll("-", "_") : key;
  function validateRows() {
    const keys = editor.querySelectorAll("input[data-row-key]");
    keys.forEach((input, i) => {
      const {key, data} = rows[i];
      const duplicate = rows.some((row, j) => i !== j && identity(row.key) === identity(key));
      input.setCustomValidity(duplicate ? words.duplicate : mapped && key && !data ?
        catalog.ui.entityRequired : "");
    });
  }

  function draw() {
    editor.replaceChildren();
    const keys = document.createElement("datalist");
    keys.id = field.key + "-measurement-keys";
    const choices = field.keys || Object.keys(field.targetTypes || {});
    for (const key of choices) keys.append(new Option(key, key));
    if (keys.options.length) editor.append(keys);
    rows.forEach((row, index) => {
      const group = document.createElement("fieldset");
      group.className = "setup-row";
      const legend = document.createElement("legend");
      legend.textContent = words.row + " " + (index + 1);
      const inputs = document.createElement("div");
      inputs.className = "setup-row-fields";
      group.append(legend, inputs);
      const hint = row.suggested ? document.createElement("p") : null;
      if (hint) {
        hint.className = "hint";
        hint.textContent = catalog.ui[row.source || "suggestedDeviceSource"];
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
      let keyInput;
      if (indexed) {
        const input = control(inputs, device ? words.id : words.key, "text", row.key, key => {
          row.key = key.trim();
          clearSuggestion();
          if (device) row.data = {...row.data, device_id: row.key};
          validateRows();
          emit();
        });
        keyInput = input;
        input.required = true;
        input.pattern = ".*\\S.*";
        input.dataset.rowKey = "";
        if (keys.options.length) input.setAttribute("list", keys.id);
      }
      if (mapped) {
        const selected = document.createElement("div");
        selected.className = "selected-entities";
        const removeEmptyRow = button(words.remove, removeRow, "setup-remove");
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
        }, () => [row.data], () => field.measurementKinds?.[row.key] || field.targetTypes?.[row.key]);
        keyInput.addEventListener("input", () => picker.dispatchEvent(new Event("refresh")));
        group.append(selected, picker, removeEmptyRow);
        drawEntity();
      } else {
        let sizeInput;
        for (const [label, path, type] of columns) {
          const isSize = label === "capacity" || label === "power";
          const value = path.split(".").reduce((object, key) => object?.[key], row.data);
          const input = control(inputs, words[label], type, value, raw => {
            const updated = raw === "" ? null : type === "number" ? Number(raw) : raw;
            row.data = updateProperty(row.data, path, updated);
            // The effective size describes the saved profile and overrides only.
            if (label === "profile" || isSize) {
              row.sizeChanged = true;
              if (sizeInput) sizeInput.placeholder = "";
            }
            emit();
          });
          const id = field.key + "-" + index + "-" + label;
          if (label === "profile") {
            const kind = path === "battery_profile" ? "battery" : "inverter";
            input.required = true;
            suggestValues(input, id, profiles?.[kind] || []);
          } else if (label === "connectedBattery") {
            suggestValues(input, id, batteryIds());
            // A battery can be added, renamed or removed while this row stays open.
            input.onfocus = () => input.list.replaceChildren(
              ...batteryIds().filter(Boolean).map(key => new Option(key, key)));
          } else if (label === "azimuth") {
            suggestValues(input, id, words.directions.split(", ").map((name, i) =>
              ({id: String(i * 45), name})));
          } else if (label === "windowDuration") {
            suggestValues(input, id, ["24 hours", "12 hours", "8 hours", "6 hours", "4 hours", "2 hours", "1 hour"]);
          }
          if (windows) {
            // Existing windows may omit a price. Request one for new windows only.
            input.required = label !== "value" || row.newWindow === true;
            if (label === "value") input.min = "0";
          }
          if (["capacity", "consumption", "duration"].includes(label)) {
            input.step = "1";
            input.min = "1";
            if (label === "duration") input.max = "24";
          }
          if (isSize) {
            sizeInput = input;
            const size = row.data["effective_" + path.split(".")[1]];
            if (size != null && value == null && !row.sizeChanged) input.placeholder = String(size);
          }
        }
        group.append(button(words.remove, removeRow, "setup-remove"));
      }
      editor.append(group);
    });
    validateRows();
    editor.append(button(words.add, () => addRow(), "setup-add"));
  }

  function addRow(candidate) {
    if (!editor.closest("form")?.reportValidity()) return;
    if (device) {
      rows.push(newDevice(field.key, candidate));
    } else {
      let data = {};
      if (mapped) data = "";
      if (plane) data = {surface_tilt: 30, surface_azimuth: 180};
      if (windows && !rows.length) data = {start_time: "00:00:00", duration: "24 hours"};
      rows.push({key: "", data, newWindow: windows});
    }
    draw();
    emit();
    const row = editor.querySelector("fieldset:last-of-type");
    row.scrollIntoView({block: "nearest"});
    const inputs = row.querySelectorAll("input");
    const focus = windows && rows.length === 1 ? inputs[2] : inputs[0];
    focus?.focus();
    focus?.select();
  }
  draw();
  return {
    addRow,
    control: editor,
    value: () => indexed ? Object.fromEntries(rows.map(row => [row.key, row.data])) : rows.map(row => row.data)
  };
}
