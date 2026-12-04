(() => {
  "use strict";

  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

  function icon(id) {
    return `<svg class="icon" aria-hidden="true"><use href="#i-${id}"></use></svg>`;
  }

  async function apiFetch(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = new Headers(options.headers || {});
    if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
      headers.set("X-CSRF-Token", csrfToken);
    }
    return fetch(url, { ...options, headers });
  }

  function showToast(message, tone = "default") {
    const region = document.getElementById("toast-region");
    if (!region) return;

    const toast = document.createElement("div");
    toast.className = `toast${tone === "error" ? " toast--error" : ""}`;
    toast.innerHTML = `${icon(tone === "error" ? "alert" : "sparkle")}<span></span><button class="toast__close" type="button" aria-label="Dismiss">${icon("x")}</button>`;
    toast.querySelector("span").textContent = message;
    toast.querySelector(".toast__close").addEventListener("click", () => toast.remove());
    region.appendChild(toast);
    window.setTimeout(() => toast.remove(), 5000);
  }

  const dialog = document.getElementById("health-dialog");
  const healthContent = document.getElementById("health-content");

  function healthRow(check) {
    const row = document.createElement("div");
    row.className = "health-row";

    const dot = document.createElement("span");
    dot.className = `health-row__dot health-row__dot--${check.status || "error"}`;
    dot.setAttribute("aria-hidden", "true");

    const copy = document.createElement("div");
    const label = document.createElement("strong");
    label.textContent = check.label || check.key || "Check";
    const detail = document.createElement("p");
    detail.textContent = check.detail || "";
    copy.append(label, detail);
    row.append(dot, copy);
    return row;
  }

  async function runHealthCheck() {
    if (!healthContent) return;
    healthContent.replaceChildren();
    const loading = document.createElement("p");
    loading.className = "muted";
    loading.textContent = "Checking local setup…";
    healthContent.appendChild(loading);

    try {
      const response = await apiFetch("/api/health", { headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error("Health check failed.");
      const data = await response.json();

      healthContent.replaceChildren();
      const summary = document.createElement("p");
      summary.className = `health-summary health-summary--${data.status || "error"}`;
      const labels = {
        ok: "All checks passed. Local document processing is ready.",
        attention: "Core checks passed. OCR needs attention before scanned documents can be processed.",
        error: "One or more required checks failed."
      };
      summary.textContent = labels[data.status] || "Health check complete.";

      const list = document.createElement("div");
      list.className = "health-list";
      (data.checks || []).forEach((check) => list.appendChild(healthRow(check)));
      healthContent.append(summary, list);

      if (data.status === "ok") {
        showToast("All local checks passed.");
      }
    } catch (error) {
      healthContent.replaceChildren();
      const failed = document.createElement("p");
      failed.className = "health-summary health-summary--error";
      failed.textContent = "Could not run the health check. The local server did not answer.";
      healthContent.appendChild(failed);
      showToast("Health check failed.", "error");
    }
  }

  function openHealthDialog() {
    if (!dialog) {
      showToast("Health dialog is unavailable.", "error");
      return;
    }
    if (!dialog.open) {
      if (typeof dialog.showModal === "function") {
        dialog.showModal();
      } else {
        dialog.setAttribute("open", "");
      }
    }
    runHealthCheck();
  }

  document.addEventListener("click", (event) => {
    const toastTrigger = event.target.closest("[data-toast]");
    if (toastTrigger) {
      event.preventDefault();
      showToast(toastTrigger.getAttribute("data-toast") || "This action arrives in a later phase.");
      return;
    }

    const healthTrigger = event.target.closest("[data-health-check]");
    if (healthTrigger) {
      event.preventDefault();
      openHealthDialog();
      return;
    }

    const closeTrigger = event.target.closest("[data-close-dialog]");
    if (closeTrigger && dialog) {
      dialog.close();
    }
  });

  if (dialog) {
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
  }

  window.DocuSheet = { apiFetch, showToast, csrfToken };
})();
