"use strict";

(() => {
  const byId = (id) => document.getElementById(id);
  const state = { runs: [], selected: "", detail: null, signatures: new Map(), listDue: 0, detailDue: 0, busy: false, listError: "", detailError: "", checked: null };
  const record = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : {};
  const list = (value) => Array.isArray(value) ? value : [];
  const text = (value, fallback = "Not recorded") => value === null || value === undefined || value === "" ? fallback : typeof value === "object" ? JSON.stringify(value) : String(value);
  const pretty = (value) => JSON.stringify(value, null, 2);
  const el = (tag, content, className) => {
    const node = document.createElement(tag);
    if (content !== undefined) node.textContent = text(content, "");
    if (className) node.className = className;
    return node;
  };
  const paragraph = (parent, value, className = "") => parent.appendChild(el("p", value, className));
  const duration = (value) => {
    const seconds = Number(value);
    if (value === null || value === undefined || !Number.isFinite(seconds)) return "Not recorded";
    if (seconds < 60) return `${Math.max(0, Math.floor(seconds))}s`;
    return `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s`;
  };
  const date = (value) => {
    if (!value) return "Not recorded";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? text(value) : parsed.toLocaleString();
  };
  const hash = (value) => {
    let number = 2166136261;
    for (const char of JSON.stringify(value)) number = Math.imul(number ^ char.charCodeAt(0), 16777619);
    return (number >>> 0).toString(36);
  };
  function link(value, label) {
    try {
      const url = new URL(value);
      if (url.protocol === "http:" || url.protocol === "https:") {
        const node = el("a", label || value);
        node.href = url.href;
        node.target = "_blank";
        node.rel = "noopener noreferrer";
        return node;
      }
    } catch (_) { /* Non-web paths remain plain text. */ }
    return el("span", label ? `${label} (${text(value)})` : value);
  }
  function fields(parent, pairs) {
    const node = el("dl");
    pairs.forEach(([name, value]) => { node.append(el("dt", name), el("dd", text(value))); });
    parent.append(node);
  }
  function details(parent, label, key, content) {
    const node = el("details");
    node.dataset.key = key;
    node.append(el("summary", label));
    if (typeof content === "function") content(node);
    else {
      const pre = el("pre", pretty(content), "scroll");
      pre.dataset.scroll = `${key}-raw-scroll`;
      node.append(pre);
    }
    parent.append(node);
    return node;
  }
  function renderRegion(id, value, build) {
    const signature = JSON.stringify(value);
    if (state.signatures.get(id) === signature) return;
    const root = byId(id);
    const open = new Set([...root.querySelectorAll("details[open]")].map((node) => node.dataset.key));
    const scrolls = new Map([...root.querySelectorAll("[data-scroll]")].map((node) => [node.dataset.scroll, [node.scrollTop, node.scrollLeft]]));
    const fragment = document.createDocumentFragment();
    build(fragment);
    root.replaceChildren(fragment);
    root.querySelectorAll("details").forEach((node) => { node.open = open.has(node.dataset.key); });
    root.querySelectorAll("[data-scroll]").forEach((node) => {
      const position = scrolls.get(node.dataset.scroll);
      if (position) [node.scrollTop, node.scrollLeft] = position;
    });
    state.signatures.set(id, signature);
  }
  function eventTime(event) {
    const stamp = event.timestamp || event.at || event.request_started_at;
    return stamp ? date(stamp) : event.elapsed_seconds !== undefined ? `+${Number(event.elapsed_seconds).toFixed(1)}s` : "Time not recorded";
  }
  function eventLabel(event) {
    const kind = text(event.event, "unknown event");
    if (kind === "model_wait") return `Local wait heartbeat · call ${text(event.call, "?")} · ${duration(event.wait_seconds)} waiting (no model output)`;
    if (kind === "model_response") return `Model response · call ${text(event.call, "?")} · tools: ${list(event.tools).join(", ") || "none"} · finish: ${text(event.finish_reason, "unspecified")}`;
    if (kind === "model_start") return `Model request started · call ${text(event.call, "?")} · attempt ${text(event.attempt, "1")}`;
    if (kind === "tool_start") return `Tool started · ${text(event.tool)} · ${text(event.arguments, "")}`;
    if (kind === "search") return `Search · ${text(event.query)} · page ${text(event.page, "1")} · ${list(event.results).length} results`;
    if (kind === "page") return `Page · ${text(event.status)} · ${text(event.url || event.requested_url)}`;
    if (kind === "agent_step") return `Agent step ${text(event.step)} · ${list(event.tools).join(", ") || "no tools"}${event.error ? ` · ${text(event.error)}` : ""}`;
    if (kind === "final_answer") return "Recorded final answer";
    return `${kind.replaceAll("_", " ")}${event.error ? ` · ${text(event.error)}` : ""}`;
  }
  function eventList(parent, events, key, renderEvent) {
    if (!events.length) { paragraph(parent, "No matching events in the available trace.", "muted"); return; }
    const node = el("div", undefined, "event-list");
    node.dataset.scroll = key;
    const duplicates = new Map();
    events.forEach((raw) => {
      const event = record(raw);
      const fingerprint = hash(event);
      const occurrence = duplicates.get(fingerprint) || 0;
      duplicates.set(fingerprint, occurrence + 1);
      const eventKey = `${key}-${fingerprint}-${occurrence}`;
      details(node, `${eventTime(event)} · ${eventLabel(event)}`, eventKey, (body) => {
        if (renderEvent) renderEvent(body, event, eventKey);
        details(body, "Raw event", `${eventKey}-raw`, event);
      });
    });
    parent.append(node);
  }
  function renderVehicle(parent, request) {
    fields(parent, [["Make", request.make], ["Model", request.model], ["Year", request.year], ["Market", request.market], ["Engine", request.engine], ["Notes", request.notes]]);
  }
  function renderResearcher(parent, value) {
    fields(parent, [["Model", value.model], ["Model calls", value.stats.model_calls], ["Reported input tokens", value.stats.input_tokens], ["Reported output tokens", value.stats.output_tokens]]);
    paragraph(parent, "Recent recorded requests and response metadata (up to 200 events). Local wait heartbeats are not model output; private model reasoning is not shown.", "muted");
    const last = [...value.events].reverse().find((event) => event.event === "model_response");
    if (last) paragraph(parent, `Last response: ${eventTime(last)} · ${eventLabel(last)}`);
    if (value.summary) details(parent, "Recorded agent summary (unverified)", "agent-summary", (node) => paragraph(node, value.summary));
    eventList(parent, value.events, "model-events");
  }
  function renderController(parent, value) {
    const table = el("table");
    const head = el("thead");
    const header = el("tr");
    ["Counter", "Recorded", "Limit"].forEach((name) => header.append(el("th", name)));
    head.append(header);
    table.append(head);
    const body = el("tbody");
    [["Steps", "steps", "max_steps"], ["Model calls", "model_calls", "max_model_calls"], ["Searches", "searches", "max_searches"], ["Pages", "pages", "max_pages"], ["Elapsed seconds", "elapsed_seconds", "max_seconds"]].forEach(([name, counter, limit]) => {
      const row = el("tr");
      row.append(el("td", name), el("td", text(value.stats[counter])), el("td", text(value.budget[limit])));
      body.append(row);
    });
    table.append(body);
    parent.append(table);
    fields(parent, [["Stop reason", value.stopReason], ["Request timeout", value.budget.request_timeout_seconds === undefined ? undefined : `${value.budget.request_timeout_seconds}s`], ["Output token limit", value.budget.max_output_tokens], ["Candidate limit", value.budget.max_candidates === null ? "No configured limit" : value.budget.max_candidates]]);
    details(parent, "Completion policy", "policy", value.policy);
    details(parent, "Observed coverage", "coverage", value.coverage);
    paragraph(parent, "Coverage is the configured search policy's progress, not completeness across the web.", "muted");
    paragraph(parent, "Recent controller activity (up to 200 events).", "muted");
    eventList(parent, value.events, "controller-events");
  }
  function renderSearch(parent, value) {
    fields(parent, [["Recorded searches", value.count], ["Source", value.mode === "offline_fixture" ? "Offline fixture (no live Google search)" : value.mode === "live" ? "Google via configured search adapter" : "Source not recorded"], ["Results per search", value.options.results_per_search], ["Maximum result pages", value.options.max_result_pages], ["Country / language", [value.options.country, value.options.language].filter(Boolean).join(" / ") || "Default / not recorded"]]);
    paragraph(parent, "Recent search activity (up to 200 events).", "muted");
    eventList(parent, value.events, "search-events", (node, event, key) => {
      if (event.query) fields(node, [["Query", event.query], ["Result page", event.page]]);
      if (event.error) paragraph(node, event.error, "error");
      list(event.results).forEach((raw, index) => {
        const result = record(raw);
        const row = el("div", undefined, "result");
        row.append(link(result.url, `${index + 1}. ${text(result.title || result.url)}`));
        paragraph(row, result.url, "muted");
        if (result.snippet) paragraph(row, result.snippet);
        node.append(row);
      });
      if (event.parameters) details(node, "Search parameters", `${key}-parameters`, event.parameters);
    });
  }
  function renderReader(parent, value) {
    paragraph(parent, `Recorded page reads: ${text(value.count)}. Recent activity (up to 200 events). Extracted text and links are untrusted source content.`, "muted");
    eventList(parent, value.events, "page-events", (node, event, key) => {
      const url = event.url || event.requested_url || record(event.arguments).url;
      if (url) node.append(link(url));
      if (event.title) paragraph(node, event.title);
      fields(node, [["Status", event.status], ["Content part", event.page], ["Next part", event.next_page], ["Error / block reason", event.error || event.block_reason]]);
      if (event.text) details(node, `Extracted text (${String(event.text).length} characters)`, `${key}-text`, (body) => {
        const pre = el("pre", event.text, "scroll");
        pre.dataset.scroll = `${key}-text-scroll`;
        body.append(pre);
      });
      if (list(event.links).length) details(node, `Observed links (${event.links.length})`, `${key}-links`, (body) => {
        const links = el("ul", undefined, "scroll");
        links.dataset.scroll = `${key}-links-scroll`;
        event.links.forEach((raw) => {
          const item = record(raw);
          const row = el("li");
          row.append(link(item.url, item.text || item.url));
          if (item.context) row.append(el("span", ` · ${text(item.context)}`, "muted"));
          links.append(row);
        });
        body.append(links);
      });
    });
  }
  function evidence(parent, candidate, key) {
    if (candidate.evidence) paragraph(parent, candidate.evidence);
    if (candidate.source_url) { paragraph(parent, "Source", "muted"); parent.append(link(candidate.source_url)); }
    if (list(candidate.source_trail).length) details(parent, "Source trail", `${key}-trail`, (node) => {
      const trail = el("ol");
      candidate.source_trail.forEach((url) => { const item = el("li"); item.append(link(url)); trail.append(item); });
      node.append(trail);
    });
    if (list(candidate.sources).length) details(parent, "All recorded source evidence", `${key}-sources`, candidate.sources);
  }
  function renderFindings(parent, value) {
    paragraph(parent, "Not validated: document contents, vehicle applicability, availability and reuse rights. Counts are links, not unique manuals.", "warning");
    const group = (title, values, provisional) => {
      parent.append(el("h3", `${title} (${values.length})`));
      if (!values.length) { paragraph(parent, "None recorded.", "muted"); return; }
      const groupNode = el("div", undefined, "event-list");
      groupNode.dataset.scroll = provisional ? "provisional-leads-scroll" : "candidates-scroll";
      values.forEach((raw, index) => {
        const candidate = record(raw);
        const key = `${provisional ? "lead" : "candidate"}-${hash(candidate.url || index)}`;
        const row = el("article", undefined, "record");
        const titleNode = el("p", undefined, "record-title");
        titleNode.append(link(candidate.url, candidate.title || candidate.url));
        row.append(titleNode);
        paragraph(row, `Not validated · ${text(candidate.access_status, "access not recorded")}${candidate.format ? ` · ${text(candidate.format)}` : ""}`, "muted");
        if (provisional) paragraph(row, candidate.unresolved_reason || "Unresolved research clue, not a manual candidate.");
        else {
          paragraph(row, `Applicability: ${text(candidate.applicability_status, "unverified")}`);
          if (candidate.relevance_reason) paragraph(row, `Model suggestion (unverified): ${text(candidate.relevance_reason)}`);
          list(candidate.applicability_warnings).forEach((warning) => paragraph(row, warning, "warning"));
        }
        details(row, "Evidence and provenance", `${key}-evidence`, (node) => evidence(node, candidate, key));
        groupNode.append(row);
      });
      parent.append(groupNode);
    };
    group("Candidate links", value.candidates, false);
    group("Provisional leads", value.leads, true);
    if (value.sourceLinks.length) details(parent, "Recorded source-to-target links", "source-links", value.sourceLinks);
  }
  function renderActivity(parent, value) {
    fields(parent, Object.entries(value.storage).map(([name, path]) => [name.replaceAll("_", " "), path]));
    if (!Object.keys(value.storage).length) paragraph(parent, "Storage paths are not recorded.", "muted");
    if (value.errors.length) details(parent, `Recorded errors (${value.errors.length})`, "recorded-errors", value.errors);
    paragraph(parent, `Showing ${value.events.length} of ${text(value.total, value.events.length)} recorded events, oldest to newest. Event times are elapsed from run start unless a wall-clock timestamp was recorded.`, "muted");
    eventList(parent, value.events, "all-events");
  }
  function renderEvaluation(parent, value) {
    if (!Object.keys(value.membership).length) {
      paragraph(parent, "Standalone discovery run; no evaluation membership recorded.", "muted");
    } else {
      fields(parent, [["Evaluation", value.membership.evaluation_id], ["Case", value.membership.case_id]]);
    }
    paragraph(parent, "Run counters describe observed activity. They are not quality scores, manual validation, measured web recall or API billing.", "muted");
    fields(parent, [["Candidate links", value.candidates], ["Provisional leads", value.leads], ["Recorded status", value.status]]);
    details(parent, "Recorded run statistics", "evaluation-stats", value.stats);
    details(parent, "Evaluation metadata", "evaluation-metadata", value.membership);
  }
  function renderDetail(raw) {
    const data = record(raw);
    const started = record(data.started);
    const snapshot = record(data.snapshot);
    const request = { ...record(snapshot.request), ...record(started.request), ...record(data.request) };
    const stats = record(data.stats || snapshot.stats);
    const events = list(data.events).map(record);
    const history = record(data.history);
    const historyEvents = (key, filter) => (Array.isArray(history[key]) ? history[key].map(record) : events.filter(filter)).slice(-200);
    const candidates = list(data.candidates || snapshot.candidates);
    const leads = list(data.provisional_leads || snapshot.provisional_leads);
    byId("dashboard").hidden = false;
    byId("empty-state").hidden = true;
    byId("run-title").textContent = [request.year, request.make, request.model].filter(Boolean).join(" ") || "Selected run";
    byId("run-meta").textContent = `${text(data.run_id || data.id)} · ${text(data.status, "status unknown")} · ${text(data.mode, "mode unknown")} · ${data.kind === "evaluation" ? "evaluation case" : "discovery"}`;
    byId("current-action").textContent = text(data.current_action, "No current action recorded");
    const fresh = data.fresh === true;
    const terminal = ["completed", "budget_exhausted", "failed", "interrupted"].includes(data.status);
    const freshness = terminal ? "Run has a recorded final state" : data.status === "in_progress" && !fresh ? "No recent activity / may have stopped" : fresh ? "Recent events (process state is not known)" : "No recent activity";
    byId("freshness").textContent = `${freshness} · Artifact updated ${date(data.updated_at)}${data.age_seconds == null ? "" : ` · ${duration(data.age_seconds)} ago`}`;
    renderRegion("run-warnings", list(data.warnings), (parent) => list(data.warnings).forEach((warning) => paragraph(parent, warning, "warning")));
    renderRegion("vehicle", request, (parent) => renderVehicle(parent, request));
    const researcher = { model: started.model, stats: {model_calls: stats.model_calls, input_tokens: stats.input_tokens, output_tokens: stats.output_tokens}, summary: snapshot.agent_summary || [...events].reverse().find((event) => event.event === "final_answer")?.answer, events: historyEvents("researcher", (event) => String(event.event).startsWith("model_")) };
    renderRegion("researcher", researcher, (parent) => renderResearcher(parent, researcher));
    const controller = { stats, budget: record(started.budget), policy: record(started.policy), coverage: record(data.coverage || snapshot.coverage), stopReason: snapshot.stop_reason, events: historyEvents("controller", (event) => ["agent_step", "finish_deferred", "search_saturated", "tool_rejected", "leads_dismissed", "budget_exhausted"].includes(event.event)) };
    renderRegion("controller", controller, (parent) => renderController(parent, controller));
    const search = { count: stats.searches, options: record(started.search_options), mode: data.mode, events: historyEvents("search", (event) => ["search", "search_error"].includes(event.event) || event.event === "tool_start" && event.tool === "search_web") };
    renderRegion("search", search, (parent) => renderSearch(parent, search));
    const reader = { count: stats.pages, events: historyEvents("pages", (event) => ["page", "page_error"].includes(event.event) || event.event === "tool_start" && event.tool === "read_page") };
    renderRegion("reader", reader, (parent) => renderReader(parent, reader));
    const findings = { candidates, leads, sourceLinks: list(snapshot.source_links) };
    renderRegion("findings", findings, (parent) => renderFindings(parent, findings));
    const activity = { storage: record(data.storage), errors: list(data.errors || snapshot.errors), events, total: data.total_events };
    renderRegion("activity", activity, (parent) => renderActivity(parent, activity));
    const evaluation = { membership: record(data.evaluation), stats, candidates: candidates.length, leads: leads.length, status: data.status };
    renderRegion("evaluation", evaluation, (parent) => renderEvaluation(parent, evaluation));
  }
  function selectRun(id) {
    if (state.selected === id) return;
    state.selected = id;
    state.detail = null;
    state.detailError = "";
    state.detailDue = 0;
    state.signatures.clear();
    ["run-warnings", "vehicle", "researcher", "controller", "search", "reader", "findings", "activity", "evaluation"].forEach((section) => byId(section).replaceChildren());
    byId("dashboard").hidden = true;
    byId("empty-state").hidden = false;
    byId("empty-state").textContent = id ? "Loading selected run…" : "No runs found. Use the search form above or start a run from the CLI.";
    byId("run-select").value = id;
  }
  function renderRuns() {
    const signature = JSON.stringify(state.runs.map((run) => [run.id, run.request, run.status, run.mode, run.kind]));
    if (state.signatures.get("run-select") !== signature) {
      const options = document.createDocumentFragment();
      if (!state.runs.length) { const option = el("option", "No runs found"); option.value = ""; options.append(option); }
      state.runs.forEach((run) => {
        const request = record(run.request);
        const vehicle = [request.year, request.make, request.model, request.market].filter(Boolean).join(" ");
        const option = el("option", `${vehicle || run.run_id || run.id} · ${text(run.status, "unknown")} · ${text(run.mode, "unknown")} · ${text(run.run_id || run.id)}`);
        option.value = String(run.id);
        options.append(option);
      });
      byId("run-select").replaceChildren(options);
      state.signatures.set("run-select", signature);
    }
    const latest = state.runs[0]?.id || "";
    if (byId("follow-latest").checked || !state.runs.some((run) => run.id === state.selected)) selectRun(latest);
    byId("run-select").value = state.selected;
    if (!state.runs.length) {
      byId("dashboard").hidden = true;
      byId("empty-state").hidden = false;
      byId("empty-state").textContent = "No runs found. Use the search form above or start a run from the CLI.";
    }
  }
  async function fetchJson(path) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(path, { cache: "no-store", signal: controller.signal });
      if (!response.ok) throw new Error(`Local server returned HTTP ${response.status}`);
      return await response.json();
    } finally { clearTimeout(timeout); }
  }
  function showConnection() {
    const errors = [state.listError, state.detailError].filter(Boolean);
    byId("connection-error").hidden = !errors.length;
    byId("connection-error").textContent = errors.join(" · ");
    byId("network").textContent = errors.length ? "Connection problem · retrying automatically" : state.checked ? `Local server connected · checked ${state.checked.toLocaleTimeString()}` : "Connecting to local server…";
    if (errors.length && state.detail) byId("network").textContent += " · displaying last received data";
  }
  async function poll() {
    if (state.busy) return;
    state.busy = true;
    try {
      if (Date.now() >= state.listDue) {
        state.listDue = Date.now() + 3000;
        try {
          const response = await fetchJson("/api/runs");
          if (!Array.isArray(response.runs)) throw new Error("Invalid run list from local server");
          state.runs = response.runs.map(record).filter((run) => typeof run.id === "string" && run.id);
          state.listError = "";
          state.checked = new Date();
          renderRuns();
        } catch (error) { state.listError = `Run list: ${text(error.message, "request failed")}`; }
      }
      if (state.selected && Date.now() >= state.detailDue) {
        const id = state.selected;
        state.detailDue = Date.now() + 1000;
        try {
          const data = await fetchJson(`/api/runs/${encodeURIComponent(id)}`);
          if (id === state.selected) {
            state.detail = data;
            state.detailError = "";
            state.checked = new Date();
            renderDetail(data);
          }
        } catch (error) { if (id === state.selected) state.detailError = `Selected run: ${text(error.message, "request failed")}`; }
      }
    } finally {
      state.busy = false;
      showConnection();
      setTimeout(poll, 250);
    }
  }
  byId("run-select").addEventListener("change", (event) => {
    byId("follow-latest").checked = false;
    selectRun(event.target.value);
  });
  byId("follow-latest").addEventListener("change", () => { if (byId("follow-latest").checked) selectRun(state.runs[0]?.id || ""); });
  byId("refresh").addEventListener("click", () => { state.listDue = 0; state.detailDue = 0; byId("network").textContent = "Refreshing local artifacts…"; });
  poll();
})();
