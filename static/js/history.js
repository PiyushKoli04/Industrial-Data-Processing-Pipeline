(() => {
  "use strict";

  const list = document.getElementById("history-list");
  if (!list) return;

  const api = window.DocuSheet;
  const apiFetch = api?.apiFetch || window.fetch.bind(window);
  const showToast =
    api?.showToast ||
    ((message) => {
      window.alert(message);
    });

  const filtersForm = document.querySelector(".history-filters");
  if (filtersForm) {
    filtersForm.addEventListener("submit", () => {
      filtersForm.setAttribute("aria-busy", "true");
      const submit = filtersForm.querySelector('button[type="submit"]');
      if (submit) {
        submit.disabled = true;
        submit.textContent = "Loading…";
      }
    });
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function updateRename(row, jobId, label, fileName) {
    const title = row.querySelector(`[data-job-title="${CSS.escape(jobId)}"]`);
    const displayName = label || fileName;
    if (title) {
      const link = title.querySelector("a");
      if (link) {
        link.textContent = displayName;
      } else {
        title.textContent = displayName;
      }
    }

    let fileLine = row.querySelector(`[data-job-file="${CSS.escape(jobId)}"]`);
    if (label && label !== fileName) {
      if (!fileLine) {
        fileLine = document.createElement("p");
        fileLine.className = "history-row__file";
        fileLine.setAttribute("data-job-file", jobId);
        const copy = title?.parentElement || row;
        if (title && title.nextSibling) {
          copy.insertBefore(fileLine, title.nextSibling);
        } else {
          copy.appendChild(fileLine);
        }
      }
      fileLine.textContent = fileName;
    } else if (fileLine) {
      fileLine.remove();
    }

    const deleteButton = row.querySelector("[data-delete-job]");
    if (deleteButton) {
      deleteButton.setAttribute("data-job-name", displayName);
    }
  }

  list.addEventListener("submit", async (event) => {
    const form = event.target.closest("[data-rename-job]");
    if (!form) return;
    event.preventDefault();

    const jobId = form.getAttribute("data-rename-job");
    const row = form.closest("[data-history-row]");
    if (!jobId || !row) return;
    const input = form.querySelector('input[name="label"]');
    const button = form.querySelector('button[type="submit"]');
    if (!input || !button) return;

    const label = input.value.trim();
    const original = button.textContent;
    button.disabled = true;
    button.textContent = "Saving…";
    form.setAttribute("aria-busy", "true");

    try {
      const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/label`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ label }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.error || "Could not rename the document.");
      }
      const savedLabel = data.label || "";
      const fileName = data.file_name || row.getAttribute("data-file-name") || "";
      input.value = savedLabel;
      updateRename(row, jobId, savedLabel, fileName);
      showToast(savedLabel ? "Document renamed." : "Label cleared.");
    } catch (error) {
      showToast(error.message || "Could not rename the document.", "error");
    } finally {
      button.disabled = false;
      button.textContent = original;
      form.removeAttribute("aria-busy");
    }
  });

  list.addEventListener("click", async (event) => {
    const deleteButton = event.target.closest("[data-delete-job]");
    if (!deleteButton) return;
    const jobId = deleteButton.getAttribute("data-delete-job");
    const row = deleteButton.closest("[data-history-row]");
    if (!jobId || !row) return;
    const name = deleteButton.getAttribute("data-job-name") || "this document";
    const hasFiles = deleteButton.getAttribute("data-has-files") !== "false";
    const message = hasFiles
      ? `Delete “${name}”? The document's stored files and exports will be removed. This cannot be undone.`
      : `Delete “${name}” from your history? This cannot be undone.`;
    if (!window.confirm(message)) return;

    const original = deleteButton.innerHTML;
    deleteButton.disabled = true;
    deleteButton.setAttribute("aria-busy", "true");
    deleteButton.textContent = "Deleting…";
    row.classList.add("is-busy");

    try {
      const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
        method: "DELETE",
        headers: { Accept: "application/json" },
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.error || "Could not delete the document.");
      }
      row.remove();
      showToast("Document deleted.");
      const remaining = list.querySelectorAll("[data-history-row]").length;
      if (remaining === 0) {
        // Keep counts, pagination and the empty state accurate.
        window.location.reload();
      }
    } catch (error) {
      deleteButton.disabled = false;
      deleteButton.removeAttribute("aria-busy");
      deleteButton.innerHTML = original;
      row.classList.remove("is-busy");
      showToast(error.message || "Could not delete the document.", "error");
    }
  });

  list.addEventListener("click", (event) => {
    const link = event.target.closest("[data-reexport-job]");
    if (!link) return;
    showToast("Preparing your workbook…");
  });
})();
