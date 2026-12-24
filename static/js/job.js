(() => {
  "use strict";

  const root = document.querySelector("[data-job-page]");
  if (!root) return;

  const jobId = root.getAttribute("data-job-id");
  const initialStatus = root.getAttribute("data-job-status");
  const isLive = initialStatus === "queued" || initialStatus === "processing";

  function setText(id, value) {
    const element = document.getElementById(id);
    if (element) element.textContent = value;
  }

  if (isLive && jobId) {
    const progress = document.getElementById("job-progress");
    const ringValue = document.querySelector(".processing-ring__value");
    const title = document.getElementById("job-progress-title");
    const copy = document.getElementById("job-progress-copy");
    let timer = 0;

    async function poll() {
      try {
        const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
          headers: { Accept: "application/json" },
          cache: "no-store"
        });
        if (!response.ok) throw new Error("Status request failed.");
        const data = await response.json();

        if (progress) {
          const value = Math.max(0, Math.min(100, Number(data.progress) || 0));
          progress.value = value;
          progress.textContent = `${value}%`;
          if (ringValue) {
            ringValue.setAttribute("stroke-dashoffset", String(100 - value));
          }
        }
        setText("job-percent", String(Math.max(0, Math.min(100, Number(data.progress) || 0))));
        setText("job-stage", data.stage || "Working…");
        setText(
          "job-pages",
          data.pages ? `${data.pages} page${data.pages === 1 ? "" : "s"}` : "Preparing pages"
        );

        if (data.status === "queued") {
          if (title) title.textContent = "Waiting for the worker";
          if (copy) {
            copy.textContent =
              data.processing_mode === "online"
                ? "The upload is queued for the connected service. If the service fails, you will be asked before switching to the built-in reader."
                : "Processing will start as soon as the current document is finished.";
          }
        } else if (data.status === "processing") {
          if (title) title.textContent = "Reading your document";
          if (copy) {
            copy.textContent =
              data.processing_mode === "online"
                ? "The connected service is processing the upload. You can leave this tab open."
                : "Pages are being straightened, cleaned and read. You can leave this tab open.";
          }
        }

        if (data.status === "review" || data.status === "ready" || data.status === "failed" || data.status === "exported" || data.status === "expired") {
          window.location.reload();
          return;
        }
      } catch (error) {
        setText("job-stage", "Waiting for the server…");
      }
      timer = window.setTimeout(poll, 1400);
    }

    window.setTimeout(poll, 500);
    window.addEventListener("beforeunload", () => window.clearTimeout(timer));
  }

  const fallbackButton = root.querySelector("[data-fallback-job]");
  if (fallbackButton) {
    fallbackButton.addEventListener("click", async () => {
      const jobIdValue = fallbackButton.getAttribute("data-fallback-job") || jobId;
      if (!jobIdValue) return;
      const confirmed = window.confirm(
        "Process this stored upload here? Nothing will be uploaded. The service result was not produced."
      );
      if (!confirmed) return;

      fallbackButton.disabled = true;
      fallbackButton.innerHTML =
        '<svg class="icon icon--spin" aria-hidden="true"><use href="#i-loader"></use></svg>Starting processing…';
      try {
        const response = await window.DocuSheet.apiFetch(
          `/api/jobs/${encodeURIComponent(jobIdValue)}/fallback`,
          {
            method: "POST",
            headers: { Accept: "application/json" }
          }
        );
        if (!response.ok) {
          let data = {};
          try {
            data = await response.json();
          } catch (error) {
            data = {};
          }
          throw new Error(data.error || "The fallback could not start.");
        }
        window.DocuSheet?.showToast("Fallback started.");
        window.location.reload();
      } catch (error) {
        window.DocuSheet?.showToast(
          error.message || "The fallback could not start.",
          "error"
        );
        fallbackButton.disabled = false;
        fallbackButton.innerHTML =
          '<svg class="icon" aria-hidden="true"><use href="#i-refresh"></use></svg>Process here instead';
      }
    });
  }

  const retryButton = root.querySelector("[data-retry-job]");
  if (retryButton) {
    retryButton.addEventListener("click", async () => {
      const jobIdValue = retryButton.getAttribute("data-retry-job") || jobId;
      if (!jobIdValue) return;
      const confirmed = window.confirm(
        "Retry this document? The stored upload will be processed again."
      );
      if (!confirmed) return;

      retryButton.disabled = true;
      const originalLabel = retryButton.innerHTML;
      retryButton.innerHTML =
        '<svg class="icon icon--spin" aria-hidden="true"><use href="#i-loader"></use></svg>Starting…';
      try {
        const response = await window.DocuSheet.apiFetch(
          `/api/jobs/${encodeURIComponent(jobIdValue)}/retry`,
          {
            method: "POST",
            headers: { Accept: "application/json" }
          }
        );
        if (!response.ok) {
          let data = {};
          try {
            data = await response.json();
          } catch (error) {
            data = {};
          }
          throw new Error(data.error || "The retry could not start.");
        }
        window.DocuSheet?.showToast("Retry started.");
        window.location.reload();
      } catch (error) {
        window.DocuSheet?.showToast(
          error.message || "The retry could not start.",
          "error"
        );
        retryButton.disabled = false;
        retryButton.innerHTML = originalLabel;
      }
    });
  }

  const pageButtons = Array.from(document.querySelectorAll("[data-page-select]"));
  const pagePanels = Array.from(document.querySelectorAll("[data-page-panel]"));
  const textButtons = Array.from(document.querySelectorAll("[data-text-select]"));
  const textPanels = Array.from(document.querySelectorAll("[data-text-panel]"));

  function selectPage(number) {
    pagePanels.forEach((panel) => {
      panel.classList.toggle("is-active", panel.getAttribute("data-page-panel") === number);
    });
    pageButtons.forEach((button) => {
      const active = button.getAttribute("data-page-select") === number;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  function selectTextPage(number) {
    textPanels.forEach((panel) => {
      panel.classList.toggle("is-active", panel.getAttribute("data-text-panel") === number);
    });
    textButtons.forEach((button) => {
      const active = button.getAttribute("data-text-select") === number;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  pageButtons.forEach((button) => {
    button.addEventListener("click", () => {
      selectPage(button.getAttribute("data-page-select"));
    });
  });

  textButtons.forEach((button) => {
    button.addEventListener("click", () => {
      selectTextPage(button.getAttribute("data-text-select"));
    });
  });
})();
