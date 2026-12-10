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
  const modeCard = document.getElementById("mode-card");
  const modeTitle = document.getElementById("mode-title");
  const modeCopy = document.getElementById("mode-copy");
  const modeBadge = document.getElementById("mode-badge");
  const modeStatus = document.getElementById("mode-status");
  const modeButtons = Array.from(document.querySelectorAll("[data-mode-choice]"));
  const remoteHealthButton = document.querySelector("[data-remote-health]");
  const remoteHealthResult = document.getElementById("remote-health-result");
  const remoteConfigured =
    modeCard?.getAttribute("data-remote-configured") === "true";

  function restoreModeButtons() {
    modeButtons.forEach((option) => {
      option.disabled =
        option.getAttribute("data-mode-choice") === "online" && !remoteConfigured;
    });
  }

  async function changeProcessingMode(button) {
    const mode = button.getAttribute("data-mode-choice");
    if (!mode || button.disabled) return;
    if (button.getAttribute("aria-pressed") === "true") return;

    modeButtons.forEach((option) => {
      option.disabled = true;
    });
    if (modeStatus) modeStatus.textContent = `Switching to ${mode} mode…`;

    try {
      const response = await apiFetch("/api/settings/mode", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json"
        },
        body: JSON.stringify({ mode })
      });
      let data = {};
      try {
        data = await response.json();
      } catch (error) {
        data = {};
      }
      if (!response.ok) {
        throw new Error(data.error || "Could not change the processing mode.");
      }

      const online = mode === "online";
      if (modeTitle) modeTitle.textContent = online ? "Online" : "Offline";
      if (modeCopy) {
        modeCopy.textContent = online
          ? "Files are sent to the online service only after you tick the consent box on each upload. Results use the same DocumentResult v1 contract as offline mode."
          : "Documents are processed on this computer. Nothing is uploaded. Switch to online mode only if a remote service is configured and you are ready to consent to each upload.";
      }
      if (modeBadge) {
        modeBadge.innerHTML = `<span class="status-dot" aria-hidden="true"></span> ${online ? "Online · consent required" : "Offline by default"}`;
      }
      modeButtons.forEach((option) => {
        const active = option.getAttribute("data-mode-choice") === mode;
        option.classList.toggle("is-active", active);
        option.setAttribute("aria-pressed", active ? "true" : "false");
      });
      restoreModeButtons();
      if (modeCard) modeCard.setAttribute("data-processing-mode", mode);
      if (modeStatus) modeStatus.textContent = `Saved. ${online ? "Each upload now asks for consent." : "No documents will be uploaded."}`;
      showToast(online ? "Online mode enabled. Consent is required for every upload." : "Offline mode enabled.");
      window.setTimeout(() => window.location.reload(), 700);
    } catch (error) {
      restoreModeButtons();
      if (modeStatus) modeStatus.textContent = error.message || "Could not change the processing mode.";
      showToast(error.message || "Could not change the processing mode.", "error");
    }
  }

  async function testRemoteHealth() {
    if (!remoteHealthButton || !remoteHealthResult) return;
    remoteHealthResult.textContent = "Testing the online service…";
    remoteHealthResult.className = "remote-health";
    remoteHealthButton.disabled = true;
    try {
      const response = await apiFetch("/api/remote/health", {
        headers: { Accept: "application/json" }
      });
      let data = {};
      try {
        data = await response.json();
      } catch (error) {
        data = {};
      }
      if (!response.ok) {
        throw new Error(data.error || "The online service check failed.");
      }
      const latency =
        data.latency_ms !== null && data.latency_ms !== undefined
          ? ` (${data.latency_ms} ms)`
          : "";
      remoteHealthResult.className = `remote-health ${data.ok ? "remote-health--ok" : "remote-health--error"}`;
      const version = data.version ? ` · service ${data.version}` : "";
      remoteHealthResult.textContent = `${data.detail || "No detail"}${latency}${version}`;
      showToast(
        data.ok ? "Online service is reachable." : "Online service is not ready.",
        data.ok ? "default" : "error"
      );
    } catch (error) {
      remoteHealthResult.className = "remote-health remote-health--error";
      remoteHealthResult.textContent = error.message || "The online service check failed.";
      showToast("Online service check failed.", "error");
    } finally {
      remoteHealthButton.disabled = false;
    }
  }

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
        ok: `All checks passed. ${data.mode === "online" ? "Online document processing is ready." : "Local document processing is ready."}`,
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

    const modeTrigger = event.target.closest("[data-mode-choice]");
    if (modeTrigger) {
      event.preventDefault();
      changeProcessingMode(modeTrigger);
      return;
    }

    const remoteTrigger = event.target.closest("[data-remote-health]");
    if (remoteTrigger) {
      event.preventDefault();
      testRemoteHealth();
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
