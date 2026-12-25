(() => {
  "use strict";

  const grid = document.getElementById("documents-grid");
  if (!grid) return;

  const searchInput = document.getElementById("document-search");
  const searchClear = document.getElementById("search-clear");
  const dayButtons = Array.from(document.querySelectorAll(".day-pill[data-date]"));
  const count = document.getElementById("documents-count");
  const countLabel = document.getElementById("documents-count-label");
  const loading = document.getElementById("documents-loading");
  const empty = document.getElementById("documents-empty");
  const emptyTitle = document.getElementById("documents-empty-title");
  const emptyCopy = document.getElementById("documents-empty-copy");
  const errorPanel = document.getElementById("documents-error");
  const section = document.getElementById("documents");
  const clearFilters = Array.from(document.querySelectorAll("[data-clear-filters]"));
  const retry = document.querySelector("[data-retry-jobs]");
  const chooseButton = document.getElementById("choose-files");
  const fileInput = document.getElementById("file-input");
  const fileSelection = document.getElementById("file-selection");
  const uploadNote = document.getElementById("upload-note");
  const uploadCard = document.querySelector(".upload-card");
  const startUpload = document.getElementById("start-upload");
  const uploadCount = document.getElementById("upload-count");
  const clearFiles = document.getElementById("clear-files");
  const maxMb = Number(uploadCard?.getAttribute("data-max-mb") || 50);
  const remoteMaxMb = Number(
    uploadCard?.getAttribute("data-remote-max-mb") || maxMb
  );
  const mode = uploadCard?.getAttribute("data-processing-mode") || "offline";
  const isOnline = mode === "online";
  const effectiveMaxMb = isOnline
    ? Math.max(1, Math.min(maxMb, remoteMaxMb || maxMb))
    : maxMb;
  const maxBytes = effectiveMaxMb * 1024 * 1024;
  const MAX_FILES = 10;
  let selectedFiles = [];
  let pollActive = true;

  function defaultUploadNote() {
    if (isOnline) {
      return `PDF, JPG, PNG, TIF or TIFF · up to ${effectiveMaxMb} MB per file · sent to the connected service for processing.`;
    }
    return `PDF, JPG, PNG, TIF or TIFF · up to ${effectiveMaxMb} MB per file · processed inside the app.`;
  }

  const STATUS = {
    queued: { label: "Queued", tone: "lilac", icon: "clock" },
    processing: { label: "Processing", tone: "blue", icon: "loader" },
    review: { label: "Needs review", tone: "orange", icon: "alert" },
    exported: { label: "Exported", tone: "mint", icon: "check" },
    failed: { label: "Failed", tone: "rose", icon: "x" },
    expired: { label: "Expired", tone: "slate", icon: "archive" }
  };

  // Status filter state
  let statusFilter = "";

  // Batch selection state
  let batchSelected = new Set();

  // Polling timer
  let pollTimer = null;

  const state = { date: "", search: "" };
  let requestController = null;
  let debounceTimer = 0;
  let requestNumber = 0;

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function icon(id, extraClass = "") {
    return `<svg class="icon${extraClass ? ` ${extraClass}` : ""}" aria-hidden="true"><use href="#i-${id}"></use></svg>`;
  }

  function setBusy(isBusy) {
    section.setAttribute("aria-busy", isBusy ? "true" : "false");
    grid.hidden = isBusy;
    loading.hidden = !isBusy;
  }

  function footMarkup(job) {
    if (job.status === "processing") {
      const progress = Math.max(0, Math.min(100, Number(job.progress) || 0));
      return `<progress class="progress" value="${progress}" max="100">${progress}%</progress><span class="job-hint">${progress}%</span>`;
    }
    if (job.status === "review") {
      return `<span class="job-hint">View text</span>${icon("arrow-right")}`;
    }
    if (job.status === "ready") {
      return `<span class="job-hint job-hint--ready">Ready for download</span>${icon("download")}`;
    }
    if (job.status === "exported") {
      return `<span class="job-hint">Workbook ready</span>${icon("download")}`;
    }
    if (job.status === "failed") {
      return `<span class="job-hint job-hint--error">${escapeHtml(job.error || "Processing failed")}</span>`;
    }
    if (job.status === "expired") {
      return '<span class="job-hint">Files removed after retention</span>';
    }
    return `<span class="job-hint">Waiting in queue</span>${icon("clock")}`;
  }

  function cardMarkup(job) {
    const meta = STATUS[job.status] || { label: job.status_label || job.status, tone: "slate", icon: "file" };
    const pageLabel = Number(job.pages) === 1 ? "page" : "pages";
    const spinning = job.status === "processing" ? " icon--spin" : "";
    const href = escapeHtml(job.href || `/jobs/${job.id}`);
    const fileName = escapeHtml(job.file_name);
    const progressFoot = footMarkup(job);
    const typeChip = job.document_type_label
      ? `<span class="job-type-chip status-chip status-chip--${escapeHtml(job.document_type_tone || "slate")}" title="Detected document type">
          ${icon(job.document_type_icon || "file")}
          ${escapeHtml(job.document_type_label)}${job.document_type_confidence_pct != null ? ` · ${escapeHtml(String(job.document_type_confidence_pct))}%` : ""}
        </span>`
      : "";
    const jobId = job.id || "";
    const isSelected = batchSelected.has(jobId) ? "checked" : "";
    const batchHtml = `<input type="checkbox" name="select-job" value="${escapeHtml(jobId)}" ${isSelected} data-job-id="${escapeHtml(jobId)}" class="select-job-hidden">`;

    return `
      <article class="job-card job-card--${escapeHtml(meta.tone)}" data-job-id="${escapeHtml(job.id)}">
        <a class="job-card__link" href="${href}" aria-label="Open ${fileName}"></a>
        <div class="job-card__top">
          <span class="status-chip status-chip--${escapeHtml(meta.tone)}">
            ${icon(meta.icon, spinning.trim())}
            ${escapeHtml(meta.label)}
          </span>
          <span class="file-type">${escapeHtml(job.mode_label || "Standard")} · ${escapeHtml((job.file_ext || "").toUpperCase())}</span>
        </div>
        <div class="job-card__body">
          <span class="file-mark" aria-hidden="true">${icon("file")}</span>
          <div class="job-card__copy">
            <h3>${fileName}</h3>
            <p>${Number(job.pages)} ${pageLabel} <span aria-hidden="true">·</span> ${escapeHtml(job.confidence_label || "No score")}</p>
            ${typeChip}
          </div>
        </div>
        <div class="job-card__foot">${batchHtml}${progressFoot}</div>
      </article>
    `;
  }
  function updateCount(total) {
    count.textContent = String(total);
    countLabel.textContent = total === 1 ? "document" : "documents";
  }

  function showEmpty(isEmpty) {
    empty.hidden = !isEmpty;
    const clearButton = empty.querySelector("[data-clear-filters]");
    const filtered = Boolean(state.date || state.search);
    if (clearButton) clearButton.hidden = !filtered;
    if (isEmpty) {
      if (state.search) {
        emptyTitle.textContent = "No matching documents";
        emptyCopy.textContent = "Try a shorter search, clear the day filter, or show all documents.";
      } else if (state.date) {
        emptyTitle.textContent = "Nothing uploaded this day";
        emptyCopy.textContent = "Choose another day or show all documents.";
      } else {
        emptyTitle.textContent = "No documents yet";
        emptyCopy.textContent = "Upload a PDF or image to start extracting text.";
      }
    }
  }

  function setActiveDay(iso) {
    state.date = iso;
    dayButtons.forEach((button) => {
      const isActive = button.getAttribute("data-date") === iso;
      button.classList.toggle("is-active", isActive);
      button.setAttribute("aria-pressed", isActive ? "true" : "false");
    });
  }

  dayButtons.forEach((button) => {
    button.addEventListener("click", () => {
      const nextDate = button.getAttribute("data-date") || "";
      setActiveDay(nextDate);
      refreshJobs();
    });
  });

  function applySearch() {
    if (!searchInput) return;
    const value = (searchInput.value || "").trim();
    state.search = value;
    if (searchClear) searchClear.hidden = value.length === 0;
    refreshJobs();
  }

  if (searchInput) {
    searchInput.addEventListener("input", () => {
      if (searchClear) searchClear.hidden = (searchInput.value || "").trim().length === 0;
      window.clearTimeout(debounceTimer);
      debounceTimer = window.setTimeout(applySearch, 240);
    });

    searchInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        window.clearTimeout(debounceTimer);
        applySearch();
      }
    });
  }

  if (searchClear) {
    searchClear.addEventListener("click", () => {
      if (searchInput) searchInput.value = "";
      searchClear.hidden = true;
      state.search = "";
      if (searchInput) searchInput.focus();
      refreshJobs();
    });
  }

  clearFilters.forEach((button) => {
    button.addEventListener("click", () => {
      if (searchInput) searchInput.value = "";
      if (searchClear) searchClear.hidden = true;
      state.search = "";
      setActiveDay("");
      refreshJobs();
    });
  });

  if (retry) retry.addEventListener("click", refreshJobs);

  // Status filter buttons
  const statusPills = Array.from(document.querySelectorAll(".status-pill"));
  statusPills.forEach((pill) => {
    pill.addEventListener("click", () => {
      statusPills.forEach((p) => p.classList.remove("is-active"));
      pill.classList.add("is-active");
      statusFilter = pill.getAttribute("data-status") || "";
      refreshJobs();
    });
  });

  // Filename search (grid filter input)
  const docSearch = document.getElementById("doc-search-grid");
  const docSearchClear = document.getElementById("doc-search-clear");
  if (docSearch) {
    docSearch.addEventListener("input", () => {
      if (docSearchClear) docSearchClear.hidden = (docSearch.value || "").trim().length === 0;
      if (searchInput && searchInput.value !== docSearch.value) {
        searchInput.value = docSearch.value;
        if (searchClear) searchClear.hidden = (searchInput.value || "").trim().length === 0;
      }
      state.search = docSearch.value.trim();
      window.clearTimeout(debounceTimer);
      debounceTimer = window.setTimeout(() => refreshJobs(), 240);
    });
    if (docSearchClear) {
      docSearchClear.addEventListener("click", () => {
        docSearch.value = "";
        docSearchClear.hidden = true;
        if (searchInput) searchInput.value = "";
        if (searchClear) searchClear.hidden = true;
        state.search = "";
        refreshJobs();
      });
    }
    docSearch.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        window.clearTimeout(debounceTimer);
        state.search = docSearch.value.trim();
        refreshJobs();
      }
    });
  }

  // Batch selection: checkbox per job
  function updateBatchActionBar() {
    const hasSelection = batchSelected.size > 0;
    if (document.getElementById("batch-action-bar")) {
      const bar = document.getElementById("batch-action-bar");
      bar.hidden = !hasSelection;
      if (hasSelection) {
        bar.querySelectorAll("[data-action]").forEach((btn) => btn.hidden = false);
      }
    }
    if (selectAll) {
      selectAll.checked = batchSelected.size === Array.from(grid.querySelectorAll(".job-card")).length;
      selectAll.hidden = !hasSelection;
    }
  }

  // Polling logic: poll every 1.5s only while any job is processing; stop polling when none are
  function startPolling() {
    // Check if any job is processing
    function checkAndPoll() {
      fetch("/api/jobs", { headers: { Accept: "application/json" } })
        .then((response) => response.json())
        .then((data) => {
          const hasProcessing = (data.jobs || []).some(
            (j) => j.status === "processing" || j.status === "review"
          );
          if (pollActive && hasProcessing) {
            pollTimer = setTimeout(checkAndPoll, 1500);
            refreshJobs();
          } else if (pollActive && !hasProcessing) {
            pollActive = false;
            if (pollTimer) {
              clearTimeout(pollTimer);
              pollTimer = null;
            }
          }
        })
        .catch(() => {
          if (pollActive) {
            pollTimer = setTimeout(checkAndPoll, 3000);
          }
        });
    }
    if (!pollTimer) {
      checkAndPoll();
    }
  }

  function stopPolling() {
    pollActive = false;
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  // Batch select-all
  const selectAll = document.getElementById("select-all") || document.querySelector('input[name="select-all"]');
  if (selectAll) {
    selectAll.addEventListener("change", (event) => {
      const isChecked = event.target.checked;
      const jobCards = Array.from(grid.querySelectorAll(".job-card"));
      if (isChecked) {
        jobCards.forEach((card) => batchSelected.add(card.getAttribute("data-job-id")));
      } else {
        batchSelected.clear();
      }
      updateBatchActionBar();
      refreshJobs();
    });
  }

  // Batch action buttons
  const batchActionBar = document.getElementById("batch-action-bar");
  if (batchActionBar) {
    const exportBatchBtn = batchActionBar.querySelector('[data-action="export-batch"]');
    const mergeBatchBtn = batchActionBar.querySelector('[data-action="merge-batch"]');
    const deleteBatchBtn = batchActionBar.querySelector('[data-action="delete-batch"]');

    if (exportBatchBtn) {
      exportBatchBtn.addEventListener("click", () => {
        const jobIds = Array.from(batchSelected);
        if (jobIds.length === 0) return;
        window.DocuSheet?.apiFetch("/api/jobs/export-batch", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ job_ids: jobIds })
        }).then((response) => {
          if (!response.ok) {
            return response.json().then((data) => { showToast(data.error || "Export failed.", "error"); });
          }
          return response.json();
        }).then((data) => {
          showToast(`Exported ${data?.job_ids?.length || 0} job(s).`);
        });
      });
    }

    if (mergeBatchBtn) {
      mergeBatchBtn.addEventListener("click", () => {
        const jobIds = Array.from(batchSelected);
        if (jobIds.length === 0) return;
        window.DocuSheet?.apiFetch("/api/jobs/merge-export", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ job_ids: jobIds })
        }).then((response) => {
          if (!response.ok) {
            return response.json().then((data) => { showToast(data.error || "Merge export failed.", "error"); });
          }
          return response.json();
        }).then((data) => {
          showToast(`Merged ${data?.job_ids?.length || 0} job(s).`);
        });
      });
    }

    if (deleteBatchBtn) {
      deleteBatchBtn.addEventListener("click", () => {
        const jobIds = Array.from(batchSelected);
        if (jobIds.length === 0) return;
        if (!confirm(`Delete ${jobIds.length} selected job(s)?`)) return;
        window.DocuSheet?.apiFetch("/api/jobs/delete-batch", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ job_ids: jobIds })
        }).then((response) => {
          if (!response.ok) {
            return response.json().then((data) => { showToast(data.error || "Delete failed.", "error"); });
          }
          return response.json();
        }).then((data) => {
          showToast(`Deleted ${data?.deleted || 0} job(s).`);
          refreshJobs();
        });
      });
    }
  }

  function updateJobCardBatchState(card) {
    const jobId = card.getAttribute("data-job-id");
    const checkbox = card.querySelector('input[name="select-job"]');
    if (!checkbox) return;
    if (checkbox.checked) {
      batchSelected.add(jobId);
    } else {
      batchSelected.delete(jobId);
    }
    updateBatchActionBar();
  }

  // Add batch checkbox to each job card in the grid
  function addBatchCheckboxes() {
    const jobCards = Array.from(grid.querySelectorAll(".job-card"));
    jobCards.forEach((card) => {
      const existing = card.querySelector('input[name="select-job"]');
      if (existing) return;
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.name = "select-job";
      checkbox.value = card.getAttribute("data-job-id") || "";
      checkbox.dataset.jobId = card.getAttribute("data-job-id") || "";
      checkbox.addEventListener("change", () => updateJobCardBatchState(card));
      card.querySelector(".job-card__foot").appendChild(checkbox);
    });
  }

  addBatchCheckboxes();

  async function refreshJobs() {
    requestNumber += 1;
    const current = requestNumber;
    if (requestController) requestController.abort();
    requestController = new AbortController();

    errorPanel.hidden = true;
    empty.hidden = true;
    setBusy(true);

    const params = new URLSearchParams();
    if (state.date) params.set("date", state.date);
    if (state.search) params.set("search", state.search);
    if (statusFilter) params.set("status", statusFilter);
    const query = params.toString();

    try {
      const response = await fetch(`/api/jobs${query ? `?${query}` : ""}`, {
        headers: { Accept: "application/json" },
        signal: requestController.signal
      });
      if (!response.ok) throw new Error("Could not load documents.");
      const data = await response.json();
      if (current !== requestNumber) return;

      const jobsList = data.jobs || [];
      updateCount(data.count || 0);

      // Update status counts
      const statusCounts = { "": jobsList.length, processing: 0, review: 0, ready: 0, failed: 0 };
      jobsList.forEach((j) => {
        if (j.status in statusCounts) statusCounts[j.status] += 1;
      });
      statusPills.forEach((pill) => {
        const countEl = pill.querySelector(".status-count");
        if (countEl) {
          countEl.textContent = statusCounts[pill.getAttribute("data-status") || ""] || 0;
        }
      });

      grid.innerHTML = jobsList.map(cardMarkup).join("");
      addBatchCheckboxes();
      setBusy(false);
      showEmpty(jobsList.length === 0);
      updateBatchActionBar();
    } catch (error) {
      if (error.name === "AbortError") return;
      if (current !== requestNumber) return;
      setBusy(false);
      grid.hidden = true;
      empty.hidden = true;
      errorPanel.hidden = false;
      updateCount(0);
    }
  }

  function formatBytes(bytes) {
    if (!bytes) return "0 KB";
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function renderSelectedFiles() {
    fileSelection.replaceChildren();
    selectedFiles.forEach((file, index) => {
      const item = document.createElement("li");
      const label = document.createElement("span");
      label.textContent = `${file.name} · ${formatBytes(file.size)}`;

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "btn btn--plain remove-file";
      removeBtn.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-x"></use></svg>';
      removeBtn.title = `Remove ${file.name}`;
      removeBtn.addEventListener("click", () => {
        selectedFiles.splice(index, 1);
        renderSelectedFiles();
        if (selectedFiles.length === 0) {
          uploadNote.textContent = defaultUploadNote();
        }
      });

      item.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-file"></use></svg>';
      item.appendChild(label);
      item.appendChild(removeBtn);
      fileSelection.appendChild(item);
    });

    const count = selectedFiles.length;
    if (startUpload) {
      startUpload.hidden = count === 0;
      startUpload.disabled = count === 0;
      startUpload.title = "";
    }
    if (clearFiles) clearFiles.hidden = count === 0;
    if (uploadCount) {
      uploadCount.textContent = `Upload ${count} file${count === 1 ? "" : "s"}`;
    }
  }

  function showSelectedFiles(files) {
    const allowed = new Set(["pdf", "jpg", "jpeg", "png", "tif", "tiff"]);
    const accepted = [];
    const rejected = [];

    Array.from(files).forEach((file) => {
      const extension = (file.name.split(".").pop() || "").toLowerCase();
      if (!allowed.has(extension)) {
        rejected.push({ name: file.name, reason: "unsupported type" });
        return;
      }
      if (file.size > maxBytes) {
        rejected.push({ name: file.name, reason: `over ${effectiveMaxMb} MB` });
        return;
      }
      if (file.size === 0) {
        rejected.push({ name: file.name, reason: "empty file" });
        return;
      }
      // Prevent duplicates by name + size
      const isDuplicate = selectedFiles.some(
        (existing) => existing.name === file.name && existing.size === file.size
      );
      if (isDuplicate) {
        rejected.push({ name: file.name, reason: "already selected" });
        return;
      }
      // Also prevent duplicates within the current batch being added
      const isDuplicateInBatch = accepted.some(
        (existing) => existing.name === file.name && existing.size === file.size
      );
      if (isDuplicateInBatch) {
        rejected.push({ name: file.name, reason: "already selected" });
        return;
      }
      // Enforce max 10 files across the entire selection
      if (selectedFiles.length + accepted.length >= MAX_FILES) {
        rejected.push({ name: file.name, reason: `limit is ${MAX_FILES} files` });
        return;
      }
      accepted.push(file);
    });

    // Add new files to the existing selection instead of replacing
    selectedFiles = [...selectedFiles, ...accepted];
    renderSelectedFiles();

    // Reset the file input so the same file can be selected again
    if (fileInput) fileInput.value = "";

    if (accepted.length) {
      let message = `${accepted.length} file${accepted.length === 1 ? "" : "s"} added.`;
      if (rejected.length) message += ` ${rejected.length} skipped.`;
      uploadNote.textContent = message;
    } else if (rejected.length) {
      uploadNote.textContent = `No files added. ${rejected[0].name} was skipped: ${rejected[0].reason}.`;
    } else if (selectedFiles.length === 0) {
      uploadNote.textContent = defaultUploadNote();
    }

    if (rejected.length) {
      const detail = rejected
        .slice(0, 2)
        .map((item) => `${item.name}: ${item.reason}`)
        .join("; ");
      window.DocuSheet?.showToast(`Some files were skipped. ${detail}`, "error");
    }
  }

  function clearSelection() {
    selectedFiles = [];
    if (fileInput) fileInput.value = "";
    renderSelectedFiles();
    uploadNote.textContent = defaultUploadNote();
  }

  async function uploadSelectedFiles() {
    if (!selectedFiles.length) return;
    if (startUpload) {
      startUpload.disabled = true;
      startUpload.innerHTML = '<svg class="icon icon--spin" aria-hidden="true"><use href="#i-loader"></use></svg><span>Uploading…</span>';
    }
    if (chooseButton) chooseButton.disabled = true;
    uploadNote.textContent = `Uploading ${selectedFiles.length} file${selectedFiles.length === 1 ? "" : "s"} and creating jobs…`;

    const body = new FormData();
    selectedFiles.forEach((file) => body.append("files", file, file.name));

    try {
      const response = await window.DocuSheet.apiFetch("/api/documents", {
        method: "POST",
        body
      });
      let data = {};
      try {
        data = await response.json();
      } catch (error) {
        data = {};
      }

      const jobs = Array.isArray(data.jobs) ? data.jobs : [];
      const errors = Array.isArray(data.errors) ? data.errors : [];
      if (!response.ok || jobs.length === 0) {
        const first = errors[0]?.error || data.error || "The files could not be queued.";
        throw new Error(first);
      }

      window.DocuSheet.showToast(
        `Queued ${jobs.length} document${jobs.length === 1 ? "" : "s"} for ${isOnline ? "connected" : "standard"} processing.`
      );
      if (errors.length) {
        window.DocuSheet.showToast(
          `${errors.length} file${errors.length === 1 ? "" : "s"} could not be queued.`,
          "error"
        );
      }
      window.setTimeout(() => {
        window.location.href = "/";
      }, 450);
    } catch (error) {
      uploadNote.textContent = error.message || "The upload failed. Try again.";
      window.DocuSheet?.showToast(error.message || "The upload failed.", "error");
      if (selectedFiles.length) {
        if (startUpload) {
          startUpload.disabled = false;
          startUpload.innerHTML = `<svg class="icon" aria-hidden="true"><use href="#i-arrow-right"></use></svg><span>Upload ${selectedFiles.length} file${selectedFiles.length === 1 ? "" : "s"}</span>`;
        }
      }
      if (chooseButton) chooseButton.disabled = false;
    }
  }

  if (chooseButton && fileInput) {
    chooseButton.addEventListener("click", () => fileInput.click());
  }

  if (fileInput) {
    fileInput.addEventListener("change", () => showSelectedFiles(fileInput.files));
  }

  if (startUpload) startUpload.addEventListener("click", uploadSelectedFiles);
  if (clearFiles) clearFiles.addEventListener("click", clearSelection);

  if (uploadCard) {
    ["dragenter", "dragover"].forEach((eventName) => {
      uploadCard.addEventListener(eventName, (event) => {
        event.preventDefault();
        uploadCard.classList.add("is-dragging");
      });
    });
    ["dragleave", "drop"].forEach((eventName) => {
      uploadCard.addEventListener(eventName, (event) => {
        event.preventDefault();
        uploadCard.classList.remove("is-dragging");
      });
    });
    uploadCard.addEventListener("drop", (event) => {
      if (event.dataTransfer?.files?.length) showSelectedFiles(event.dataTransfer.files);
    });
  }
})();
