(() => {
  "use strict";

  const root = document.querySelector("[data-review-page]");
  if (!root) return;

  const jobId = root.getAttribute("data-job-id");
  const lowConfidence = Number(root.getAttribute("data-low-confidence")) || 0.75;
  const apiFetch = window.DocuSheet && window.DocuSheet.apiFetch
    ? window.DocuSheet.apiFetch
    : (url, options) => fetch(url, options);
  const showToast = window.DocuSheet && window.DocuSheet.showToast
    ? window.DocuSheet.showToast
    : (message) => window.console.log(message);

  const editor = root.querySelector("[data-schema-editor]");
  const preview = root.querySelector("[data-preview]");
  const summary = root.querySelector("[data-validation-summary]");
  const schemaNote = root.querySelector("[data-schema-note]");
  const saveNote = root.querySelector("[data-save-note]");
  const templateSelect = root.querySelector("[data-template-select]");
  const templateHint = root.querySelector("[data-template-hint]");
  const schemaStatusEl = root.querySelector("[data-schema-status]");
  const schemaStatusText = root.querySelector("[data-schema-status-text]");
  const imputationPanel = root.querySelector("[data-imputation-panel]");
  const imputationBody = root.querySelector("[data-imputation-body]");
  const imputationCount = root.querySelector("[data-imputation-count]");
  const previewMeta = root.querySelector("[data-preview-meta]");
  const advancedPanel = root.querySelector("[data-advanced-panel]");
  const advancedToggle = root.querySelector("[data-toggle-advanced]");
  const advancedLabel = root.querySelector("[data-advanced-label]");
  const approveButton = root.querySelector("[data-approve-export]");
  const approveLabel = root.querySelector("[data-approve-export-label]");
  const approvalNote = root.querySelector("[data-approval-note]");

  let schema = null;
  let schemaStatus = "none";
  let suggestion = null;
  let availableFields = [];
  let availableTables = [];
  let records = [];
  let issues = [];
  let reportSummary = null;
  let missingGroups = [];
  let imputations = [];
  let templates = new Map();
  let dirty = false;
  let exporting = false;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function clone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function slug(value, fallback) {
    const cleaned = String(value || "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 64);
    return cleaned || fallback;
  }

  function uniqueKey(base, used) {
    let candidate = base;
    let counter = 2;
    while (used.has(candidate)) {
      candidate = `${base}_${counter}`;
      counter += 1;
    }
    used.add(candidate);
    return candidate;
  }

  function uniqueHeader(base, used) {
    let candidate = base;
    let counter = 2;
    while (used.has(candidate.trim().toLowerCase())) {
      candidate = `${base} (${counter})`;
      counter += 1;
    }
    used.add(candidate.trim().toLowerCase());
    return candidate;
  }

  function systemColumns() {
    return [
      { key: "source_file", header: "Source File", type: "text", source: { kind: "blank" }, required: false },
      { key: "source_page", header: "Source Page", type: "integer", source: { kind: "blank" }, required: false }
    ];
  }

  function firstTable() {
    return availableTables[0] || null;
  }

  function sourceFor(kind) {
    if (kind === "field") {
      return { kind: "field", field_key: availableFields[0] ? availableFields[0].key : "" };
    }
    if (kind === "table_column") {
      const table = firstTable();
      return {
        kind: "table_column",
        table_id: table ? table.table_id : "",
        header: table && table.headers.length ? table.headers[0] : ""
      };
    }
    if (kind === "constant") {
      return { kind: "constant", value: "" };
    }
    return { kind: "blank" };
  }

  function newColumn(usedKeys, usedHeaders, kind) {
    return {
      key: uniqueKey("column", usedKeys),
      header: uniqueHeader("Column", usedHeaders),
      type: "text",
      source: sourceFor(kind || "blank"),
      required: false
    };
  }

  function fallbackSchema() {
    const usedKeys = new Set(["source_file", "source_page"]);
    const usedHeaders = new Set(["source file", "source page"]);
    const columns = systemColumns();
    availableFields.forEach((field) => {
      if (usedKeys.has(field.key)) return;
      columns.push({
        key: uniqueKey(slug(field.key, "field"), usedKeys),
        header: uniqueHeader(field.label || field.key, usedHeaders),
        type: field.type || "text",
        source: { kind: "field", field_key: field.key },
        required: false
      });
    });

    const sheets = [{
      name: "Extracted data",
      record_mode: "document",
      columns
    }];

    const groups = new Map();
    availableTables.forEach((table) => {
      const signature = `${table.table_id}|${(table.headers || []).join("|")}`;
      if (!groups.has(signature)) {
        groups.set(signature, table);
      }
    });
    let index = 1;
    groups.forEach((table) => {
      const tableKeys = new Set(["source_file", "source_page"]);
      const tableHeaders = new Set(["source file", "source page"]);
      const tableColumns = systemColumns();
      (table.headers || []).forEach((header, headerIndex) => {
        tableColumns.push({
          key: uniqueKey(slug(header, `column_${headerIndex + 1}`), tableKeys),
          header: uniqueHeader(header || `Column ${headerIndex + 1}`, tableHeaders),
          type: "text",
          source: {
            kind: "table_column",
            table_id: table.table_id,
            header: header || `Column ${headerIndex + 1}`
          },
          required: false
        });
      });
      sheets.push({
        name: `Table ${index}`,
        record_mode: "page",
        columns: tableColumns
      });
      index += 1;
    });

    return { version: "1.0", sheets };
  }

  function markDirty() {
    dirty = true;
    if (schemaNote) schemaNote.textContent = "Unsaved schema changes.";
    updateSimpleState();
  }

  function setNote(message) {
    if (schemaNote) schemaNote.textContent = message || "";
    dirty = false;
    updateSimpleState();
  }

  function suggestionSource(record) {
    if (!record) return "built-in rules";
    const model = record.model ? ` (${record.model})` : "";
    if (record.source === "local") return `built-in model${model}`;
    if (record.source === "hosted") return `hosted model${model}`;
    return "built-in rules";
  }

  function setSchemaStatus(message, tone, detail) {
    if (!schemaStatusEl || !schemaStatusText) return;
    schemaStatusEl.classList.remove(
      "schema-status--suggested",
      "schema-status--approved"
    );
    schemaStatusText.replaceChildren();
    if (!message) {
      schemaStatusEl.hidden = true;
      return;
    }
    schemaStatusEl.hidden = false;
    if (tone) schemaStatusEl.classList.add(`schema-status--${tone}`);
    schemaStatusText.appendChild(document.createTextNode(message));
    if (detail) {
      schemaStatusText.appendChild(element("span", "schema-status__detail", detail));
    }
  }

  function renderSchemaStatus() {
    if (schemaStatus === "approved") {
      let message = "Schema approved. Export is unlocked.";
      if (suggestion && suggestion.approved_as_suggested === true) {
        message = "Schema approved as suggested. Export is unlocked.";
      } else if (suggestion && suggestion.approved_as_suggested === false) {
        message = "Schema approved with edits. Export is unlocked.";
      }
      setSchemaStatus(message, "approved");
      return;
    }
    if (schemaStatus === "suggested" && suggestion) {
      const detail = suggestion.fallback_reason
        ? `Rules fallback: ${suggestion.fallback_reason}`
        : "";
      setSchemaStatus(
        `Suggested by ${suggestionSource(suggestion)} · not approved yet. Check the preview, then approve & export.`,
        "suggested",
        detail
      );
      return;
    }
    setSchemaStatus("");
  }

  function updateSimpleState() {
    if (approveButton) approveButton.disabled = Boolean(exporting);
    if (approveLabel) {
      let label = "Approve & Export";
      if (exporting) {
        label = "Preparing…";
      } else if (schemaStatus === "approved") {
        label = dirty ? "Save & Export" : "Export Excel";
      }
      approveLabel.textContent = label;
    }
    if (!approvalNote) return;
    if (schemaStatus === "approved" && !dirty) {
      approvalNote.textContent = "Schema approved. Export the workbook in one click.";
    } else if (schemaStatus === "approved") {
      approvalNote.textContent = "Your schema edits are saved and exported in one click.";
    } else if (schemaStatus === "suggested" && dirty) {
      approvalNote.textContent = "Your schema edits are saved, approved and exported in one click.";
    } else if (schemaStatus === "suggested") {
      approvalNote.textContent = "One click approves the suggested schema and downloads the Excel workbook.";
    } else {
      approvalNote.textContent = "One click approves the prepared schema and downloads the Excel workbook.";
    }
  }

  function toggleAdvanced(forceOpen) {
    if (!advancedPanel || !advancedToggle) return;
    const open = typeof forceOpen === "boolean" ? forceOpen : advancedPanel.hidden;
    advancedPanel.hidden = !open;
    advancedToggle.setAttribute("aria-expanded", open ? "true" : "false");
    if (advancedLabel) advancedLabel.textContent = open ? "Hide advanced" : "Advanced";
    if (open) {
      window.requestAnimationFrame(() => {
        advancedPanel.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }
  }

  function inputField(value, attributes, type) {
    const input = document.createElement("input");
    input.type = type || "text";
    input.value = value === null || value === undefined ? "" : String(value);
    Object.entries(attributes || {}).forEach(([key, val]) => {
      input.setAttribute(key, String(val));
    });
    return input;
  }

  function selectField(current, options, attributes) {
    const select = document.createElement("select");
    Object.entries(attributes || {}).forEach(([key, val]) => {
      select.setAttribute(key, String(val));
    });
    options.forEach(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      option.selected = String(value) === String(current);
      select.appendChild(option);
    });
    return select;
  }

  function binding(sheetIndex, columnIndex, path) {
    const attributes = { "data-sheet-index": sheetIndex, "data-bind": path };
    if (columnIndex !== null && columnIndex !== undefined) {
      attributes["data-column-index"] = columnIndex;
    }
    return attributes;
  }

  function renderSourceDetail(sheetIndex, columnIndex, column) {
    const detail = element("div", "schema-source-detail");
    const kind = column.source.kind;
    if (kind === "field") {
      const fieldKeys = new Set(availableFields.map((field) => field.key));
      if (column.source.field_key && !fieldKeys.has(column.source.field_key)) {
        fieldKeys.add(column.source.field_key);
      }
      const options = Array.from(fieldKeys).map((key) => {
        const field = availableFields.find((item) => item.key === key);
        return [key, field ? `${field.label} (${key})` : key];
      });
      if (!options.length) {
        detail.appendChild(inputField(column.source.field_key || "", binding(sheetIndex, columnIndex, "source.field_key")));
      } else {
        detail.appendChild(selectField(column.source.field_key || "", options, binding(sheetIndex, columnIndex, "source.field_key")));
      }
    } else if (kind === "table_column") {
      const tableOptions = [];
      const seen = new Set();
      availableTables.forEach((table) => {
        if (seen.has(table.table_id)) return;
        seen.add(table.table_id);
        tableOptions.push([table.table_id, `Table ${table.table_id} · page ${table.page}`]);
      });
      if (!tableOptions.length) {
        detail.appendChild(inputField(column.source.table_id || "", binding(sheetIndex, columnIndex, "source.table_id")));
        detail.appendChild(inputField(column.source.header || "", binding(sheetIndex, columnIndex, "source.header")));
      } else {
        detail.appendChild(selectField(column.source.table_id || "", tableOptions, binding(sheetIndex, columnIndex, "source.table_id")));
        const table = availableTables.find((item) => item.table_id === column.source.table_id) || firstTable();
        const headers = table ? table.headers : [];
        const headerOptions = headers.map((header) => [header, header]);
        if (column.source.header && !headers.includes(column.source.header)) {
          headerOptions.push([column.source.header, column.source.header]);
        }
        if (!headerOptions.length) {
          headerOptions.push(["", "Choose a table first"]);
        }
        detail.appendChild(selectField(column.source.header || "", headerOptions, binding(sheetIndex, columnIndex, "source.header")));
      }
    } else if (kind === "constant") {
      detail.appendChild(inputField(column.source.value || "", binding(sheetIndex, columnIndex, "source.value")));
    } else {
      detail.appendChild(element("span", "muted", "No value is written for this column."));
    }
    return detail;
  }

  function renderSchema() {
    if (!editor) return;
    editor.replaceChildren();
    if (!schema || !Array.isArray(schema.sheets) || !schema.sheets.length) {
      const empty = element("div", "empty-panel empty-panel--flush");
      empty.appendChild(element("h3", null, "No schema yet"));
      empty.appendChild(element("p", null, "Add a sheet to start mapping fields and table columns."));
      const button = element("button", "btn btn--dark", "Add a sheet");
      button.type = "button";
      button.setAttribute("data-add-sheet", "");
      empty.appendChild(button);
      editor.appendChild(empty);
      return;
    }

    schema.sheets.forEach((sheet, sheetIndex) => {
      const section = element("section", "schema-sheet");
      const head = element("div", "schema-sheet__head");

      const nameInput = inputField(sheet.name, {
        ...binding(sheetIndex, null, "name"),
        "aria-label": "Sheet name",
        maxlength: "31"
      });
      nameInput.classList.add("schema-sheet__name");
      head.appendChild(nameInput);

      const modeSelect = selectField(
        sheet.record_mode || "document",
        [["document", "One row per file"], ["page", "One row per page"]],
        binding(sheetIndex, null, "record_mode")
      );
      modeSelect.classList.add("schema-sheet__mode");
      head.appendChild(modeSelect);

      if (schema.sheets.length > 1) {
        const removeSheet = element("button", "icon-button", "×");
        removeSheet.type = "button";
        removeSheet.setAttribute("data-action", "delete-sheet");
        removeSheet.setAttribute("data-sheet-index", sheetIndex);
        removeSheet.setAttribute("aria-label", `Delete ${sheet.name}`);
        head.appendChild(removeSheet);
      }
      section.appendChild(head);

      const scroll = element("div", "table-scroll");
      const table = element("table", "schema-table");
      const thead = element("thead");
      const headRow = element("tr");
      ["Header", "Key", "Type", "Source", "Mapping", "Required", ""].forEach((label) => {
        headRow.appendChild(element("th", null, label));
      });
      thead.appendChild(headRow);
      table.appendChild(thead);

      const tbody = element("tbody");
      sheet.columns.forEach((column, columnIndex) => {
        const row = element("tr");
        row.setAttribute("data-schema-column", columnIndex);

        const headerCell = element("td");
        headerCell.appendChild(inputField(column.header, {
          ...binding(sheetIndex, columnIndex, "header"),
          "aria-label": "Column header"
        }));
        row.appendChild(headerCell);

        const keyCell = element("td");
        keyCell.appendChild(inputField(column.key, {
          ...binding(sheetIndex, columnIndex, "key"),
          "aria-label": "Column key",
          pattern: "[a-z0-9_]+"
        }));
        row.appendChild(keyCell);

        const typeCell = element("td");
        typeCell.appendChild(selectField(
          column.type,
          [
            ["text", "Text"],
            ["integer", "Integer"],
            ["decimal", "Decimal"],
            ["date", "Date"],
            ["boolean", "Boolean"]
          ],
          binding(sheetIndex, columnIndex, "type")
        ));
        row.appendChild(typeCell);

        const sourceCell = element("td");
        sourceCell.appendChild(renderSourceDetail(sheetIndex, columnIndex, column));
        row.appendChild(sourceCell);

        const requiredCell = element("td");
        const required = document.createElement("input");
        required.type = "checkbox";
        required.checked = Boolean(column.required);
        required.setAttribute("data-sheet-index", sheetIndex);
        required.setAttribute("data-column-index", columnIndex);
        required.setAttribute("data-bind", "required");
        required.setAttribute("aria-label", "Required column");
        requiredCell.appendChild(required);
        row.appendChild(requiredCell);

        const actions = element("td", "schema-row-actions");
        const up = element("button", "icon-button", "↑");
        up.type = "button";
        up.setAttribute("data-action", "move-column-up");
        up.setAttribute("data-sheet-index", sheetIndex);
        up.setAttribute("data-column-index", columnIndex);
        up.setAttribute("aria-label", "Move column up");
        up.disabled = columnIndex === 0;
        actions.appendChild(up);

        const down = element("button", "icon-button", "↓");
        down.type = "button";
        down.setAttribute("data-action", "move-column-down");
        down.setAttribute("data-sheet-index", sheetIndex);
        down.setAttribute("data-column-index", columnIndex);
        down.setAttribute("aria-label", "Move column down");
        down.disabled = columnIndex === sheet.columns.length - 1;
        actions.appendChild(down);

        if (sheet.columns.length > 1) {
          const remove = element("button", "icon-button", "×");
          remove.type = "button";
          remove.setAttribute("data-action", "delete-column");
          remove.setAttribute("data-sheet-index", sheetIndex);
          remove.setAttribute("data-column-index", columnIndex);
          remove.setAttribute("aria-label", "Delete column");
          actions.appendChild(remove);
        }
        row.appendChild(actions);
        tbody.appendChild(row);
      });
      table.appendChild(tbody);
      scroll.appendChild(table);
      section.appendChild(scroll);

      const addColumn = element("button", "btn btn--light btn--small", "Add column");
      addColumn.type = "button";
      addColumn.setAttribute("data-action", "add-column");
      addColumn.setAttribute("data-sheet-index", sheetIndex);
      section.appendChild(addColumn);
      editor.appendChild(section);
    });
  }

  let recordVersion = 1;
  let unsavedEdits = false;
  let autosaveTimer = 0;
  let zoomLevel = 1;
  let currentIssueIndex = -1;
  const autosaveStatus = root.querySelector("[data-autosave-status]");
  const issuesFilter = root.querySelector("[data-issues-filter]");
  const zoomLabel = root.querySelector("[data-zoom-label]");
  const shortcutsDialog = document.getElementById("shortcuts-dialog");

  function setAutosaveState(text) {
    if (autosaveStatus) autosaveStatus.textContent = text || "";
  }

  function renderSummary() {
    if (!summary) return;
    summary.replaceChildren();
    if (!reportSummary) return;

    const cards = [
      ["Rows", String(reportSummary.records || 0)],
      ["Errors", String(reportSummary.errors || 0)],
      ["Warnings", String(reportSummary.warnings || 0)]
    ];
    cards.forEach(([label, value]) => {
      const card = element("div", "summary-stat");
      card.appendChild(element("span", "summary-stat__label", label));
      card.appendChild(element("strong", "summary-stat__value", value));
      summary.appendChild(card);
    });
  }

  function renderPreview() {
    if (!preview) return;
    preview.replaceChildren();
    if (!schema) return;
    let hasRows = false;

    schema.sheets.forEach((sheet) => {
      const sheetRecords = records.filter((record) => record.sheet === sheet.name);
      const section = element("section", "preview-sheet");
      const head = element("div", "preview-sheet__head");
      head.appendChild(element("h3", null, sheet.name));
      head.appendChild(element("span", "section-meta", `${sheetRecords.length} row${sheetRecords.length === 1 ? "" : "s"}`));
      section.appendChild(head);

      if (!sheetRecords.length) {
        section.appendChild(element("p", "muted", "No rows for this sheet yet."));
        preview.appendChild(section);
        return;
      }
      hasRows = true;

      const scroll = element("div", "table-scroll");
      const table = element("table", "preview-table");
      const thead = element("thead");
      const headRow = element("tr");
      sheet.columns.forEach((column) => headRow.appendChild(element("th", null, column.header)));
      thead.appendChild(headRow);
      table.appendChild(thead);
      const tbody = element("tbody");
      sheetRecords.forEach((record) => {
        const row = element("tr");
        sheet.columns.forEach((column) => {
          const cell = record.cells[column.key] || {};
          const value = cell.value === null || cell.value === undefined ? "" : String(cell.value);
          const display = value || (cell.raw_value ? String(cell.raw_value) : "—");
          const cellNode = element("td", value ? "" : "preview-empty", display);
          if (cell.source_page && Array.isArray(cell.bbox) && cell.bbox.length === 4) {
            cellNode.classList.add("preview-sourceable");
            cellNode.setAttribute("data-preview-source", "");
            cellNode.setAttribute("data-source-page", String(cell.source_page));
            cellNode.setAttribute("data-source-bbox", cell.bbox.join(","));
            cellNode.title = "Show this value on the page";
          }
          const flags = cell.flags || [];
          if (flags.includes("low_confidence") || (cell.confidence !== null && cell.confidence < lowConfidence)) {
            cellNode.classList.add("preview-low");
          }
          if (flags.includes("duplicate_value") || flags.includes("invalid_type")) {
            cellNode.classList.add("preview-error");
          }
          row.appendChild(cellNode);
        });
        tbody.appendChild(row);
      });
      table.appendChild(tbody);
      scroll.appendChild(table);
      section.appendChild(scroll);
      preview.appendChild(section);
    });

    if (!hasRows && schema.sheets.length) {
      preview.appendChild(element("p", "muted", "The current schema produced no rows."));
    }
  }

  function missingTargetLabel(entry) {
    if (entry.kind === "field") return `Page ${entry.page}`;
    return `Row ${entry.row_number}`;
  }

  function updateImputationReason(select) {
    const row = select.closest("[data-imputation-entry]");
    if (!row) return;
    const reason = row.querySelector("[data-impute-reason]");
    if (!reason) return;
    if (!select.value) {
      reason.textContent = "";
    } else if (select.value === "manual") {
      const input = row.querySelector("[data-impute-manual]");
      reason.textContent = input && input.value.trim()
        ? "Uses the value you entered."
        : "Type the value to use for this blank number.";
    } else {
      const option = select.options[select.selectedIndex];
      reason.textContent = option ? option.title : "";
    }
  }

  function fieldRowFor(page, key) {
    return Array.from(root.querySelectorAll("[data-field-row]")).find(
      (row) => row.getAttribute("data-field-page") === String(page)
        && row.getAttribute("data-field-key") === String(key)
    );
  }

  function syncAppliedInputs(applied) {
    (applied || []).forEach((record) => {
      const sourceLabel = record.source === "manual_user" ? "manual entry" : "AI-assisted statistics";
      const title = `Filled via ${record.method_label || record.method} (${sourceLabel})`;
      if (record.kind === "field") {
        const row = fieldRowFor(record.page, record.key);
        const input = row ? row.querySelector("[data-field-input]") : null;
        if (!input) return;
        const value = record.numeric_value !== null && record.numeric_value !== undefined
          ? record.numeric_value
          : record.filled_value;
        input.value = String(value);
        input.title = title;
        if (row) row.classList.add("is-imputed");
        return;
      }
      if (record.kind === "table_cell") {
        const table = Array.from(root.querySelectorAll("[data-table-editor]")).find(
          (node) => node.getAttribute("data-table-page") === String(record.page)
            && node.getAttribute("data-table-id") === String(record.table_id)
        );
        if (!table) return;
        const input = Array.from(table.querySelectorAll("[data-table-cell]")).find(
          (cell) => cell.getAttribute("data-row") === String(record.row)
            && cell.getAttribute("data-column") === String(record.column)
        );
        if (!input) return;
        input.value = record.filled_value;
        input.title = title;
        input.classList.add("is-imputed");
      }
    });
  }

  function renderImputation() {
    if (!imputationPanel || !imputationBody) return;
    const visible = missingGroups.length > 0 || imputations.length > 0;
    imputationPanel.hidden = !visible;
    imputationBody.replaceChildren();
    if (imputationCount) {
      const total = missingGroups.reduce(
        (sum, group) => sum + Number(group.missing_count || 0),
        0
      );
      imputationCount.textContent = total
        ? `${total} blank number${total === 1 ? "" : "s"}`
        : `${imputations.length} filled`;
    }
    if (!visible) return;

    if (missingGroups.length) {
      missingGroups.forEach((group, groupIndex) => {
        const card = element("article", "imputation-group");
        const head = element("div", "imputation-group__head");
        const titles = element("div", "imputation-group__titles");
        titles.appendChild(element(
          "p",
          "eyebrow",
          group.kind === "table_column" ? "Numeric table column" : "Numeric field"
        ));
        titles.appendChild(element("h3", null, group.label));
        const metaParts = [];
        if (group.location) metaParts.push(group.location);
        metaParts.push(`${group.present_count} known`);
        metaParts.push(`${group.missing_count} missing`);
        titles.appendChild(element("p", "imputation-group__meta", metaParts.join(" - ")));
        head.appendChild(titles);

        const stats = element("div", "imputation-stats");
        ["mean", "median", "mode"].forEach((key) => {
          const display = group.stats_display ? group.stats_display[key] : null;
          if (display === null || display === undefined) return;
          const chip = element("span", "imputation-stat");
          chip.appendChild(element("span", "imputation-stat__label", key));
          chip.appendChild(element("span", "imputation-stat__value", String(display)));
          stats.appendChild(chip);
        });
        if (stats.childNodes.length) head.appendChild(stats);
        card.appendChild(head);

        const entriesWrap = element("div", "imputation-entries");
        (group.missing || []).forEach((entry, entryIndex) => {
          const row = element("div", "imputation-entry");
          row.setAttribute("data-imputation-entry", "");
          row.setAttribute("data-group-index", String(groupIndex));
          row.setAttribute("data-entry-index", String(entryIndex));

          const target = element("div", "imputation-entry__target");
          target.appendChild(element("span", "imputation-row-chip", missingTargetLabel(entry)));
          target.appendChild(element(
            "span",
            "imputation-current",
            entry.current ? `"${entry.current}"` : "Blank"
          ));
          row.appendChild(target);

          const select = document.createElement("select");
          select.className = "imputation-select";
          select.setAttribute("data-impute-method", "");
          select.setAttribute(
            "aria-label",
            `Fill method for ${group.label}, ${missingTargetLabel(entry)}`
          );
          const placeholder = document.createElement("option");
          placeholder.value = "";
          placeholder.textContent = "Choose a fill...";
          select.appendChild(placeholder);
          (entry.suggestions || []).forEach((suggestion) => {
            const option = document.createElement("option");
            option.value = suggestion.method;
            option.textContent = `${suggestion.label} - ${suggestion.value}`;
            option.title = suggestion.reason || "";
            select.appendChild(option);
          });
          const manualOption = document.createElement("option");
          manualOption.value = "manual";
          manualOption.textContent = "Manual entry";
          select.appendChild(manualOption);
          row.appendChild(select);

          const manual = document.createElement("input");
          manual.type = "text";
          manual.inputMode = "decimal";
          manual.className = "imputation-manual";
          manual.placeholder = "Enter number";
          manual.disabled = true;
          manual.setAttribute("data-impute-manual", "");
          manual.setAttribute(
            "aria-label",
            `Manual value for ${group.label}, ${missingTargetLabel(entry)}`
          );
          row.appendChild(manual);

          const reason = element("p", "imputation-reason", "");
          reason.setAttribute("data-impute-reason", "");
          row.appendChild(reason);
          entriesWrap.appendChild(row);
        });
        card.appendChild(entriesWrap);

        const canRecommend = (group.missing || []).some((entry) =>
          (entry.suggestions || []).some((suggestion) => suggestion.method === "recommended")
        );
        if (canRecommend) {
          const actions = element("div", "imputation-group__actions");
          const recommend = element(
            "button",
            "btn btn--light btn--small",
            "Use AI recommendation for all"
          );
          recommend.type = "button";
          recommend.setAttribute("data-impute-recommend-all", String(groupIndex));
          actions.appendChild(recommend);
          card.appendChild(actions);
        }
        imputationBody.appendChild(card);
      });

      const actions = element("div", "review-form-actions imputation-actions");
      const applyButton = element("button", "btn btn--dark", "Apply selected fills");
      applyButton.type = "button";
      applyButton.setAttribute("data-apply-imputation", "");
      actions.appendChild(applyButton);
      actions.appendChild(element(
        "span",
        "review-save-note",
        "Filled values are marked with their method and source."
      ));
      imputationBody.appendChild(actions);
    }

    if (imputations.length) {
      const applied = element("div", "imputation-applied");
      applied.appendChild(element("h3", null, "Filled values on this document"));
      const list = element("ul", "imputation-applied__list");
      imputations.forEach((record) => {
        const item = element("li");
        const location = record.location || (record.kind === "field"
          ? `${record.field_label || record.key || "Field"} (page ${record.page})`
          : `Table ${record.table_id} - row ${Number(record.row) + 1} - column ${Number(record.column) + 1}`);
        const before = record.original_value ? `"${record.original_value}"` : "blank";
        const summary = `${location}: ${before} -> ${record.filled_value} (${record.method_label || record.method})`;
        item.appendChild(element("span", "imputation-applied__text", summary));
        const manual = record.source === "manual_user";
        item.appendChild(element(
          "span",
          `imputation-source imputation-source--${manual ? "manual" : "ai"}`,
          manual ? "Manual" : "AI-assisted"
        ));
        if (record.reason) item.title = record.reason;
        list.appendChild(item);
      });
      applied.appendChild(list);
      imputationBody.appendChild(applied);
    }
  }

  async function applyImputation() {
    if (!imputationBody) return;
    const fills = [];
    const rows = Array.from(imputationBody.querySelectorAll("[data-imputation-entry]"));
    for (const row of rows) {
      const select = row.querySelector("[data-impute-method]");
      if (!select || !select.value) continue;
      const group = missingGroups[Number(row.getAttribute("data-group-index"))];
      if (!group) continue;
      const entry = (group.missing || [])[Number(row.getAttribute("data-entry-index"))];
      if (!entry) continue;
      const fill = { method: select.value };
      if (entry.kind === "field") {
        fill.kind = "field";
        fill.page = entry.page;
        fill.key = entry.key;
      } else {
        fill.kind = "table_cell";
        fill.page = entry.page;
        fill.table_id = entry.table_id;
        fill.row = entry.row;
        fill.column = entry.column;
      }
      if (select.value === "manual") {
        const input = row.querySelector("[data-impute-manual]");
        const value = input ? input.value.trim() : "";
        if (!value) {
          showToast("Enter a value for each manual fill or choose another method.", "error");
          if (input) input.focus();
          return;
        }
        fill.value = value;
      }
      fills.push(fill);
    }
    if (!fills.length) {
      showToast("Choose at least one missing value to fill.", "error");
      return;
    }
    try {
      const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/imputation`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ fills })
      });
      const payload = await readJson(response);
      if (!response.ok) {
        showToast(payload.error || "The selected values could not be filled.", "error");
        return;
      }
      const applied = payload.applied || [];
      applyPayload(payload);
      syncAppliedInputs(applied);
      showToast(`${applied.length} missing value${applied.length === 1 ? "" : "s"} filled.`);
    } catch (error) {
      showToast(error.message || "The selected values could not be filled.", "error");
    }
  }

  function applyIssueHighlights() {
    const errorKeys = new Set(
      (issues || [])
        .filter((item) => item.severity === "error" && item.field_key)
        .map((item) => item.field_key)
    );
    const onlyIssues = Boolean(issuesFilter && issuesFilter.checked);
    root.querySelectorAll("[data-field-row]").forEach((row) => {
      const key = row.getAttribute("data-field-key") || "";
      const hasError = errorKeys.has(key);
      row.classList.toggle("is-validation-error", hasError);
      const isIssue = row.classList.contains("is-low-confidence") || hasError;
      row.hidden = onlyIssues && !isIssue;
    });
  }

  function applyPayload(payload) {
    suggestion = payload.suggestion || null;
    if (typeof payload.version === "number") {
      recordVersion = payload.version;
    }
    if (payload.schema) {
      schema = payload.schema;
      schemaStatus = "approved";
    } else if (!schema) {
      if (suggestion && suggestion.schema) {
        schema = clone(suggestion.schema);
        schemaStatus = "suggested";
      } else {
        schema = fallbackSchema();
        schemaStatus = "none";
      }
    }
    availableFields = payload.available_fields || [];
    availableTables = payload.available_tables || [];
    if (schemaStatus === "suggested" && suggestion && suggestion.schema) {
      const suggestedPreview = payload.suggested_preview || {};
      records = suggestedPreview.records || [];
      issues = suggestedPreview.issues || [];
      reportSummary = suggestedPreview.summary || null;
    } else if (payload.schema) {
      records = payload.records || [];
      issues = payload.issues || [];
      reportSummary = payload.summary || null;
    } else {
      records = [];
      issues = [];
      reportSummary = null;
    }
    missingGroups = payload.missing_values || [];
    imputations = payload.imputations || [];
    renderSchemaStatus();
    renderSchema();
    renderSummary();
    renderImputation();
    renderPreview();
    applyIssueHighlights();
    updateSimpleState();
  }

  async function readJson(response) {
    try {
      return await response.json();
    } catch (error) {
      return { error: "The server returned an invalid response." };
    }
  }

  async function refreshValidation(showErrors) {
    try {
      const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/validate`, {
        headers: { Accept: "application/json" },
        cache: "no-store"
      });
      const payload = await readJson(response);
      if (!response.ok) throw new Error(payload.error || "Could not load the schema.");
      applyPayload(payload);
      if (schemaStatus === "approved") {
        setNote("Approved schema loaded.");
      } else if (schemaStatus === "suggested") {
        setNote("Suggestion loaded · not approved.");
      } else {
        setNote("No schema approved yet.");
      }
    } catch (error) {
      if (editor) {
        editor.replaceChildren(element("p", "muted", error.message || "Could not load the review data."));
      }
      if (showErrors) showToast(error.message || "Could not load the review data.", "error");
    }
  }

  async function saveSchema(options) {
    const silent = options && options.silent;
    if (!schema) {
      showToast("Add a sheet before saving the schema.", "error");
      return false;
    }
    try {
      const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/schema`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ schema })
      });
      const payload = await readJson(response);
      if (!response.ok) {
        showToast(payload.error || "The schema could not be saved.", "error");
        if (payload.details) showToast(payload.details, "error");
        return false;
      }
      applyPayload(payload);
      setNote("Schema approved and preview refreshed.");
      if (!silent) showToast("Schema approved and preview refreshed.");
      return true;
    } catch (error) {
      showToast(error.message || "The schema could not be saved.", "error");
      return false;
    }
  }

  function collectEdits() {
    const fields = [];
    root.querySelectorAll("[data-field-row]").forEach((row) => {
      const input = row.querySelector("[data-field-input]");
      if (!input) return;
      fields.push({
        page: Number(row.getAttribute("data-field-page")),
        key: row.getAttribute("data-field-key"),
        value: input.value
      });
    });

    const cells = [];
    root.querySelectorAll("[data-table-editor]").forEach((table) => {
      table.querySelectorAll("[data-table-cell]").forEach((input) => {
        cells.push({
          page: Number(table.getAttribute("data-table-page")),
          table_id: table.getAttribute("data-table-id"),
          row: Number(input.getAttribute("data-row")),
          column: Number(input.getAttribute("data-column")),
          text: input.value
        });
      });
    });
    return { fields, cells, version: recordVersion };
  }

  async function saveRecords(options) {
    const silent = options && options.silent;
    window.clearTimeout(autosaveTimer);
    const edits = collectEdits();
    if (!edits.fields.length && !edits.cells.length) {
      if (!silent) showToast("There are no extracted values to save.");
      return true;
    }
    if (saveNote) saveNote.textContent = "Saving…";
    setAutosaveState("Saving…");
    try {
      const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/records`, {
        method: "PUT",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(edits)
      });
      const payload = await readJson(response);
      if (!response.ok) {
        if (!silent) showToast(payload.error || "Corrections could not be saved.", "error");
        if (saveNote) saveNote.textContent = "Corrections were not saved.";
        setAutosaveState("Failed, retrying");
        return false;
      }
      unsavedEdits = false;
      applyPayload(payload);
      if (saveNote) saveNote.textContent = "Corrections saved on this device.";
      setAutosaveState("Saved");
      if (!silent) showToast("Corrections saved.");
      return true;
    } catch (error) {
      if (saveNote) saveNote.textContent = "Corrections were not saved.";
      setAutosaveState("Failed, retrying");
      if (!silent) showToast(error.message || "Corrections could not be saved.", "error");
      return false;
    }
  }

  function scheduleAutosave() {
    unsavedEdits = true;
    setAutosaveState("Saving…");
    window.clearTimeout(autosaveTimer);
    autosaveTimer = window.setTimeout(async () => {
      const ok = await saveRecords({ silent: true });
      if (!ok) {
        autosaveTimer = window.setTimeout(() => saveRecords({ silent: true }), 2500);
      }
    }, 800);
  }

  window.addEventListener("beforeunload", (event) => {
    if (unsavedEdits) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  async function exportWorkbook() {
    if (!schema) {
      showToast("Approve a schema before exporting.", "error");
      return;
    }
    if (schemaStatus !== "approved" || dirty) {
      showToast("Save & approve the schema before exporting.", "error");
      return;
    }
    showToast("Preparing the workbook…");
    window.location.assign(`/api/jobs/${encodeURIComponent(jobId)}/export.xlsx`);
  }

  async function approveAndExport() {
    if (exporting) return;
    if (!schema) {
      showToast("Add a sheet before exporting.", "error");
      return;
    }
    exporting = true;
    updateSimpleState();
    try {
      if (schemaStatus !== "approved" || dirty) {
        const approved = await saveSchema({ silent: true });
        if (!approved) return;
        showToast("Schema approved. Your download is starting…");
      } else {
        showToast("Preparing the workbook…");
      }
      window.location.assign(`/api/jobs/${encodeURIComponent(jobId)}/export.xlsx`);
    } finally {
      exporting = false;
      window.setTimeout(updateSimpleState, 900);
    }
  }

  async function refreshTemplates() {
    if (!templateSelect) return;
    try {
      const response = await apiFetch("/api/templates", {
        headers: { Accept: "application/json" },
        cache: "no-store"
      });
      const payload = await readJson(response);
      if (!response.ok) return;

      let matches = new Map();
      try {
        const matchResponse = await apiFetch(
          `/api/jobs/${encodeURIComponent(jobId)}/templates/match`,
          { headers: { Accept: "application/json" }, cache: "no-store" }
        );
        if (matchResponse.ok) {
          const matchPayload = await readJson(matchResponse);
          matches = new Map(
            (matchPayload.matches || []).map((match) => [match.template_id, match])
          );
        }
      } catch (error) {
        /* Matching is optional. */
      }

      const list = payload.templates || [];
      templates = new Map(list.map((template) => [template.id, template]));
      const ordered = [...list].sort((left, right) => {
        const leftMatch = matches.get(left.id);
        const rightMatch = matches.get(right.id);
        if (leftMatch && rightMatch) return rightMatch.score - leftMatch.score;
        if (leftMatch) return -1;
        if (rightMatch) return 1;
        return left.name.localeCompare(right.name);
      });

      templateSelect.replaceChildren();
      const emptyOption = document.createElement("option");
      emptyOption.value = "";
      emptyOption.textContent = matches.size ? "Load suggested template…" : "Load template…";
      templateSelect.appendChild(emptyOption);
      ordered.forEach((template) => {
        const option = document.createElement("option");
        option.value = template.id;
        option.textContent = matches.has(template.id)
          ? `${template.name} · suggested`
          : template.name;
        templateSelect.appendChild(option);
      });

      if (templateHint) {
        if (matches.size) {
          templateHint.hidden = false;
          templateHint.textContent = `${matches.size} saved template${matches.size === 1 ? "" : "s"} match this document's fields and tables.`;
        } else {
          templateHint.hidden = true;
          templateHint.textContent = "";
        }
      }
    } catch (error) {
      /* Templates are optional on this page. */
    }
  }

  async function loadTemplate() {
    if (!templateSelect) return;
    const template = templates.get(templateSelect.value);
    if (!template) {
      showToast("Choose a saved template first.");
      return;
    }
    schema = clone(template.schema);
    markDirty();
    renderSchema();
    renderPreview();
    const saved = await saveSchema({ silent: true });
    if (saved) showToast(`Loaded the “${template.name}” template.`);
  }

  async function saveAsTemplate() {
    if (!schema) {
      showToast("Save a schema before creating a template.", "error");
      return;
    }
    const name = window.prompt("Template name", `${root.querySelector(".detail-title")?.textContent || "Schema"} schema`);
    if (name === null) return;
    if (!name.trim()) {
      showToast("Template name is required.", "error");
      return;
    }
    const approved = await saveSchema({ silent: true });
    if (!approved) return;
    try {
      const response = await apiFetch("/api/templates", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ name: name.trim(), schema })
      });
      const payload = await readJson(response);
      if (!response.ok) {
        showToast(payload.error || "The template could not be saved.", "error");
        return;
      }
      await refreshTemplates();
      showToast("Template saved from the approved schema.");
    } catch (error) {
      showToast(error.message || "The template could not be saved.", "error");
    }
  }

  function setPath(target, path, value) {
    const parts = path.split(".");
    let node = target;
    for (let index = 0; index < parts.length - 1; index += 1) {
      const part = parts[index];
      if (node[part] === undefined || node[part] === null) {
        node[part] = {};
      }
      node = node[part];
    }
    node[parts[parts.length - 1]] = value;
  }

  function handleBinding(event) {
    const target = event.target.closest("[data-bind]");
    if (!target || !editor.contains(target)) return;
    const sheetIndex = Number(target.getAttribute("data-sheet-index"));
    const columnIndex = target.hasAttribute("data-column-index")
      ? Number(target.getAttribute("data-column-index"))
      : null;
    const sheet = schema && schema.sheets ? schema.sheets[sheetIndex] : null;
    if (!sheet) return;
    const column = columnIndex === null ? null : sheet.columns[columnIndex];
    if (!column && columnIndex !== null) return;

    const value = target.type === "checkbox" ? target.checked : target.value;
    const path = target.getAttribute("data-bind");
    const holder = column || sheet;
    setPath(holder, path, value);

    if (path === "source.kind" && column) {
      column.source = sourceFor(value);
      markDirty();
      renderSchema();
      return;
    }
    if (path === "source.table_id" && column) {
      const table = availableTables.find((item) => item.table_id === value);
      column.source.header = table && table.headers.length ? table.headers[0] : "";
      markDirty();
      renderSchema();
      return;
    }
    if (path === "name" && !String(value).trim()) {
      target.classList.add("is-invalid");
    } else {
      target.classList.remove("is-invalid");
    }
    markDirty();
  }

  function handleAction(event) {
    const button = event.target.closest("[data-action]");
    if (!button || !editor.contains(button)) return;
    const action = button.getAttribute("data-action");
    const sheetIndex = Number(button.getAttribute("data-sheet-index"));
    const columnIndex = button.hasAttribute("data-column-index")
      ? Number(button.getAttribute("data-column-index"))
      : null;
    if (!schema || !schema.sheets[sheetIndex]) return;
    const sheet = schema.sheets[sheetIndex];

    if (action === "add-column") {
      const usedKeys = new Set(sheet.columns.map((column) => column.key));
      const usedHeaders = new Set(sheet.columns.map((column) => column.header.trim().toLowerCase()));
      sheet.columns.push(newColumn(usedKeys, usedHeaders, "blank"));
    } else if (action === "delete-column" && columnIndex !== null && sheet.columns.length > 1) {
      sheet.columns.splice(columnIndex, 1);
    } else if (action === "move-column-up" && columnIndex !== null && columnIndex > 0) {
      [sheet.columns[columnIndex - 1], sheet.columns[columnIndex]] = [sheet.columns[columnIndex], sheet.columns[columnIndex - 1]];
    } else if (action === "move-column-down" && columnIndex !== null && columnIndex < sheet.columns.length - 1) {
      [sheet.columns[columnIndex + 1], sheet.columns[columnIndex]] = [sheet.columns[columnIndex], sheet.columns[columnIndex + 1]];
    } else if (action === "delete-sheet" && schema.sheets.length > 1) {
      schema.sheets.splice(sheetIndex, 1);
    } else {
      return;
    }
    markDirty();
    renderSchema();
  }

  function addSheet() {
    if (!schema) schema = fallbackSchema();
    const usedNames = new Set(schema.sheets.map((sheet) => sheet.name.trim().toLowerCase()));
    let name = `Sheet ${schema.sheets.length + 1}`;
    let counter = 2;
    while (usedNames.has(name.toLowerCase())) {
      name = `Sheet ${schema.sheets.length + counter}`;
      counter += 1;
    }
    schema.sheets.push({
      name,
      record_mode: "document",
      columns: [
        ...systemColumns(),
        newColumn(new Set(["source_file", "source_page"]), new Set(["source file", "source page"]), "blank")
      ]
    });
    markDirty();
    renderSchema();
  }

  // Bounding box highlighting & zoom for the two-pane review layout
  const pagePanels = Array.from(root.querySelectorAll("[data-review-page-panel]"));
  const pageButtons = Array.from(root.querySelectorAll("[data-review-page-select]"));

  function applyZoom() {
    if (zoomLabel) zoomLabel.textContent = `${Math.round(zoomLevel * 100)}%`;
    root.querySelectorAll("[data-review-canvas]").forEach((canvas) => {
      canvas.style.transform = zoomLevel === 1 ? "" : `scale(${zoomLevel})`;
      canvas.style.transformOrigin = "top left";
    });
  }

  function selectPage(number) {
    const key = String(number);
    pagePanels.forEach((panel) => {
      panel.classList.toggle("is-active", panel.getAttribute("data-review-page-panel") === key);
    });
    pageButtons.forEach((button) => {
      const active = button.getAttribute("data-review-page-select") === key;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    });
    pagePanels.forEach((panel) => {
      const highlight = panel.querySelector("[data-review-highlight]");
      if (highlight) highlight.hidden = true;
    });
  }

  function drawHighlight(pageNumber, bbox) {
    const panel = root.querySelector(`[data-review-page-panel="${pageNumber}"]`);
    if (!panel) return;
    const canvas = panel.querySelector("[data-review-canvas]");
    const image = panel.querySelector("[data-review-page-image]");
    const highlight = panel.querySelector("[data-review-highlight]");
    if (!canvas || !image || !highlight || !bbox) return;

    const apply = () => {
      const canvasRect = canvas.getBoundingClientRect();
      const imageRect = image.getBoundingClientRect();
      const pageWidth = Number(canvas.getAttribute("data-page-width")) || image.naturalWidth || 1;
      const pageHeight = Number(canvas.getAttribute("data-page-height")) || image.naturalHeight || 1;
      const scaleX = (imageRect.width / zoomLevel) / pageWidth;
      const scaleY = (imageRect.height / zoomLevel) / pageHeight;
      highlight.style.left = `${(imageRect.left - canvasRect.left) / zoomLevel + bbox[0] * scaleX}px`;
      highlight.style.top = `${(imageRect.top - canvasRect.top) / zoomLevel + bbox[1] * scaleY}px`;
      highlight.style.width = `${Math.max(2, (bbox[2] - bbox[0]) * scaleX)}px`;
      highlight.style.height = `${Math.max(2, (bbox[3] - bbox[1]) * scaleY)}px`;
      highlight.hidden = false;
      highlight.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "smooth" });
    };

    if (image.complete && image.naturalWidth) {
      window.requestAnimationFrame(apply);
    } else {
      image.addEventListener("load", () => window.requestAnimationFrame(apply), { once: true });
    }
  }

  function issueRows() {
    return Array.from(root.querySelectorAll("[data-field-row]")).filter(
      (row) => row.classList.contains("is-low-confidence") || row.classList.contains("is-validation-error")
    );
  }

  function jumpToIssue(delta) {
    const list = issueRows();
    if (!list.length) {
      showToast("No low-confidence or error fields.");
      return;
    }
    currentIssueIndex = (currentIssueIndex + delta + list.length) % list.length;
    const row = list[currentIssueIndex];
    const input = row.querySelector("[data-field-input]");
    if (input) {
      input.focus();
      row.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  // Clicking a field input highlights its bbox on the page image
  root.addEventListener("focusin", (event) => {
    const row = event.target.closest("[data-field-row]");
    if (!row) return;
    const pageNumber = row.getAttribute("data-field-page");
    const rawBbox = row.getAttribute("data-source-bbox");
    if (!pageNumber || !rawBbox) return;
    const bbox = rawBbox.split(",").map((part) => Number(part));
    if (bbox.length === 4 && bbox.every((value) => Number.isFinite(value))) {
      selectPage(pageNumber);
      drawHighlight(pageNumber, bbox);
    }
  });

  // Clicking on the page image finds the field whose bbox contains the click and focuses it
  root.addEventListener("click", (event) => {
    const canvas = event.target.closest("[data-review-canvas]");
    if (canvas && !event.target.closest("button")) {
      const image = canvas.querySelector("[data-review-page-image]");
      if (image) {
        const imageRect = image.getBoundingClientRect();
        const pageNumber = canvas.getAttribute("data-page-number");
        const pageWidth = Number(canvas.getAttribute("data-page-width")) || image.naturalWidth || 1;
        const pageHeight = Number(canvas.getAttribute("data-page-height")) || image.naturalHeight || 1;
        const docX = ((event.clientX - imageRect.left) / imageRect.width) * pageWidth;
        const docY = ((event.clientY - imageRect.top) / imageRect.height) * pageHeight;
        const match = Array.from(root.querySelectorAll(`[data-field-row][data-field-page="${pageNumber}"]`)).find((row) => {
          const bbox = (row.getAttribute("data-source-bbox") || "").split(",").map(Number);
          return bbox.length === 4 && docX >= bbox[0] && docX <= bbox[2] && docY >= bbox[1] && docY <= bbox[3];
        });
        if (match) {
          const input = match.querySelector("[data-field-input]");
          if (input) {
            input.focus();
            match.scrollIntoView({ block: "center", behavior: "smooth" });
          }
          return;
        }
      }
    }

    const sourceButton = event.target.closest("[data-show-source], [data-preview-source]");
    if (sourceButton) {
      const pageNumber = sourceButton.getAttribute("data-source-page");
      const bbox = (sourceButton.getAttribute("data-source-bbox") || "")
        .split(",")
        .map((part) => Number(part));
      if (bbox.length === 4 && bbox.every((value) => Number.isFinite(value))) {
        selectPage(pageNumber);
        drawHighlight(pageNumber, bbox);
      }
      return;
    }
    if (event.target.closest("[data-zoom-in]")) {
      zoomLevel = Math.min(2.5, Number((zoomLevel + 0.25).toFixed(2)));
      applyZoom();
      return;
    }
    if (event.target.closest("[data-zoom-out]")) {
      zoomLevel = Math.max(0.5, Number((zoomLevel - 0.25).toFixed(2)));
      applyZoom();
      return;
    }
    if (event.target.closest("[data-zoom-reset]")) {
      zoomLevel = 1;
      applyZoom();
      return;
    }
    if (event.target.closest("[data-next-issue]")) {
      jumpToIssue(1);
      return;
    }
    if (event.target.closest("[data-prev-issue]")) {
      jumpToIssue(-1);
      return;
    }
    if (event.target.closest("[data-open-shortcuts]") && shortcutsDialog) {
      if (typeof shortcutsDialog.showModal === "function") shortcutsDialog.showModal();
      else shortcutsDialog.setAttribute("open", "");
      return;
    }
    if (event.target.closest("[data-close-shortcuts]") && shortcutsDialog) {
      if (shortcutsDialog.open) shortcutsDialog.close();
      else shortcutsDialog.removeAttribute("open");
      return;
    }
    if (event.target.closest("[data-save-records]")) {
      const form = event.target.closest("form");
      if (!form) saveRecords();
      return;
    }
    if (event.target.closest("[data-approve-export]")) {
      approveAndExport();
      return;
    }
    if (event.target.closest("[data-toggle-advanced]")) {
      toggleAdvanced();
      return;
    }
    if (event.target.closest("[data-save-schema]")) {
      saveSchema();
      return;
    }
    if (event.target.closest("[data-export-workbook]")) {
      exportWorkbook();
      return;
    }
    if (event.target.closest("[data-load-template]")) {
      loadTemplate();
      return;
    }
    if (event.target.closest("[data-save-template]")) {
      saveAsTemplate();
      return;
    }
    if (event.target.closest("[data-add-sheet]")) {
      addSheet();
    }
  });

  if (issuesFilter) {
    issuesFilter.addEventListener("change", applyIssueHighlights);
  }

  root.addEventListener("input", (event) => {
    const fieldInput = event.target.closest("[data-field-input]");
    const tableCell = event.target.closest("[data-table-cell]");
    if (fieldInput) {
      const row = fieldInput.closest("[data-field-row]");
      if (row) {
        row.classList.remove("is-low-confidence", "is-validation-error");
      }
      scheduleAutosave();
    } else if (tableCell) {
      scheduleAutosave();
    }
  });

  document.addEventListener("keydown", (event) => {
    const activeTag = document.activeElement ? document.activeElement.tagName : "";
    const inInput = activeTag === "INPUT" || activeTag === "TEXTAREA" || activeTag === "SELECT";
    if (event.key === "Escape" && inInput) {
      document.activeElement.blur();
      return;
    }
    if (event.key === "Enter" && inInput && document.activeElement.hasAttribute("data-field-input")) {
      event.preventDefault();
      const row = document.activeElement.closest("[data-field-row]");
      if (row) row.classList.remove("is-low-confidence", "is-validation-error");
      jumpToIssue(1);
      return;
    }
    if (inInput) return;
    if (event.key === "j" || event.key === "J") {
      event.preventDefault();
      jumpToIssue(1);
    } else if (event.key === "k" || event.key === "K") {
      event.preventDefault();
      jumpToIssue(-1);
    } else if (event.key === "?" && shortcutsDialog) {
      event.preventDefault();
      if (typeof shortcutsDialog.showModal === "function") shortcutsDialog.showModal();
      else shortcutsDialog.setAttribute("open", "");
    }
  });

  pageButtons.forEach((button) => {
    button.addEventListener("click", () => selectPage(button.getAttribute("data-review-page-select")));
  });

  document.querySelectorAll("[data-field-editor]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      saveRecords();
    });
  });

  if (imputationBody) {
    imputationBody.addEventListener("change", (event) => {
      const select = event.target.closest("[data-impute-method]");
      if (!select) return;
      const row = select.closest("[data-imputation-entry]");
      const manual = row ? row.querySelector("[data-impute-manual]") : null;
      if (manual) {
        manual.disabled = select.value !== "manual";
        if (!manual.disabled) manual.focus();
      }
      updateImputationReason(select);
    });
    imputationBody.addEventListener("input", (event) => {
      const input = event.target.closest("[data-impute-manual]");
      if (!input) return;
      const row = input.closest("[data-imputation-entry]");
      const select = row ? row.querySelector("[data-impute-method]") : null;
      if (select) updateImputationReason(select);
    });
    imputationBody.addEventListener("click", (event) => {
      const recommend = event.target.closest("[data-impute-recommend-all]");
      if (recommend) {
        const groupIndex = recommend.getAttribute("data-impute-recommend-all");
        const group = missingGroups[Number(groupIndex)];
        if (!group) return;
        Array.from(
          imputationBody.querySelectorAll(
            `[data-imputation-entry][data-group-index="${groupIndex}"]`
          )
        ).forEach((row) => {
          const select = row.querySelector("[data-impute-method]");
          if (!select) return;
          const hasRecommended = Array.from(select.options).some(
            (option) => option.value === "recommended"
          );
          if (!hasRecommended) return;
          select.value = "recommended";
          const manual = row.querySelector("[data-impute-manual]");
          if (manual) manual.disabled = true;
          updateImputationReason(select);
        });
        return;
      }
      if (event.target.closest("[data-apply-imputation]")) {
        applyImputation();
      }
    });
  }

  if (editor) {
    editor.addEventListener("input", handleBinding);
    editor.addEventListener("change", handleBinding);
    editor.addEventListener("click", handleAction);
  }

  selectPage(1);
  refreshTemplates();
  refreshValidation(true);
})();