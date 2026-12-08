(() => {
  "use strict";

  const dialog = document.getElementById("template-dialog");
  const form = document.querySelector("[data-template-form]");
  if (!dialog || !form) return;

  const apiFetch = window.DocuSheet && window.DocuSheet.apiFetch
    ? window.DocuSheet.apiFetch
    : (url, options) => fetch(url, options);
  const showToast = window.DocuSheet && window.DocuSheet.showToast
    ? window.DocuSheet.showToast
    : (message) => window.console.log(message);

  function openDialog() {
    if (!dialog.open) {
      if (typeof dialog.showModal === "function") {
        dialog.showModal();
      } else {
        dialog.setAttribute("open", "");
      }
    }
    window.setTimeout(() => {
      const first = form.querySelector('input[name="name"]');
      if (first) first.focus();
    }, 30);
  }

  function closeDialog() {
    if (dialog.open) dialog.close();
    else dialog.removeAttribute("open");
  }

  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-new-template]")) {
      event.preventDefault();
      openDialog();
      return;
    }
    if (event.target.closest("[data-close-template-dialog]")) {
      event.preventDefault();
      closeDialog();
    }
  });

  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) closeDialog();
  });

  function slug(value, fallback) {
    const cleaned = String(value || "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 64);
    return cleaned || fallback;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const name = String(data.get("name") || "").trim();
    const sheetName = String(data.get("sheet_name") || "").trim();
    const header = String(data.get("header") || "").trim();
    const type = String(data.get("type") || "text");
    if (!name || !sheetName || !header) {
      showToast("Template name, sheet name and column header are required.", "error");
      return;
    }

    let key = slug(header, "column_1");
    if (["source_file", "source_page"].includes(key)) key = "column_1";

    const schema = {
      version: "1.0",
      sheets: [{
        name: sheetName,
        record_mode: "document",
        columns: [
          {
            key: "source_file",
            header: "Source File",
            type: "text",
            source: { kind: "blank" },
            required: false
          },
          {
            key: "source_page",
            header: "Source Page",
            type: "integer",
            source: { kind: "blank" },
            required: false
          },
          {
            key,
            header,
            type,
            source: { kind: "blank" },
            required: false
          }
        ]
      }]
    };

    const submit = form.querySelector('button[type="submit"]');
    if (submit) submit.disabled = true;
    try {
      const response = await apiFetch("/api/templates", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ name, schema })
      });
      let payload = {};
      try {
        payload = await response.json();
      } catch (error) {
        payload = {};
      }
      if (!response.ok) {
        showToast(payload.error || "The template could not be saved.", "error");
        return;
      }
      showToast("Template saved.");
      window.location.reload();
    } catch (error) {
      showToast(error.message || "The template could not be saved.", "error");
    } finally {
      if (submit) submit.disabled = false;
    }
  });

  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-delete-template]");
    if (!button) return;
    event.preventDefault();
    const templateId = button.getAttribute("data-delete-template");
    const name = button.getAttribute("data-template-name") || "this template";
    if (!window.confirm(`Delete “${name}”? Documents already using it keep their saved schema.`)) {
      return;
    }
    try {
      const response = await apiFetch(`/api/templates/${encodeURIComponent(templateId)}`, {
        method: "DELETE",
        headers: { Accept: "application/json" }
      });
      let payload = {};
      try {
        payload = await response.json();
      } catch (error) {
        payload = {};
      }
      if (!response.ok) {
        showToast(payload.error || "The template could not be deleted.", "error");
        return;
      }
      const card = button.closest(".template-card");
      if (card) card.remove();
      showToast("Template deleted.");
      if (!document.querySelector(".template-card")) window.location.reload();
    } catch (error) {
      showToast(error.message || "The template could not be deleted.", "error");
    }
  });
})();
