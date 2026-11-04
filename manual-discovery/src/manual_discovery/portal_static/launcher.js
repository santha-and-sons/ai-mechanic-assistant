"use strict";

(() => {
  const byId = (id) => document.getElementById(id);
  const activeStatuses = new Set(["queued", "running", "stopping"]);
  const state = {
    mode: "single", config: null, configError: "", configDue: 0,
    jobs: [], activeJobId: null, queueLoaded: false, queueError: "",
    submitting: false, stopping: null, pendingRequest: null,
    jobsVersion: 0, pollBusy: false, queueSignature: "", budgetEdited: false,
  };
  const node = (tag, value, className) => {
    const element = document.createElement(tag);
    if (value !== undefined && value !== null) element.textContent = String(value);
    if (className) element.className = className;
    return element;
  };
  const label = (value) => String(value || "unknown").replaceAll("_", " ");
  const vehicleName = (request = {}) => [request.year, request.make, request.model, request.market].filter(Boolean).join(" ") || "Vehicle";
  const maxVehicles = () => Math.min(10, Math.max(1, Number(state.config?.limits?.max_vehicles) || 10));
  const hasActiveJob = () => Boolean(state.activeJobId) || state.jobs.some((job) => activeStatuses.has(job.status));
  const batchLines = () => byId("batch-vehicles").value.split(/\r?\n/).map((line, index) => ({ text: line.trim(), number: index + 1 })).filter((line) => line.text);
  const runAvailable = (key) => Boolean(key) && [...byId("run-select").options].some((option) => option.value === key);

  function showError(id, message) {
    byId(id).textContent = message || "";
    byId(id).hidden = !message;
  }

  function updateControls() {
    const active = hasActiveJob();
    const ready = state.config?.can_start && state.config?.csrf_token && state.queueLoaded && !state.queueError;
    byId("start-search").disabled = !ready || active || state.submitting || !byId("confirm-paid").checked;
    byId("start-search").textContent = state.submitting ? "Starting…" : state.mode === "batch" ? "Start live batch" : "Start live search";
    byId("load-demo").disabled = !Array.isArray(state.config?.demo_vehicles) || !state.config.demo_vehicles.length;
    let message = state.configError || "Checking local configuration…";
    if (state.config) {
      if (!state.config.can_start) message = state.config.configuration_error || "Live search is not configured on this server.";
      else if (state.submitting) message = "Submitting search request…";
      else if (active) message = "A job is active. Stop it or wait for it to finish before starting another.";
      else if (!state.queueLoaded || state.queueError) message = "Waiting for the saved queue before starting a new job.";
      else message = state.config.model ? `Ready · ${state.config.model}` : "Ready to start when you confirm credit use.";
    }
    byId("launcher-state").textContent = message;
  }

  function updateBudgetSummary() {
    const count = state.mode === "batch" ? batchLines().length : 1;
    const minutes = Number(byId("search-minutes").value);
    const searches = Number(byId("search-limit").value);
    const valid = Number.isInteger(minutes) && minutes >= 1 && minutes <= 30 && Number.isInteger(searches) && searches >= 1 && searches <= 60;
    byId("budget-summary").textContent = valid
      ? `${count} vehicle${count === 1 ? "" : "s"}${state.mode === "batch" ? ` / ${maxVehicles()} maximum` : ""} · ${count * minutes} minutes total time budget · up to ${count * searches} searches`
      : `${count} vehicle${count === 1 ? "" : "s"} · Set valid time and search limits.`;
    byId("budget-summary").classList.toggle("error", count > maxVehicles());
  }

  function setMode(mode) {
    if (state.mode === mode) return;
    state.mode = mode;
    const single = mode === "single";
    byId("single-mode").setAttribute("aria-pressed", String(single));
    byId("batch-mode").setAttribute("aria-pressed", String(!single));
    byId("single-inputs").hidden = !single;
    byId("single-inputs").disabled = !single;
    byId("batch-inputs").hidden = single;
    byId("batch-inputs").disabled = single;
    state.pendingRequest = null;
    showError("launcher-error", "");
    updateBudgetSummary();
    updateControls();
  }

  function validateVehicle(request, prefix = "Vehicle") {
    if (!request.make || !request.model) throw new Error(`${prefix}: make and model are required.`);
    if (request.make.length > 100 || request.model.length > 100 || request.market.length > 100) throw new Error(`${prefix}: make, model and market must each be at most 100 characters.`);
    if (!Number.isInteger(request.year) || request.year < 1900 || request.year > 2100) throw new Error(`${prefix}: year must be between 1900 and 2100.`);
    return request;
  }

  function readVehicles() {
    if (state.mode === "single") {
      const request = validateVehicle({
        make: byId("vehicle-make").value.trim(), model: byId("vehicle-model").value.trim(),
        year: Number(byId("vehicle-year").value), market: byId("vehicle-market").value.trim() || "Australia",
      });
      const engine = byId("vehicle-engine").value.trim();
      if (engine) request.engine = engine;
      return [request];
    }
    const lines = batchLines();
    if (!lines.length || lines.length > maxVehicles()) throw new Error(`Enter between 1 and ${maxVehicles()} vehicles, one per line.`);
    return lines.map((line) => {
      const parts = line.text.split("|").map((part) => part.trim());
      if (parts.length < 3 || parts.length > 4) throw new Error(`Line ${line.number}: use Year | Make | Model | Market. The market field is optional.`);
      if (!/^\d{4}$/.test(parts[0])) throw new Error(`Line ${line.number}: enter a four-digit year.`);
      return validateVehicle({ year: Number(parts[0]), make: parts[1], model: parts[2], market: parts[3] || "Australia" }, `Line ${line.number}`);
    });
  }

  async function fetchJson(path, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(path, { ...options, cache: "no-store", signal: controller.signal });
      let data;
      try { data = await response.json(); } catch (_) { throw new Error(`Local server returned an unreadable response (HTTP ${response.status}).`); }
      if (!response.ok) {
        if (response.status === 403) { state.config = null; state.configDue = 0; }
        throw new Error(typeof data.error === "string" ? data.error : `Local server returned HTTP ${response.status}.`);
      }
      return data;
    } finally { clearTimeout(timeout); }
  }

  function postJson(path, data) {
    return fetchJson(path, {
      method: "POST", headers: { "Content-Type": "application/json", "X-Portal-Token": state.config.csrf_token }, body: JSON.stringify(data),
    });
  }

  function viewRun(key) {
    if (!runAvailable(key)) return;
    byId("run-select").value = key;
    byId("run-select").dispatchEvent(new Event("change", { bubbles: true }));
    byId("run-select").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renderJobs() {
    const available = [...byId("run-select").options].map((option) => option.value);
    const signature = JSON.stringify([state.jobs, state.stopping, state.config?.csrf_token, available]);
    if (signature === state.queueSignature) return;
    state.queueSignature = signature;
    const fragment = document.createDocumentFragment();
    state.jobs.forEach((job) => {
      const card = node("article", null, "job-card");
      const header = node("div", null, "job-header");
      const heading = node("div");
      const cases = Array.isArray(job.cases) ? job.cases : [];
      heading.append(node("h3", cases.length === 1 ? vehicleName(cases[0].request) : `${cases.length} vehicle batch`));
      const attempted = cases.filter((item) => !activeStatuses.has(item.status) && item.status !== "skipped").length;
      const skipped = cases.filter((item) => item.status === "skipped").length;
      const date = new Date(job.created_at);
      const timestamp = Number.isNaN(date.getTime()) ? "" : ` · ${date.toLocaleString()}`;
      heading.append(node("p", `${label(job.status)} · ${attempted}/${cases.length} attempts finished${skipped ? ` · ${skipped} skipped` : ""}${timestamp}`, `job-progress ${activeStatuses.has(job.status) ? "status-active" : "muted"}`));
      header.append(heading);
      if (activeStatuses.has(job.status)) {
        const stopping = job.status === "stopping" || state.stopping === job.job_id;
        const stop = node("button", stopping ? "Stopping…" : cases.length > 1 ? "Stop batch" : "Stop search");
        stop.type = "button";
        stop.disabled = stopping || !state.config?.csrf_token;
        stop.addEventListener("click", () => stopJob(job.job_id));
        header.append(stop);
      }
      card.append(header);
      if (job.status === "stopping" || state.stopping === job.job_id) card.append(node("p", "Stopping the current vehicle and remaining queue. An in-flight call may take a moment; partial results are kept.", "muted"));
      if (job.error) card.append(node("p", job.error, "error"));
      const rows = node("ol", null, "job-cases");
      cases.forEach((item, index) => {
        const row = node("li", null, "job-case");
        const info = node("div");
        info.append(node("p", `${index + 1}. ${vehicleName(item.request)}`));
        const count = Number.isFinite(Number(item.candidates)) ? Number(item.candidates) : 0;
        info.append(node("p", `${label(item.status)} · ${count} candidate${count === 1 ? "" : "s"}${item.stop_reason ? ` · ${item.stop_reason}` : ""}`, "muted"));
        row.append(info);
        if (item.run_key) {
          const view = node("button", "View run");
          view.type = "button";
          view.disabled = !runAvailable(item.run_key);
          if (view.disabled) view.title = "Waiting for this run to appear in the dashboard.";
          view.addEventListener("click", () => viewRun(item.run_key));
          row.append(view);
        }
        rows.append(row);
      });
      card.append(rows);
      fragment.append(card);
    });
    byId("jobs").replaceChildren(fragment);
  }

  function acceptJob(job) {
    if (!job || typeof job.job_id !== "string") throw new Error("Local server did not return a valid job.");
    state.jobs = [job, ...state.jobs.filter((item) => item.job_id !== job.job_id)];
    state.activeJobId = activeStatuses.has(job.status) ? job.job_id : null;
    state.queueLoaded = true;
    state.queueError = "";
    byId("queue-state").textContent = "Saved jobs are refreshed automatically. Stopping keeps partial results.";
    showError("queue-error", "");
    renderJobs();
  }

  async function submit(event) {
    event.preventDefault();
    if (state.submitting || hasActiveJob() || !state.config?.can_start || !state.config?.csrf_token || !state.queueLoaded || state.queueError) return;
    showError("launcher-error", "");
    try {
      if (!byId("confirm-paid").checked) throw new Error("Confirm that this search uses Atria and Serper credits.");
      const vehicles = readVehicles();
      const minutes = Number(byId("search-minutes").value);
      const searches = Number(byId("search-limit").value);
      if (!Number.isInteger(minutes) || minutes < 1 || minutes > 30 || !Number.isInteger(searches) || searches < 1 || searches > 60) throw new Error("Use 1–30 minutes and 1–60 searches per vehicle.");
      const payload = { vehicles, mode: "live", confirm_paid: true, budget: { max_seconds: minutes * 60, max_searches: searches } };
      const fingerprint = JSON.stringify(payload);
      if (state.pendingRequest?.fingerprint !== fingerprint) state.pendingRequest = { fingerprint, id: crypto.randomUUID() };
      const request = { ...payload, request_id: state.pendingRequest.id };
      state.submitting = true;
      state.jobsVersion += 1;
      updateControls();
      const data = await postJson("/api/jobs", request);
      acceptJob(data.job);
      state.pendingRequest = null;
      byId("confirm-paid").checked = false;
      byId("follow-latest").checked = true;
      byId("follow-latest").dispatchEvent(new Event("change", { bubbles: true }));
      byId("refresh").click();
    } catch (error) {
      showError("launcher-error", `${error.name === "AbortError" ? "The submission timed out; the queue will show whether it started." : error.message} ${state.submitting ? "Retrying unchanged inputs reuses the same request ID." : ""}`.trim());
    } finally {
      state.submitting = false;
      state.jobsVersion += 1;
      updateControls();
    }
  }

  async function stopJob(jobId) {
    if (state.stopping || !state.config?.csrf_token) return;
    state.stopping = jobId;
    state.jobsVersion += 1;
    showError("queue-error", "");
    renderJobs();
    try {
      const data = await postJson(`/api/jobs/${encodeURIComponent(jobId)}/stop`, {});
      if (data.job) acceptJob(data.job);
    } catch (error) {
      showError("queue-error", error.name === "AbortError" ? "Stop request timed out. Check the queue status before trying again." : error.message);
    } finally {
      state.stopping = null;
      state.jobsVersion += 1;
      renderJobs();
      updateControls();
    }
  }

  async function loadConfig() {
    try {
      const data = await fetchJson("/api/config");
      if (typeof data.can_start !== "boolean") throw new Error("Invalid launcher configuration from local server.");
      state.config = data;
      state.configError = "";
      if (!state.budgetEdited) {
        const budget = data.defaults?.budget;
        if (Number.isFinite(budget?.max_seconds)) byId("search-minutes").value = Math.min(30, Math.max(1, Math.ceil(budget.max_seconds / 60)));
        if (Number.isInteger(budget?.max_searches)) byId("search-limit").value = Math.min(60, Math.max(1, budget.max_searches));
      }
      updateBudgetSummary();
    } catch (error) {
      state.configError = `Search launcher unavailable: ${error.name === "AbortError" ? "configuration request timed out" : error.message}`;
      state.configDue = Date.now() + 10000;
    }
  }

  async function poll() {
    if (state.pollBusy) return;
    state.pollBusy = true;
    try {
      if (!state.config && Date.now() >= state.configDue) await loadConfig();
      if (state.submitting || state.stopping) return;
      const version = state.jobsVersion;
      try {
        const data = await fetchJson("/api/jobs");
        if (version !== state.jobsVersion) return;
        if (!Array.isArray(data.jobs)) throw new Error("Invalid job queue from local server.");
        state.jobs = data.jobs.filter((job) => job && typeof job.job_id === "string");
        state.activeJobId = typeof data.active_job_id === "string" ? data.active_job_id : null;
        state.queueLoaded = true;
        state.queueError = "";
        byId("queue-state").textContent = state.jobs.length ? "Saved jobs are refreshed automatically. Stopping keeps partial results." : "No saved jobs. Your searches will appear here.";
        showError("queue-error", "");
        renderJobs();
      } catch (error) {
        if (version !== state.jobsVersion) return;
        state.queueError = error.name === "AbortError" ? "Queue request timed out." : error.message;
        showError("queue-error", `${state.queueError} Retrying automatically.`);
        byId("queue-state").textContent = state.queueLoaded ? "Showing the last received queue." : "Could not load the saved queue yet.";
      }
    } finally {
      state.pollBusy = false;
      updateControls();
      setTimeout(poll, 2000);
    }
  }

  byId("single-mode").addEventListener("click", () => setMode("single"));
  byId("batch-mode").addEventListener("click", () => setMode("batch"));
  byId("search-form").addEventListener("submit", submit);
  byId("search-form").addEventListener("input", (event) => {
    if (event.target.id !== "confirm-paid") state.pendingRequest = null;
    if (["search-minutes", "search-limit"].includes(event.target.id)) state.budgetEdited = true;
    updateBudgetSummary();
    updateControls();
  });
  byId("load-demo").addEventListener("click", () => {
    const vehicles = state.config?.demo_vehicles;
    if (!Array.isArray(vehicles)) return;
    byId("batch-vehicles").value = vehicles.slice(0, maxVehicles()).map((item) => [item.year, item.make, item.model, item.market || "Australia"].join(" | ")).join("\n");
    state.pendingRequest = null;
    showError("launcher-error", "");
    updateBudgetSummary();
  });
  byId("refresh").addEventListener("click", () => { state.config = null; state.configDue = 0; updateControls(); });
  new MutationObserver(renderJobs).observe(byId("run-select"), { childList: true });
  updateControls();
  poll();
})();
