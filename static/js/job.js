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
        }
        setText("job-percent", String(Math.max(0, Math.min(100, Number(data.progress) || 0))));
        setText("job-stage", data.stage || "Working locally");
        setText(
          "job-pages",
          data.pages ? `${data.pages} page${data.pages === 1 ? "" : "s"}` : "Preparing pages"
        );

        if (data.status === "queued") {
          if (title) title.textContent = "Waiting for the worker";
          if (copy) copy.textContent = "The local worker will start as soon as the current document is finished.";
        } else if (data.status === "processing") {
          if (title) title.textContent = "Reading your document";
          if (copy) copy.textContent = "Pages are being straightened, cleaned and read locally. You can leave this tab open.";
        }

        if (data.status === "review" || data.status === "failed" || data.status === "exported") {
          window.location.reload();
          return;
        }
      } catch (error) {
        setText("job-stage", "Waiting for the local server…");
      }
      timer = window.setTimeout(poll, 1400);
    }

    window.setTimeout(poll, 500);
    window.addEventListener("beforeunload", () => window.clearTimeout(timer));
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
