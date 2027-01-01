/* ProofSearch — Evidence Inspector Client
 * Strict CSP 'self' compatible: no inline JS, CSS, or HTML injection.
 * All untrusted text is rendered inertly via textContent.
 * All snapshot offsets are sliced by Unicode code points via Array.from().
 */
(function () {
  "use strict";

  const STORAGE_KEY = "proofsearch.settings.v1";
  const RESEARCH_CASES = ["commitment", "dispute", "missing_terms"];
  const VALID_SCENARIOS = [
    ...RESEARCH_CASES,
    "battery",
    "hostile",
    "stale",
    "unicode",
    "locked",
    "empty",
    "partial",
    "outage"
  ];

  const DEFAULT_SETTINGS = {
    mode: "fixture",
    scenario: "battery",
    max_results: 5,
    max_pages: 5,
    max_output_chars: 1800,
    timeout_ms: 15000,
    persist: true
  };

  const DEFAULT_QUERY = "How long does the Aurora battery last in cold weather?";

  const state = {
    settings: Object.assign({}, DEFAULT_SETTINGS),
    mode: DEFAULT_SETTINGS.mode,
    scenario: DEFAULT_SETTINGS.scenario,
    searchResponse: null,
    evidenceList: [],
    selectedIndex: -1,
    activeEvidence: null,
    activeSnapshot: "",
    activeTab: "inspect",
    searchController: null,
    searchCancellationToken: null,
    evidenceController: null,
    citationController: null,
    healthController: null,
    evidenceSeq: 0,
    citationSeq: 0,
    toastTimer: null
  };

  // DOM helpers
  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function makeSvg(paths, size) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size || 18));
    svg.setAttribute("height", String(size || 18));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.75");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    for (const def of paths) {
      const node = document.createElementNS(ns, def.tag || "path");
      for (const [k, v] of Object.entries(def.attrs)) {
        node.setAttribute(k, String(v));
      }
      svg.appendChild(node);
    }
    return svg;
  }

  // Safe URL validation: only allow http: and https:
  function safeHttpUrl(raw) {
    if (typeof raw !== "string" || !raw.trim()) {
      return null;
    }
    try {
      const parsed = new URL(raw.trim());
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return parsed.href;
      }
      return null;
    } catch (_) {
      return null;
    }
  }

  // Half-open Unicode code point slicing via Array.from
  function sliceByCodePoints(text, start, end) {
    const cps = Array.from(typeof text === "string" ? text : "");
    const total = cps.length;
    const hasStart = Number.isInteger(start);
    const hasEnd = Number.isInteger(end);
    const s = hasStart ? Math.max(0, Math.min(total, start)) : 0;
    const e = hasEnd ? Math.max(s, Math.min(total, end)) : s;
    return {
      before: cps.slice(0, s).join(""),
      match: cps.slice(s, e).join(""),
      after: cps.slice(e).join(""),
      total: total,
      clamped: (hasStart && s !== start) || (hasEnd && e !== end),
      validRange: hasStart && hasEnd && start >= 0 && end >= start && end <= total
    };
  }

  function codePointLength(text) {
    return Array.from(typeof text === "string" ? text : "").length;
  }

  // Settings persistence
  function clampInt(val, min, max, fallback) {
    const n = Number.parseInt(String(val), 10);
    if (!Number.isFinite(n)) {
      return fallback;
    }
    return Math.max(min, Math.min(max, n));
  }

  function loadSettings() {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) {
        return Object.assign({}, DEFAULT_SETTINGS);
      }
      const parsed = JSON.parse(raw);
      return {
        mode: parsed.mode === "live" ? "live" : "fixture",
        scenario: VALID_SCENARIOS.includes(parsed.scenario) ? parsed.scenario : "battery",
        max_results: clampInt(parsed.max_results, 1, 5, 5),
        max_pages: clampInt(parsed.max_pages, 1, 5, 5),
        max_output_chars: clampInt(parsed.max_output_chars, 100, 3000, 1800),
        timeout_ms: clampInt(parsed.timeout_ms, 1000, 30000, 15000),
        persist: parsed.persist !== false
      };
    } catch (_) {
      return Object.assign({}, DEFAULT_SETTINGS);
    }
  }

  function saveSettings(next) {
    state.settings = Object.assign({}, next);
    try {
      if (next.persist) {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      } else {
        window.localStorage.removeItem(STORAGE_KEY);
      }
    } catch (_) {
      // Storage may be unavailable in restricted contexts; ignore silently.
    }
  }

  // Toast notifications
  function showToast(msg) {
    const toast = $("toast");
    toast.textContent = msg;
    toast.hidden = false;
    if (state.toastTimer) {
      window.clearTimeout(state.toastTimer);
    }
    state.toastTimer = window.setTimeout(function () {
      toast.hidden = true;
    }, 2400);
  }

  // JSON copy / download helpers
  function copyText(text, label) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        function () {
          showToast(label + " copied to clipboard");
        },
        function () {
          fallbackCopy(text, label);
        }
      );
    } else {
      fallbackCopy(text, label);
    }
  }

  function fallbackCopy(text, label) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "readonly");
    ta.className = "sr-only";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      showToast(label + " copied to clipboard");
    } catch (_) {
      showToast("Copy blocked by browser");
    } finally {
      document.body.removeChild(ta);
    }
  }

  function downloadJson(obj, filename) {
    const blob = new Blob([JSON.stringify(obj, null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 1000);
    showToast("Downloaded " + filename);
  }

  function safeFilenamePart(s) {
    return String(s || "export").replace(/[^a-zA-Z0-9_-]/g, "_").slice(0, 48);
  }

  // Badge class mapping
  function statusBadgeClass(status) {
    switch (status) {
      case "ok":
      case "verified":
      case "exact":
      case "fresh":
      case "current":
        return "badge badge-ok";
      case "partial":
      case "stale":
      case "outdated":
      case "aged":
        return "badge badge-warn";
      case "failed":
      case "invalid":
      case "absent":
      case "unavailable":
      case "unsupported":
        return "badge badge-error";
      case "locked":
        return "badge badge-locked";
      case "no_evidence":
      case "not_checked":
      default:
        return "badge badge-neutral";
    }
  }

  function flagBadgeClass(flag) {
    const lower = String(flag || "").toLowerCase();
    if (lower.includes("inject") || lower.includes("hostile") || lower.includes("unsafe") || lower.includes("invalid") || lower.includes("fail")) {
      return "badge badge-error";
    }
    if (lower.includes("stale") || lower.includes("old") || lower.includes("truncat") || lower.includes("date") || lower.includes("warn")) {
      return "badge badge-warn";
    }
    if (lower.includes("lock") || lower.includes("paywall") || lower.includes("auth")) {
      return "badge badge-locked";
    }
    return "badge badge-neutral";
  }

  // Formatting helpers
  function formatDateShort(val) {
    if (!val) {
      return null;
    }
    const s = String(val);
    return s.length >= 10 ? s.slice(0, 10) : s;
  }

  function formatDigestShort(val) {
    if (!val) {
      return "—";
    }
    const s = String(val);
    if (s.length <= 16) {
      return s;
    }
    return s.slice(0, 12) + "…" + s.slice(-4);
  }

  function parseDomainList(raw) {
    return String(raw || "")
      .split(",")
      .map(function (item) {
        return item.trim();
      })
      .filter(Boolean);
  }

  function updateBudgetSummary() {
    const maxRes = clampInt($("max-results-input").value, 1, 5, 5);
    const maxChars = clampInt($("max-output-chars-input").value, 100, 3000, 1800);
    const timeoutMs = clampInt($("timeout-ms-input").value, 1000, 30000, 15000);
    const secs = (timeoutMs / 1000).toFixed(timeoutMs % 1000 === 0 ? 0 : 1);
    $("budget-summary").textContent = maxRes + " results · " + maxChars + " chars · " + secs + "s";
  }

  // Mode & scenario UI sync
  function resetWorkspace() {
    cancelSearch();
    state.searchController = null;
    state.searchCancellationToken = null;
    setSearching(false);
    closeInspector();
    hideStatePanel();
    showFormError("");
    state.searchResponse = null;
    state.evidenceList = [];
    state.selectedIndex = -1;
    for (const id of ["review-panel", "summary-strip", "alerts-stack", "results-header", "request-id-chip"]) {
      $(id).hidden = true;
    }
    for (const id of ["evidence-list", "review-findings", "review-coverage", "review-whatif", "review-math", "review-trace"]) {
      if ($(id)) clearNode($(id));
    }
    resetAudit();
    $("bundle-save").disabled = true;
    $("bundle-status").textContent = "";
    updateJsonButtonsEnabled(false);
  }

  const localQuestion = "What is the monthly price, minimum term and cancellation policy?";
  function setMode(mode) {
    if (state.mode !== mode) {
      resetWorkspace();
      if (mode === "local") $("query-input").value = localQuestion;
      if (state.mode === "local") {
        $("query-input").value = mode === "live" ? "" :
          document.querySelector('.sample-btn[data-scenario="' + state.scenario + '"]').dataset.query;
        $("terms-text").value = $("offer-text").value = "";
      }
    }
    state.mode = mode;
    for (const option of ["fixture", "local", "live"]) {
      const button = $("mode-" + option + "-btn");
      button.classList.toggle("seg-active", mode === option);
      button.setAttribute("aria-pressed", String(mode === option));
    }
    const local = mode === "local";
    $("scenario-field").hidden = mode !== "fixture";
    $("live-research-controls").hidden = mode !== "live";
    $("local-input").hidden = !local;
    $("search-submit").textContent = local ? "Review terms" : "Search";
    $("controls-toggle").hidden = local;
    $("budget-summary").hidden = local;
    if (local) {
      $("advanced-controls").hidden = true;
      $("controls-toggle").setAttribute("aria-expanded", "false");
    }
    const banner = $("mode-banner");
    banner.className = mode === "live" ? "badge badge-live" : "badge badge-fixture";
    banner.textContent = local ? "Supplied text" : mode === "live" ? "Live search" : "Synthetic fixture";
    syncSidebarActive();
  }

  function setScenario(scenario) {
    if (!VALID_SCENARIOS.includes(scenario)) {
      return;
    }
    state.scenario = scenario;
    $("scenario-select").value = scenario;
    if (state.mode === "fixture") {
      $("mode-banner").textContent = "Synthetic fixture";
    }
    syncSidebarActive();
  }

  function syncSidebarActive() {
    const buttons = document.querySelectorAll(".sample-btn");
    for (const btn of buttons) {
      const match = state.mode === "fixture" && btn.dataset.scenario === state.scenario;
      btn.classList.toggle("sample-active", match);
      btn.setAttribute("aria-current", match ? "true" : "false");
    }
  }

  // Mobile sidebar open/close
  function openSidebar() {
    $("sidebar").classList.add("sidebar-open");
    $("sidebar-backdrop").hidden = false;
    $("sidebar-open").setAttribute("aria-expanded", "true");
  }

  function closeSidebar() {
    $("sidebar").classList.remove("sidebar-open");
    $("sidebar-backdrop").hidden = true;
    $("sidebar-open").setAttribute("aria-expanded", "false");
  }

  // Health check
  async function checkHealth() {
    if (state.healthController) {
      state.healthController.abort();
    }
    const controller = new AbortController();
    state.healthController = controller;

    const dot = $("health-dot");
    const label = $("health-label");
    const detail = $("health-detail");
    const settingsHealth = $("settings-health-status");

    dot.className = "conn-dot conn-checking";
    label.textContent = "Checking API…";
    detail.textContent = "GET /health";
    settingsHealth.textContent = "Checking GET /health…";

    const started = performance.now();
    try {
      const res = await fetch("/health", {
        method: "GET",
        cache: "no-store",
        credentials: "same-origin",
        signal: controller.signal
      });
      const elapsed = Math.round(performance.now() - started);
      let bodyText = "";
      let liveNote = "";
      try {
        const data = await res.json();
        if (data && typeof data === "object") {
          if (typeof data.live_available === "boolean") {
            $("use-host-wrap").hidden = !data.live_available;
            bodyText = data.live_available ? "server key configured" : "offline ready";
            liveNote = data.live_available ? " · live key configured" : " · no default server key";
          } else if (data.status) {
            bodyText = String(data.status);
          }
        }
      } catch (_) {
        bodyText = "HTTP " + res.status;
      }

      if (res.ok) {
        dot.className = "conn-dot conn-ok";
        label.textContent = "Local server ready";
        detail.textContent = (bodyText || "ok") + " · " + elapsed + " ms";
        settingsHealth.textContent = "Connected (" + res.status + ", " + elapsed + " ms)" + liveNote + " · GET /health";
      } else {
        dot.className = "conn-dot conn-err";
        label.textContent = "API error (" + res.status + ")";
        detail.textContent = bodyText || "GET /health failed";
        settingsHealth.textContent = "Health returned HTTP " + res.status + " (" + elapsed + " ms)";
      }
    } catch (err) {
      if (err && err.name === "AbortError") {
        return;
      }
      dot.className = "conn-dot conn-err";
      label.textContent = "Disconnected";
      detail.textContent = "Cannot reach /health";
      settingsHealth.textContent = "Cannot reach /health on same origin.";
    } finally {
      if (state.healthController === controller) {
        state.healthController = null;
      }
    }
  }

  // Form validation & payload building
  function showFormError(msg) {
    const box = $("form-error");
    if (!msg) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    box.textContent = msg;
    box.hidden = false;
  }

  function buildSearchPayload() {
    const query = $("query-input").value.trim();
    if (codePointLength(query) > 2000) { showFormError("Shorten your question to 2,000 characters."); return null; }
    if (!query) {
      showFormError("Enter a search query to continue.");
      $("query-input").focus();
      return null;
    }

    if (state.mode === "local") {
      const offer = $("offer-text").value.trim();
      if (!offer) {
        showFormError("Paste a plan description or fill the example.");
        $("offer-text").focus();
        return null;
      }
      const documents = [offer, $("terms-text").value.trim()].filter(Boolean);
      const payload = {mode: "local", workflow: "research", query, documents, timeout_ms: 15000};
      if (new TextEncoder().encode(JSON.stringify(documents)).length > 24000) {
        showFormError("Shorten the documents to 24,000 encoded bytes in total.");
        return null;
      }
      showFormError("");
      return payload;
    }
    const publishedAfter = $("published-after-input").value.trim();
    if (publishedAfter && !/^\d{4}-\d{2}-\d{2}$/.test(publishedAfter)) {
      showFormError("Published after must use YYYY-MM-DD format.");
      return null;
    }

    const maxResults = clampInt($("max-results-input").value, 1, 5, 5);
    const maxPages = clampInt($("max-pages-input").value, 1, 5, 5);
    const maxOutputChars = clampInt($("max-output-chars-input").value, 100, 3000, 1800);
    const timeoutMs = clampInt($("timeout-ms-input").value, 1000, 30000, 15000);

    $("max-results-input").value = String(maxResults);
    $("max-pages-input").value = String(maxPages);
    $("max-output-chars-input").value = String(maxOutputChars);
    $("timeout-ms-input").value = String(timeoutMs);
    updateBudgetSummary();

    const payload = {
      query: query,
      mode: state.mode,
      max_results: maxResults,
      max_pages: maxPages,
      max_output_chars: maxOutputChars,
      timeout_ms: timeoutMs
    };

    if (state.mode === "fixture") {
      payload.scenario = state.scenario;
      if (RESEARCH_CASES.includes(state.scenario)) payload.workflow = "research";
    }

    const objective = $("objective-input").value.trim();
    if (objective) {
      payload.objective = objective;
    }

    const claim = $("claim-input").value.trim();
    if (claim) {
      payload.claim = claim;
    }

    const includeDomains = parseDomainList($("include-domains-input").value);
    if (includeDomains.length > 0) {
      payload.include_domains = includeDomains;
    }

    if (state.mode === "live" && $("live-research").checked) {
      const host = $("research-host").value.trim().toLowerCase();
      if (!host || !host.includes(".") || /[^a-z0-9.-]/.test(host)) {
        showFormError("Enter one public hostname, without a path or protocol.");
        $("research-host").focus();
        return null;
      }
      if (publishedAfter) {
        showFormError("Clear the publication date filter. Research pages have no verified publication date.");
        return null;
      }
      payload.workflow = "research";
      payload.include_domains = [host];
      payload.search_provider = $("research-provider").value;
    }

    const excludeDomains = parseDomainList($("exclude-domains-input").value);
    if (excludeDomains.length > 0) {
      payload.exclude_domains = excludeDomains;
    }

    if (publishedAfter) {
      payload.published_after = publishedAfter;
    }

    showFormError("");
    return payload;
  }

  // Render helpers for main workspace
  let elapsedTimer = null;
  function setSearching(isLoading, modeLabel) {
    clearInterval(elapsedTimer);
    $("run-demo").disabled = isLoading;
    const elapsed = $("live-elapsed");
    elapsed.hidden = !isLoading || modeLabel !== "live";
    if (!elapsed.hidden) {
      const start = performance.now();
      const update = () => {
        elapsed.textContent = Math.floor((performance.now() - start) / 1000) + " s elapsed · Calls already sent may incur charges.";
      };
      update();
      elapsedTimer = setInterval(update, 1000);
    }
    if (link) syncConnection();
    $("search-submit").disabled = isLoading;
    $("search-cancel").hidden = !isLoading;
    $("loading-state").hidden = !isLoading;
    if (isLoading) {
      $("loading-title").textContent =
        modeLabel === "local" ? "Reviewing supplied text…" : modeLabel === "live"
          ? "Waiting for Produck MCP…"
          : "Running synthetic fixture search (" + state.scenario + ")…";
    }
  }

  function showStatePanel(kind, title, description, actions) {
    const panel = $("state-panel");
    const iconBox = $("state-icon");
    clearNode(iconBox);
    iconBox.className = "state-icon";

    if (kind === "error") {
      iconBox.classList.add("state-icon-err");
      iconBox.appendChild(
        makeSvg([
          { tag: "circle", attrs: { cx: 12, cy: 12, r: 9 } },
          { tag: "path", attrs: { d: "M15 9l-6 6M9 9l6 6" } }
        ], 20)
      );
    } else if (kind === "warn") {
      iconBox.classList.add("state-icon-warn");
      iconBox.appendChild(
        makeSvg([
          { tag: "path", attrs: { d: "M12 3l9 16H3L12 3z" } },
          { tag: "path", attrs: { d: "M12 10v4M12 17h.01" } }
        ], 20)
      );
    } else {
      iconBox.appendChild(
        makeSvg([
          { tag: "circle", attrs: { cx: 11, cy: 11, r: 7 } },
          { tag: "path", attrs: { d: "M20 20l-3.5-3.5M8.5 11h5" } }
        ], 20)
      );
    }

    $("state-title").textContent = title;
    $("state-desc").textContent = description;

    const actionsBox = $("state-actions");
    clearNode(actionsBox);
    if (Array.isArray(actions)) {
      for (const act of actions) {
        const btn = el("button", "btn " + (act.primary ? "btn-primary" : "btn-quiet") + " btn-sm", act.label);
        btn.type = "button";
        btn.addEventListener("click", act.onClick);
        actionsBox.appendChild(btn);
      }
    }

    panel.hidden = false;
  }

  function hideStatePanel() {
    $("state-panel").hidden = true;
  }

  function updateJsonButtonsEnabled(enabled) {
    $("top-copy-json").disabled = !enabled;
    $("top-download-json").disabled = !enabled;
  }

  function renderSummaryAndAlerts(data) {
    const strip = $("summary-strip");
    strip.hidden = false;

    const status = data.status || "failed";
    const statusBadge = $("status-badge");
    statusBadge.className = statusBadgeClass(status);
    statusBadge.textContent = "status: " + status;

    const mode = data.mode || state.mode;
    const modeBadge = $("summary-mode-badge");
    modeBadge.className = mode === "fixture" ? "badge badge-fixture" : "badge badge-live";
    modeBadge.textContent = mode === "local" ? "pasted · no provider" : mode === "fixture" ? "fixture · synthetic" : "live";

    const evCount = Array.isArray(data.evidence) ? data.evidence.length : 0;
    $("summary-count").textContent = evCount + (evCount === 1 ? " passage" : " passages");

    // Request ID chip
    if (data.request_id) {
      $("request-id-value").textContent = String(data.request_id);
      $("request-id-chip").hidden = false;
    } else {
      $("request-id-chip").hidden = true;
    }

    // Usage metrics
    const usage = data.usage && typeof data.usage === "object" ? data.usage : {};
    $("metric-elapsed").textContent =
      typeof usage.elapsed_ms === "number" ? usage.elapsed_ms + " ms" : "—";
    $("metric-calls").textContent =
      typeof usage.calls === "number" ? String(usage.calls) : "—";
    $("metric-output").textContent =
      typeof usage.output_chars === "number" ? usage.output_chars + " ch" : "—";
    $("metric-input").textContent =
      typeof usage.input_chars === "number" ? usage.input_chars + " ch" : "—";
    $("metric-cost").textContent =
      typeof usage.cost_usd === "number" ? "$" + usage.cost_usd.toFixed(4) : "n/a";

    // Warnings & failures
    const warnings = Array.isArray(data.warnings) ? data.warnings.slice() : [];
    if (data.query_truncated) warnings.push("The response shortens the displayed query. Search used the full input.");
    if (data.response_truncated) warnings.push("Some results or details were omitted to fit the response limit.");
    const failures = Array.isArray(data.failures) ? data.failures : [];

    const warnBox = $("warnings-box");
    const warnList = $("warnings-list");
    clearNode(warnList);
    if (warnings.length > 0) {
      for (const w of warnings) {
        warnList.appendChild(el("li", "", String(w)));
      }
      warnBox.hidden = false;
    } else {
      warnBox.hidden = true;
    }

    const failBox = $("failures-box");
    const failList = $("failures-list");
    clearNode(failList);
    if (failures.length > 0) {
      for (const f of failures) {
        const li = document.createElement("li");
        if (f && typeof f === "object") {
          if (f.url) {
            li.appendChild(el("span", "failure-url", String(f.url)));
          }
          li.appendChild(document.createTextNode(f.reason ? String(f.reason) : "Unknown failure"));
        } else {
          li.textContent = String(f);
        }
        failList.appendChild(li);
      }
      failBox.hidden = false;
    } else {
      failBox.hidden = true;
    }

    $("alerts-stack").hidden = warnings.length === 0 && failures.length === 0;
  }

  function renderEvidenceUrl(container, rawUrl) {
    if (rawUrl === "proofsearch://document/1" || rawUrl === "proofsearch://document/2") {
      container.append(el("span", "", "Supplied document " + rawUrl.slice(-1)));
      return;
    }
    const valid = safeHttpUrl(rawUrl);
    if (valid) {
      const a = document.createElement("a");
      a.href = valid;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = rawUrl;
      a.addEventListener("click", function (ev) {
        ev.stopPropagation();
      });
      container.appendChild(a);
    } else {
      const span = el("span", "", rawUrl || "(no url)");
      container.appendChild(span);
      if (rawUrl) {
        const note = el("span", "badge badge-warn", "non-http URL inert");
        container.appendChild(document.createTextNode(" "));
        container.appendChild(note);
      }
    }
  }

  // A portable record binds each exact passage to its normalized snapshot.
  // File checks run entirely in this browser and never dereference source URLs.
  async function sha256(text) {
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
    return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
  }

  async function checkBundle(bundle) {
    if (!crypto.subtle) throw new Error("Use HTTPS or localhost to verify files.");
    if (bundle?.format !== "proofsearch-evidence-v1" || !Array.isArray(bundle.records)
        || bundle.records.length < 1 || bundle.records.length > 5) {
      throw new Error("Expected a ProofSearch bundle with 1–5 records.");
    }
    const seen = new Set();
    for (const [i, row] of bundle.records.entries()) {
      const ev = row?.evidence, text = row?.snapshot;
      const fail = () => { throw new Error("Record " + (i + 1) + " failed the snapshot or passage check."); };
      if (!ev || typeof text !== "string" || text.length > 200000 || typeof ev.url !== "string"
          || ev.offset_unit !== "unicode_code_points" || ev.normalization_version !== "nfc-lines-v1"
          || !Number.isInteger(ev.start) || !Number.isInteger(ev.end)
          || ev.start < 0 || ev.end <= ev.start || seen.has(ev.id)) fail();
      const chars = Array.from(text);
      const normalized = text.normalize("NFC").replace(/\r\n?/g, "\n").split("\n")
        .map(line => line.replace(/[\p{White_Space}\u001c-\u001f]+/gu, " ").replace(/^ | $/g, ""))
        .join("\n").replace(/^\n+|\n+$/g, "");
      if (chars.length > 100000 || ev.end > chars.length || normalized !== text
          || chars.slice(ev.start, ev.end).join("") !== ev.passage) fail();
      const digest = await sha256(text);
      const source = "src_" + (await sha256(ev.url)).slice(0, 24);
      const id = "ev_" + (await sha256([source, digest, ev.start, ev.end].join("\n"))).slice(0, 32);
      if (digest !== ev.snapshot_digest || source !== ev.source_id || id !== ev.id) fail();
      seen.add(id);
    }
    if ("findings" in bundle) {
      if (!Array.isArray(bundle.findings) || bundle.findings.length > 20) throw new Error("Invalid findings list.");
      for (const f of bundle.findings) {
        const row = bundle.records.find(r => r.evidence.id === f?.evidence_id);
        if (!row || !Number.isInteger(f.start) || !Number.isInteger(f.end)
            || f.start < row.evidence.start || f.end > row.evidence.end || f.start >= f.end
            || Array.from(row.snapshot).slice(f.start, f.end).join("") !== f.quote) {
          throw new Error("A review quote failed its evidence check.");
        }
      }
    }
    return seen.size;
  }

  function resetAudit() {
    $("quote-audit").hidden = true;
    $("quote-audit").open = false;
    $("audit-lines").value = "";
    $("audit-lines").oninput = null;
    clearNode($("audit-report"));
  }

  function enableAudit(records) {
    $("quote-audit").hidden = false;
    $("audit-lines").oninput = event => {
      const report = $("audit-report");
      clearNode(report);
      const lines = event.target.value.split("\n").filter(line => line.trim());
      if (lines.length > 20) {
        report.appendChild(el("li", "bundle-failed", "Too many quotes. Check up to 20 at once."));
        return;
      }
      for (const line of lines) {
        const spans = [];
        records.forEach(({evidence}, i) => {
          const pos = evidence.passage.indexOf(line);
          if (pos === -1) return;
          const start = evidence.start + codePointLength(evidence.passage.slice(0, pos));
          spans.push("Record " + (i + 1) + " [" + start + ", " + (start + codePointLength(line)) + ")");
        });
        report.appendChild(el("li", spans.length ? "bundle-ok" : "bundle-failed",
          spans.length ? "Exact · " + spans.join(" · ") : "Absent from returned passages"));
      }
    };
  }

  async function bundleAction(file) {
    resetAudit();
    const output = $("bundle-status"), search = state.searchResponse;
    const save = $("bundle-save"), check = $("bundle-check");
    save.disabled = check.disabled = true;
    output.textContent = file ? "Checking locally…" : "Collecting snapshots…";
    output.className = "";
    try {
      let bundle;
      if (file) {
        if (file.size > 4000000) throw new Error("File exceeds 4 MB.");
        bundle = JSON.parse(await file.text());
      } else {
        const records = [];
        for (const evidence of search.evidence) {
          if (state.searchResponse !== search) throw new Error("Search changed. Save the new results.");
          const response = await fetch("/v1/evidence/" + encodeURIComponent(evidence.id),
            {cache: "no-store", signal: AbortSignal.timeout(10000)});
          if (!response.ok) throw new Error("Snapshot unavailable. Run the search again.");
          const {snapshot} = await response.json();
          records.push({evidence, snapshot});
        }
        bundle = {format: "proofsearch-evidence-v1", mode: search.mode, status: search.status, records};
        if (search.review) bundle.findings = search.review.findings;
      }
      const n = await checkBundle(bundle);
      if (!file) {
        if (state.searchResponse !== search) throw new Error("Search changed. Save the new results.");
        downloadJson(bundle, "proofsearch-evidence.json");
      }
      if (state.searchResponse !== search) return;
      enableAudit(bundle.records);
      output.className = "bundle-ok";
      output.textContent = (file ? "File checked" : "Bundle ready") + " · " + n + "/" + n
        + " passages match their snapshots and IDs. "
        + (bundle.findings ? bundle.findings.length + " review quotes checked. " : "")
        + "Origin and claim support remain unverified.";
    } catch (err) {
      output.className = "bundle-failed";
      output.textContent = err instanceof SyntaxError ? "Invalid JSON file." : err.message;
    } finally {
      check.disabled = false;
      save.disabled = !state.evidenceList.length;
    }
  }

  function renderEvidenceCards(evidence) {
    $("bundle-save").disabled = !evidence.length || $("bundle-check").disabled;
    const highest = Math.max(Number.EPSILON, ...evidence.map(ev => Number.isFinite(ev.score) ? ev.score : 0));
    const list = $("evidence-list");
    clearNode(list);

    if (!evidence.length) {
      $("results-header").hidden = true;
      return;
    }

    $("results-header").hidden = false;

    evidence.forEach(function (item, idx) {
      const li = document.createElement("li");
      const card = el("article", "evidence-card");
      card.setAttribute("data-index", String(idx));
      card.setAttribute("tabindex", "0");
      card.setAttribute("aria-label", "Evidence " + (idx + 1) + ": " + (item.title || item.id));
      if (idx === state.selectedIndex) {
        card.classList.add("card-selected");
      }

      // Top header row
      const top = el("div", "card-top");
      const heading = el("div", "card-heading");
      const titleRow = el("div", "card-title-row");
      titleRow.appendChild(el("span", "card-rank", "#" + (idx + 1)));
      titleRow.appendChild(el("h3", "card-title", item.title || item.id || "Untitled source"));
      heading.appendChild(titleRow);

      const urlRow = el("div", "card-url");
      renderEvidenceUrl(urlRow, item.url);
      heading.appendChild(urlRow);
      top.appendChild(heading);

      // Score box using semantic <meter> (no inline CSS)
      const hasScore = typeof item.score === "number" && Number.isFinite(item.score);
      const scoreVal = hasScore ? item.score : 0;
      const clampedScore = Math.max(0, Math.min(1, scoreVal / highest));
      const scoreBox = el("div", "card-score-box");
      scoreBox.appendChild(el("span", "score-value", hasScore ? scoreVal.toFixed(2) : "—"));
      if (hasScore) {
        const meter = document.createElement("meter");
        meter.className = "score-meter";
        meter.min = 0;
        meter.max = 1;
        meter.value = clampedScore;
        meter.title = "Relevance relative to the top result · raw score " + scoreVal;
        scoreBox.appendChild(meter);
      }
      top.appendChild(scoreBox);
      card.appendChild(top);

      // Badges row (source type, access, freshness, untrusted, flags)
      const badges = el("div", "card-badges");
      if (item.retrieval_mode) {
        badges.appendChild(
          el("span", item.retrieval_mode === "fixture" ? "badge badge-fixture" : "badge badge-neutral", item.retrieval_mode)
        );
      }
      if (item.access_status) {
        badges.appendChild(el("span", statusBadgeClass(item.access_status), "access: " + item.access_status));
      }
      if (item.freshness) {
        badges.appendChild(el("span", statusBadgeClass(item.freshness), item.freshness));
      }
      badges.appendChild(el("span", "badge badge-untrusted", "untrusted"));
      if (item.truncated) {
        badges.appendChild(el("span", "badge badge-warn", "truncated"));
      }
      if (Array.isArray(item.flags)) {
        for (const flag of item.flags) {
          badges.appendChild(el("span", flagBadgeClass(flag), String(flag)));
        }
      }
      card.appendChild(badges);

      // Exact highlighted passage (strictly via textContent inside <mark>)
      const quote = el("blockquote", "card-passage");
      const mark = el("mark", "hl-mark", typeof item.passage === "string" ? item.passage : "");
      quote.appendChild(mark);
      card.appendChild(quote);

      // Footer metadata
      const metaRow = el("div", "card-meta-row");
      const metaItems = el("div", "card-meta-items");

      if (item.provider) {
        metaItems.appendChild(el("span", "meta-chip", item.provider));
      }
      const pubDate = formatDateShort(item.published_at);
      if (pubDate) {
        metaItems.appendChild(el("span", "meta-chip", "pub " + pubDate));
      }
      const retDate = formatDateShort(item.retrieved_at);
      if (retDate) {
        metaItems.appendChild(el("span", "meta-chip", "ret " + retDate));
      }
      if (Number.isInteger(item.start) && Number.isInteger(item.end)) {
        metaItems.appendChild(el("span", "meta-chip", "[" + item.start + ", " + item.end + ") cp"));
      }
      if (item.locator) {
        metaItems.appendChild(el("span", "meta-chip", item.locator));
      }
      if (item.snapshot_digest) {
        metaItems.appendChild(el("span", "meta-chip", formatDigestShort(item.snapshot_digest)));
      }
      metaRow.appendChild(metaItems);

      const inspectBtn = el("button", "inspect-cta", "Inspect snapshot →");
      inspectBtn.type = "button";
      inspectBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        openInspector(idx);
      });
      metaRow.appendChild(inspectBtn);

      card.appendChild(metaRow);

      // Selecting card opens inspector unless user dragged a text selection
      card.addEventListener("click", function () {
        const sel = window.getSelection();
        if (sel && sel.toString().length > 0) {
          return;
        }
        openInspector(idx);
      });

      card.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openInspector(idx);
        }
      });

      li.appendChild(card);
      list.appendChild(li);
    });
  }

  function highlightSelectedCard() {
    const cards = document.querySelectorAll(".evidence-card");
    for (const c of cards) {
      const idx = Number.parseInt(c.getAttribute("data-index") || "-1", 10);
      c.classList.toggle("card-selected", idx === state.selectedIndex);
    }
  }

  function cancelSearch() {
    if (!state.searchController) return;
    state.searchController.abort();
    if (state.searchCancellationToken) {
      fetch('/v1/search/cancel', {
        method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cancellation_token: state.searchCancellationToken })
      }).catch(function () { /* The server deadline remains in force. */ });
    }
  }

  function parseMonthlyCents(value) {
    const match = String(value || "").match(/^\$(\d+)(?:\.(\d{1,2}))?$/);
    if (!match) return null;
    const whole = Number(match[1]);
    const cents = Number((match[2] || "").padEnd(2, "0"));
    const total = whole * 100 + cents;
    return Number.isSafeInteger(total) ? total : null;
  }

  function formatCents(cents) {
    return "$" + Math.floor(cents / 100).toLocaleString("en-US") + "." + String(cents % 100).padStart(2, "0");
  }

  function compareFlexible(rate, months, scheduled, termMonths) {
    const cents = parseMonthlyCents("$" + rate.trim());
    if (cents === null || cents <= 0 || cents > 99999999) return null;
    const flexible = cents * months;
    const gap = scheduled - flexible;
    const breakEven = Math.ceil(scheduled / cents);
    const outcome = gap === 0 ? "Same scheduled cost." :
      formatCents(Math.abs(gap)) + (gap > 0 ? " less than the full term." : " more than the full term.");
    return "Flexible plan at " + formatCents(cents) + "/month for " + months + " months: "
      + formatCents(flexible) + ". " + outcome + " " + (breakEven > termMonths ? "Stays below the fixed total through month " + termMonths + "."
        : breakEven ? "Reaches or exceeds the fixed total in month " + breakEven + "." : "");
  }

  function renderWhatIf(container, monthlyCents, termMonths) {
    container.append(el("h3", "whatif-title", "Cancellation what-if"),
      el("p", "whatif-copy", "Scheduled base billing only. The actual exit fee is unknown."));
    const controls = el("div", "whatif-controls");
    const label = el("label", "whatif-label", "Months paid");
    label.htmlFor = "months-paid";
    const input = el("input", "whatif-input");
    input.id = "months-paid";
    input.type = "number";
    input.required = true;
    input.min = "0";
    input.max = String(termMonths);
    input.step = "1";
    input.value = String(Math.min(4, termMonths));
    input.setAttribute("inputmode", "numeric");
    input.setAttribute("aria-describedby", "whatif-caution");
    label.append(input);
    controls.append(label);
    const amounts = el("div", "whatif-amounts");
    amounts.setAttribute("aria-live", "polite");
    const paid = el("div", "whatif-amount");
    paid.append(el("span", "whatif-caption", "Paid base"), el("strong", "", ""));
    paid.lastChild.id = "paid-base";
    const remaining = el("div", "whatif-amount");
    remaining.append(el("span", "whatif-caption", "Remaining scheduled base"), el("strong", "", ""));
    remaining.lastChild.id = "remaining-base";
    amounts.append(paid, remaining);
    container.append(controls, amounts,
      el("p", "whatif-caution", "This does not establish a refund, proration, or contractual exit fee."));
    const alternative = el("div", "plan-compare");
    const rateLabel = el("label", "whatif-label", "Flexible alternative ($/mo)");
    const rate = el("input", "whatif-input");
    rate.type = "text";
    rate.inputMode = "decimal";
    rate.id = "flex-rate";
    rate.maxLength = 9;
    rate.autocomplete = "off";
    rate.placeholder = "e.g. 25";
    rateLabel.append(rate);
    const comparison = el("output", "comparison-output");
    comparison.id = "comparison-output";
    comparison.setAttribute("for", "months-paid flex-rate");
    alternative.append(rateLabel, comparison);
    container.append(alternative);
    const caution = container.querySelector(".whatif-caution");
    caution.id = "whatif-caution";
    const update = () => {
      const monthsPaid = input.valueAsNumber;
      const valid = input.validity.valid && Number.isInteger(monthsPaid);
      input.setAttribute("aria-invalid", String(!valid));
      const compared = compareFlexible(rate.value, monthsPaid, monthlyCents * termMonths, termMonths);
      const filled = Boolean(rate.value.trim());
      rate.setCustomValidity(filled && !compared ? "Use a positive dollar amount with up to two decimals." : "");
      comparison.textContent = !valid ? "" : !filled
        ? "Enter another monthly price to compare the same usage period with the full commitment."
        : compared || rate.validationMessage;
      caution.textContent = valid ? "Refunds, proration and exit fees depend on the contract."
        : "Enter a whole number from 0 to " + termMonths + ".";
      if (!valid) {
        $("paid-base").textContent = $("remaining-base").textContent = "—";
        return;
      }
      $("paid-base").textContent = formatCents(monthlyCents * monthsPaid);
      $("remaining-base").textContent = formatCents(monthlyCents * (termMonths - monthsPaid));
    };
    input.addEventListener("input", update);
    rate.addEventListener("input", update);
    update();
  }

  function downloadReviewMemo() {
    const data = state.searchResponse;
    if (!data || !data.review) return;
    const review = data.review;
    const lines = [
      "ProofSearch reviewer memo",
      "Mode: " + (data.mode === "local" ? "User-supplied text" : data.mode === "fixture" ? "Synthetic fixture" : "Live research"),
      "Search status: " + String(data.status || "unknown"),
      "Query: " + String(data.query || ""),
      "Review state: " + String(review.state || "unknown"),
      "Summary: " + String(review.summary || ""),
      "",
      "Cited wording"
    ];
    const evidenceById = new Map((data.evidence || []).map(item => [item.id, item]));
    for (const finding of review.findings || []) {
      const evidence = evidenceById.get(finding.evidence_id);
      lines.push("- [" + String(finding.kind || "finding") + "] “" + String(finding.quote || "") + "”");
      lines.push("  Source: " + String(evidence?.url || "Unavailable"));
      lines.push("  Snapshot digest: " + String(evidence?.snapshot_digest || "Unavailable"));
      lines.push("  Snapshot offsets: " + String(finding.start) + "–" + String(finding.end));
    }
    if (!(review.findings || []).length) lines.push("- No cited wording was returned.");
    if (data.next_step) {
      const step = data.next_step;
      lines.push("", "Suggested next step", (interests[step.topic] || "Clarify focus") + " · " + step.action);
      if (step.question) lines.push(step.question);
    }
    lines.push("", "Requested issue coverage");
    if (Array.isArray(review.coverage) && review.coverage.length) {
      for (const item of review.coverage) {
        if (!item || typeof item !== "object") continue;
        const hasCitation = typeof item.evidence_id === "string" && evidenceById.has(item.evidence_id);
        lines.push("- " + String(item.label || "Issue") + ": " + (hasCitation ? "Cited wording returned" : "No cited wording"));
      }
    } else {
      lines.push("- No issue checklist was supplied.");
    }
    if (review.calculation) {
      const input = $("months-paid");
      if (!input || !input.reportValidity()) return;
      const monthsPaid = input.valueAsNumber;
      const monthlyCents = parseMonthlyCents(review.calculation.monthly);
      const term = Number(review.calculation.months);
      if (monthlyCents !== null && Number.isInteger(monthsPaid) && Number.isInteger(term)) {
        lines.push("", "Illustrative scenario amounts");
        lines.push("- Full scheduled base: " + review.calculation.minimum);
        const rate = $("flex-rate");
        if (rate && !rate.reportValidity()) return;
        if (rate?.value.trim()) {
          lines.push("- User-entered comparison, assuming flexible billing stops after the months paid and no other fees.");
          lines.push("- " + compareFlexible(rate.value, monthsPaid, monthlyCents * term, term));
        }
        lines.push("- Scheduled base rate: " + String(review.calculation.monthly) + " × " + term + " months");
        lines.push("- Months paid: " + monthsPaid + " · paid base: " + formatCents(monthlyCents * monthsPaid));
        lines.push("- Remaining scheduled base: " + formatCents(monthlyCents * Math.max(0, term - monthsPaid)));
      }
    }
    const open = (review.coverage || []).filter(item => !item || typeof item.evidence_id !== "string" || !evidenceById.has(item.evidence_id));
    lines.push("", "Cautions", "- Exact quotations and scheduled base amounts do not establish applicability, claim support, refunds, proration, or actual exit fees.");
    lines.push("", "Suggested next question");
    lines.push(open.length
      ? "Which governing terms and exceptions resolve these open issues: " + open.map(item => String(item?.label || "unspecified issue")).join(", ") + "?"
      : "Which governing terms and exceptions apply to this account and effective date?");
    const blob = new Blob([lines.join("\n") + "\n"], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "proofsearch-reviewer-memo.txt";
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast("Downloaded reviewer memo");
  }

  const interests = {price:"Recurring price", term:"Minimum commitment", cancel:"Cancellation",
    refund:"Refund", fees:"Extra fees", renewal:"Renewal", exceptions:"Exceptions"};
  function renderAgent(data, statusText = "") {
    const panel = $("agent-panel"), step = data.next_step;
    panel.hidden = !step;
    if (!step) return;
    const described = interests[step.topic] || "Choose a topic";
    $("agent-focus").textContent = described;
    $("agent-source").textContent = step.source === "feedback" ? "From your feedback" :
      step.source === "mlp" ? "Neural topic model" : "Low signal";
    const action = $("agent-action");
    const itemIndex = data.evidence.findIndex(e => e.id === step.evidence_id);
    const selected = data.evidence[itemIndex];
    const span = selected && sliceByCodePoints(selected.passage,step.start-selected.start,step.end-selected.start);
    const inspect = step.action === "inspect" && span?.validRange;
    $("agent-advice").textContent = inspect ? "Check this passage against the saved source before relying on it." :
      step.action === "compare" ? "The terms conflict. Compare the documents before choosing a rate." :
      step.action === "request" && step.question ? step.question :
      step.action === "retry" ? "Check the failed or shortened response before trying again." :
      "Choose a more specific topic or ask one question at a time.";
    action.hidden = !inspect && !(step.action === "request" && step.question) && step.action !== "compare";
    action.textContent = inspect ? "Inspect wording ↗" : step.action === "compare" ? "Compare passages" : "Copy question";
    action.onclick = () => {
      if (data !== state.searchResponse) return;
      if (inspect) {
        openInspector(itemIndex);
        switchDrawerTab("inspect");
        $("cite-quote").value = span.match;
        $("cite-start").value = step.start;
        $("cite-end").value = step.end;
        $("override-fields").hidden = $("override-quick-actions").hidden = false;
        $("override-toggle").setAttribute("aria-expanded","true");
        updateQuoteCodePointCount();
      } else if (step.action === "compare") {
        $("review-findings").scrollIntoView({block:"center"});
      } else copyText(step.question, "Follow-up question");
    };
    const select = $("coach-topic"), button = $("coach-save"), reset = $("coach-reset");
    const note = $("coach-note");
    select.value = step.topic || "";
    select.disabled = button.disabled = reset.disabled = false;
    reset.hidden = !step.lessons;
    $("coach-details").open = Boolean(statusText);
    $("coach-count").textContent = step.lessons ? " · " + step.lessons + " saved" : "";
    note.textContent = statusText;
    const saveExample = $("coach-export");
    saveExample.hidden = step.source !== "feedback" || data.query_truncated || codePointLength(data.query)>500;
    saveExample.onclick = () => {
      if (state.searchResponse !== data || !step.topic) return;
      const url = URL.createObjectURL(new Blob([JSON.stringify({query:data.query,topic:step.topic}) + "\n"],
        {type:"application/x-ndjson"}));
      const a = el("a");
      a.href = url;
      a.download = "reviewed-topic.jsonl";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url),1000);
    };
    async function teach(topic) {
      if (!topic || !data.request_id) { note.textContent = "Select a topic first."; return; }
      select.disabled = button.disabled = reset.disabled = true;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 5000);
      try {
        const res = await fetch("/v1/coach", {method:"POST",credentials:"same-origin",signal:controller.signal,
          headers:{"Content-Type":"application/json"},body:JSON.stringify({request_id:data.request_id,topic})});
        const update = await res.json();
        if (data !== state.searchResponse) return;
        if (!res.ok) { note.textContent = update.error || "Could not save this correction."; return; }
        data.next_step = update;
        renderAgent(data, topic === "reset" ? "Session feedback cleared." :
          "Saved for similar questions in this session. No provider calls.");
      } catch (_) {
        if (state.searchResponse === data) note.textContent = "Update unconfirmed. Check the connection.";
      } finally {
        clearTimeout(timeout);
        if (data === state.searchResponse) select.disabled = button.disabled = reset.disabled = false;
      }
    }
    button.onclick = () => teach(select.value);
    reset.onclick = () => teach("reset");
  }

  function renderReview(data) {
    const panel = $("review-panel"), review = data.review;
    panel.hidden = !review;
    if (!review) return;
    const synthetic = data.mode === "fixture";
    $("review-origin").textContent = data.mode === "local" ? "Decision review  /  Supplied text" : synthetic ? "Decision review  /  Synthetic case" : "Decision review  /  Live search";
    $("review-title").textContent = ({
      review_required: "Check the terms before deciding",
      conflict: "Different terms found",
      insufficient: "Insufficient evidence",
      evidence_found: "Relevant language found"
    })[review.state] || "Inspect the evidence";
    $("review-summary").textContent = review.summary;
    const math = $("review-math"), calc = review.calculation;
    math.hidden = !calc;
    clearNode(math);
    if (calc) {
      math.append(el("span", "", "Illustrative base cost"), el("strong", "", calc.minimum),
        el("span", "", calc.monthly + " × " + calc.months + " months"));
    }
    const list = $("review-findings");
    let whatIf = $("review-whatif");
    if (!whatIf) {
      whatIf = el("section", "review-whatif");
      whatIf.id = "review-whatif";
      whatIf.setAttribute("aria-label", "Cancellation what-if calculator");
      panel.insertBefore(whatIf, list);
    }
    clearNode(whatIf);
    const monthlyCents = calc ? parseMonthlyCents(calc.monthly) : null;
    const termMonths = calc && Number.isSafeInteger(Number(calc.months)) ? Number(calc.months) : 0;
    const showWhatIf = Boolean(calc && monthlyCents !== null && termMonths >= 0 &&
      termMonths <= 1200 && Number.isSafeInteger(monthlyCents * termMonths) &&
      review.state !== "conflict" && review.state !== "insufficient");
    whatIf.hidden = !showWhatIf;
    if (showWhatIf) renderWhatIf(whatIf, monthlyCents, termMonths);
    clearNode(list);
    let coverageList = $("review-coverage");
    if (!coverageList) {
      coverageList = el("section", "review-coverage");
      coverageList.id = "review-coverage";
      coverageList.setAttribute("aria-label", "Requested issue coverage");
      panel.insertBefore(coverageList, list);
    }
    clearNode(coverageList);
    const grouped = new Map();
    for (const row of review.findings) {
      const key = [row.evidence_id, row.start, row.end].join("/");
      if (!grouped.has(key)) grouped.set(key, {...row});
      else grouped.get(key).kind += " + " + row.kind;
    }
    for (const finding of grouped.values()) {
      const index = data.evidence.findIndex(item => item.id === finding.evidence_id);
      if (index < 0) continue;
      const button = el("button", "finding-link");
      button.type = "button";
      button.dataset.findingKey = [finding.evidence_id, finding.start, finding.end].join("/");
      button.append(el("span", "finding-kind", finding.kind.replaceAll("_", " ")),
        el("span", "finding-quote", finding.quote), el("span", "finding-source", "Source " + (index + 1) + " ↗"));
      button.addEventListener("click", () => {
        openInspector(index);
        switchDrawerTab("inspect");
        $("cite-quote").value = finding.quote;
        $("cite-start").value = finding.start;
        $("cite-end").value = finding.end;
        $("override-fields").hidden = $("override-quick-actions").hidden = false;
        $("override-toggle").setAttribute("aria-expanded", "true");
        updateQuoteCodePointCount();
      });
      list.append(button);
    }
    if (Array.isArray(review.coverage)) {
      const heading = el("h3", "coverage-title", "Requested issue checklist");
      coverageList.append(heading);
      const items = el("ul", "coverage-list");
      for (const item of review.coverage) {
        if (!item || typeof item.label !== "string") continue;
        const match = typeof item.evidence_id === "string"
          ? [...list.querySelectorAll(".finding-link")].find(button => {
              const finding = grouped.get(button.dataset.findingKey);
              return finding && finding.evidence_id === item.evidence_id &&
                Number.isInteger(item.start) && item.start === finding.start;
            })
          : null;
        const row = el("li", match ? "coverage-item coverage-cited" : "coverage-item coverage-open");
        const stateLabel = el("span", "coverage-state", match ? "Cited wording" : "No cited wording");
        row.append(el("span", "coverage-label", item.label), stateLabel);
        if (match) {
          const finding = grouped.get(match.dataset.findingKey);
          const link = el("button", "coverage-link", finding.quote);
          link.type = "button";
          link.setAttribute("aria-label", "Inspect cited wording for " + item.label);
          link.addEventListener("click", () => match.click());
          row.append(link);
        }
        items.append(row);
      }
      if (items.childElementCount) {
        const count = items.querySelectorAll(".coverage-cited").length;
        heading.textContent += " · " + count + "/" + items.childElementCount + " cited";
        coverageList.append(items);
        if (data.mode === "live" && count < items.childElementCount) {
          const topics = [...items.querySelectorAll(".coverage-open .coverage-label")].map(n => n.textContent);
          const followUp = el("button", "link-btn", "Prepare a follow-up for missing terms");
          followUp.type = "button";
          followUp.addEventListener("click", () => {
            const field = $("query-input");
            field.value = (topics.join(", ") + " — " + data.query).slice(0, 500);
            field.focus();
            field.select();
            showToast("Draft only. Check the question and host before running another search.");
          });
          coverageList.append(followUp);
        }
      }
      else coverageList.append(el("p", "coverage-empty", "No requested issues were listed."));
    } else {
      coverageList.append(el("p", "coverage-empty", "No issue checklist was supplied for this review."));
    }
    $("trace-label").textContent = data.mode === "local" ? "Document review · no provider calls" : synthetic ? "Simulated steps · no API calls" : "Produck MCP · execution trace";
    const traceBar = $("trace-label").parentElement;
    let memoButton = $("review-memo-save");
    if (!memoButton) {
      memoButton = el("button", "link-btn", "Download reviewer memo");
      memoButton.id = "review-memo-save";
      memoButton.type = "button";
      memoButton.addEventListener("click", downloadReviewMemo);
      traceBar.append(memoButton);
    }
    const trace = $("review-trace");
    clearNode(trace);
    for (const step of data.trace || []) {
      const li = el("li", "trace-step");
      li.append(el("span", "trace-phase", step.phase), el("b", "", step.provider),
        el("span", step.status === "ok" ? "trace-ok" : "trace-warn",
           step.status + (synthetic ? "" : " · " + step.elapsed_ms + " ms")),
        el("span", "trace-detail", step.detail || step.route || ""));
      trace.append(li);
    }
    if (!trace.childElementCount) trace.append(el("li", "trace-step", "No completed steps recorded."));
  }

  // The opaque handle lives in this tab only. Never put it in URLs or exports.
  let link = null, expiryTimer = null, pendingProbe = null;
  function paintRoutes(routes) {
    for (const name of ["tavily", "exa", "firecrawl"]) {
      const badge = $("route-" + name);
      badge.textContent = !routes ? "Unchecked" : routes[name] ? "Ready" : "Unavailable";
      badge.dataset.ready = routes ? String(routes[name]) : "";
    }
  }

  function linkMessage(text, failed = false) {
    $("connection-report").textContent = text;
    $("connection-report").classList.toggle("problem", failed);
  }

  function syncConnection() {
    const ready = Boolean(link);
    $("connection-entry").hidden = ready;
    $("connect-copy").hidden = ready;
    $("connection-title").textContent = ready ? "Produck MCP connected" : "Connect Produck MCP";
    $("connect-label").textContent = ready ? "Produck · " + link.remaining + " left" : "Connect Produck";
    $("connect-open").classList.toggle("connected", ready);
    $("test-connection").hidden = $("connect-key").hidden = ready;
    $("disconnect-key").hidden = $("connection-demo").hidden = !ready;
    $("connection-demo").disabled = !ready || !link.remaining || !link.routes.firecrawl ||
      !(link.routes.tavily || link.routes.exa) || Boolean(state.searchController);
    paintRoutes(link?.routes);
    const text = ready ? "Routes checked. " + link.remaining + " searches left until " +
      new Date(link.expires).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"}) + "."
      : "Connect Produck to verify available routes.";
    $("live-info").textContent = text + " Up to two paid attempts per search.";
    $("run-demo").textContent = ready ? "Run live demo · up to 2 calls" : "Set up live demo ↗";
    if (ready) linkMessage(!link.remaining ? "Session limit reached. Disconnect to start another session."
      : text + (link.routes.firecrawl && (link.routes.tavily || link.routes.exa) ?
      " Demo uses public GitHub billing documentation." : " The demo needs a search route and Firecrawl."));
  }

  function forgetLink() {
    clearTimeout(expiryTimer);
    link = null;
    $("connection-key").value = "";
    syncConnection();
  }

  function openConnection() {
    syncConnection();
    if (!link) linkMessage("Test checks access only. Connect checks again and starts a 15-minute session for this tab.");
    $("connection").showModal();
    if (!link && !$("use-host").checked) $("connection-key").focus();
  }

  function release(token) {
    return fetch("/v1/connection/disconnect", {method:"POST", credentials:"same-origin",keepalive:true,
      headers:{"Content-Type":"application/json","X-ProofSearch-Connection":token}, body:"{}"});
  }

  async function probe(action) {
    if (pendingProbe || link) return;
    const useHost = !$("use-host-wrap").hidden && $("use-host").checked;
    const input = $("connection-key");
    if (!useHost && !input.value.trim()) {
      input.focus();
      linkMessage("Paste your Produck key first.", true);
      return;
    }
    const controller = pendingProbe = new AbortController();
    const timer = setTimeout(() => controller.abort(), 22000);
    const fields = [input, $("use-host"), $("connection-limit"), $("test-connection"), $("connect-key")];
    fields.forEach(x => x.disabled = true);
    linkMessage("Checking Produck MCP and service access…");
    paintRoutes(null);
    try {
      const response = await fetch("/v1/connection/" + action, {method:"POST", credentials:"same-origin",
        headers:{"Content-Type":"application/json"}, signal:controller.signal,
        body:JSON.stringify({...(useHost ? {} : {key:input.value.trim()}),search_limit:Number($("connection-limit").value)})});
      const data = await response.json();
      if (controller.signal.aborted || !$("connection").open) {
        if (data.token) release(data.token).catch(() => {});
        return;
      }
      if (!response.ok || !data.verified) {
        paintRoutes(data.routes);
        linkMessage(data.error || data.message || "No route verified. Check the key and network.", true);
        return;
      }
      paintRoutes(data.routes);
      if (action === "test") {
        linkMessage("Route check passed. Select Connect to enable live searches.");
        return;
      }
      if (!data.token || !data.connected) throw new Error();
      link = {token:data.token, routes:data.routes, remaining:data.remaining, expires:Date.now()+data.expires_in*1000};
      input.value = "";
      expiryTimer = setTimeout(() => {
        forgetLink();
        linkMessage("Session expired. Reconnect to search live.");
      }, data.expires_in*1000);
      syncConnection();
    } catch (_) {
      linkMessage("Could not finish the connection check. Check your network and retry.", true);
    } finally {
      clearTimeout(timer);
      pendingProbe = null;
      fields.forEach(x => x.disabled = false);
      input.disabled = $("use-host").checked;
    }
  }

  function runDemo() {
    if (!link || $("connection-demo").disabled) return openConnection();
    $("connection").close();
    setMode("live");
    $("live-research").checked = true;
    $("research-host-field").hidden = false;
    $("research-example").click();
    if (!link.routes[$("research-provider").value]) $("research-provider").value = link.routes.tavily ? "tavily" : "exa";
    runSearch();
  }

  function bindConnection() {
    syncConnection();
    $("connect-open").onclick = openConnection;
    $("connection-close").onclick = () => $("connection").close();
    $("connection").onclose = () => {
      pendingProbe?.abort();
      $("connection-key").value = "";
    };
    $("connection-key").oninput = () => {
      paintRoutes(null);
      linkMessage("Use Test connection to check this key without executing a search.");
    };
    $("use-host").onchange = () => {
      $("connection-key").disabled = $("use-host").checked;
      $("connection-key").value = "";
      paintRoutes(null);
      linkMessage("Test or connect to verify this credential.");
    };
    $("test-connection").onclick = () => probe("test");
    $("connect-key").onclick = () => probe("connect");
    $("disconnect-key").onclick = async () => {
      if (!link) return;
      const current = link;
      $("disconnect-key").disabled = true;
      try {
        const response = await release(current.token);
        if (!response.ok) throw new Error();
        if (current === link) {
          forgetLink();
          linkMessage("Disconnected. Previously submitted calls may still complete.");
        }
      } catch (_) {
        linkMessage("Disconnect was not confirmed. Retry or stop the server.", true);
      } finally {
        $("disconnect-key").disabled = false;
      }
    };
    $("run-demo").onclick = $("connection-demo").onclick = runDemo;
    window.addEventListener("pagehide", () => {
      if (link) release(link.token).catch(() => {});
      forgetLink();
    });
  }

  // Execute search
  async function runSearch() {
    const payload = buildSearchPayload();
    if (!payload) {
      return;
    }

    const live = payload.mode === "live";
    const current = link;
    if (live && (!current || !current.remaining || current.expires <= Date.now())) {
      if (current && current.expires <= Date.now()) forgetLink();
      openConnection();
      return;
    }
    if (live && !current.routes[payload.search_provider || 'tavily']) {
      showFormError("Selected search route unavailable. Choose a verified route in Live research.");
      return;
    }
    cancelSearch();
    let cancellationToken = null;
    if (window.crypto && window.crypto.getRandomValues) {
      const bytes = window.crypto.getRandomValues(new Uint8Array(32));
      cancellationToken = Array.from(bytes, function (b) { return b.toString(16).padStart(2, '0'); }).join('');
      payload.cancellation_token = cancellationToken;
    }
    const controller = new AbortController();
    state.searchController = controller;
    state.searchCancellationToken = cancellationToken;

    // Close drawer on new search to avoid stale snapshot context
    closeInspector();

    const clientTimeout = window.setTimeout(function () {
      if (state.searchController === controller) cancelSearch();
    }, payload.timeout_ms + 3000);

    hideStatePanel();
    clearNode($("evidence-list"));
    $("results-header").hidden = true;
    $("summary-strip").hidden = true;
    $("alerts-stack").hidden = true;
    updateJsonButtonsEnabled(false);
    state.searchResponse = null;
    $("review-panel").hidden = true;
    state.evidenceList = [];
    $("bundle-save").disabled = true;
    resetAudit();
    $("bundle-status").textContent = "";
    state.selectedIndex = -1;
    if (live) {
      current.remaining -= 1;
      syncConnection();
    }
    setSearching(true, payload.mode);

    try {
      const res = await fetch("/v1/search", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", ...(live ? {"X-ProofSearch-Connection": current.token} : {}) },
        body: JSON.stringify(payload),
        signal: controller.signal
      });

      let data = null;
      try {
        data = await res.json();
      } catch (_) {
        data = null;
      }

      if (state.searchController !== controller) return;
      controller.signal.throwIfAborted();

      if (!res.ok) {
        const errMsg =
          data && typeof data.error === "string"
            ? data.error
            : "Server returned HTTP " + res.status + " for POST /v1/search.";
        showStatePanel("error", "Search request failed", errMsg, [
          {
            label: "Retry search",
            primary: true,
            onClick: runSearch
          }
        ]);
        return;
      }

      if (!data || typeof data !== "object") {
        showStatePanel("error", "Malformed response", "The server did not return a JSON object.", [
          { label: "Retry", primary: true, onClick: runSearch }
        ]);
        return;
      }

      if (live && current === link) {
        if (data.connection_unavailable) forgetLink();
        else if (Number.isInteger(data.connection_remaining)) {
          current.remaining = data.connection_remaining;
          syncConnection();
        }
      }
      state.searchResponse = data;
      state.evidenceList = Array.isArray(data.evidence) ? data.evidence : [];
      updateJsonButtonsEnabled(true);
      renderSummaryAndAlerts(data);
      renderReview(data);
      renderAgent(data);
      renderEvidenceCards(state.evidenceList);

      if (state.evidenceList.length === 0) {
        const st = data.status;
        if (st === "failed") {
          showStatePanel(
            "error",
            "Search failed",
            "No evidence was returned because the search provider reported a failure. Review the failure details above.",
            [
              { label: "Retry search", primary: true, onClick: runSearch },
              {
                label: "Load battery fixture",
                primary: false,
                onClick: function () {
                  runPreset("battery", DEFAULT_QUERY);
                }
              }
            ]
          );
        } else {
          showStatePanel(
            "empty",
            "No evidence matched",
            "This search completed with zero extractable passages. Try broadening the query, relaxing domain filters, or selecting another fixture scenario.",
            [
              {
                label: "Load battery fixture",
                primary: true,
                onClick: function () {
                  runPreset("battery", DEFAULT_QUERY);
                }
              }
            ]
          );
        }
      }
    } catch (err) {
      if (state.searchController !== controller) return;
      if (err && err.name === "AbortError") {
        showStatePanel(
          "warn",
          "Search cancelled",
          "Cancellation requested. Calls already sent to a provider may still finish and incur charges.",
          [{ label: "Run again", primary: true, onClick: runSearch }]
        );
      } else {
        showStatePanel(
          "error",
          "Network error",
          "Unable to reach POST /v1/search on the current origin. Verify server.py is running and check the connection indicator in the sidebar.",
          [
            { label: "Retry", primary: true, onClick: runSearch },
            { label: "Check health", primary: false, onClick: checkHealth }
          ]
        );
      }
    } finally {
      window.clearTimeout(clientTimeout);
      if (state.searchController === controller) {
        state.searchController = null;
        state.searchCancellationToken = null;
        setSearching(false, payload.mode);
      }
    }
  }

  function runPreset(scenario, query) {
    setMode("fixture");
    setScenario(scenario);
    $("query-input").value = query;
    closeSidebar();
    runSearch();
  }

  // Inspector Drawer Logic
  function switchDrawerTab(tabName) {
    state.activeTab = tabName;
    const tabs = [
      { btn: "tab-inspect", panel: "panel-inspect", name: "inspect" },
      { btn: "tab-provenance", panel: "panel-provenance", name: "provenance" },
      { btn: "tab-json", panel: "panel-json", name: "json" }
    ];
    for (const t of tabs) {
      const active = t.name === tabName;
      $(t.btn).classList.toggle("tab-active", active);
      $(t.btn).setAttribute("aria-selected", String(active));
      $(t.panel).hidden = !active;
    }
  }

  function updateAxisPills(integrity, quotation, support) {
    const intEl = $("axis-integrity");
    const quoEl = $("axis-quotation");
    const supEl = $("axis-support");

    const iVal = integrity || "not_checked";
    const qVal = quotation || "not_checked";
    const sVal = support || "not_checked";

    intEl.className = statusBadgeClass(iVal);
    intEl.textContent = iVal;

    quoEl.className = statusBadgeClass(qVal);
    quoEl.textContent = qVal;

    supEl.className = statusBadgeClass(sVal);
    supEl.textContent = sVal;
  }

  function renderDrawerSnapshot(evidence, snapshot) {
    const viewer = $("snapshot-viewer");
    clearNode(viewer);

    const sliced = sliceByCodePoints(snapshot, evidence.start, evidence.end);
    $("snapshot-offset-meta").textContent =
      "[" +
      evidence.start +
      ", " +
      evidence.end +
      ") · " +
      (evidence.offset_unit || "unicode_code_points") +
      " · " +
      sliced.total +
      " total code points";

    const mismatchBox = $("offset-mismatch-note");
    const mismatchText = $("offset-mismatch-text");
    const expectedPassage = typeof evidence.passage === "string" ? evidence.passage : "";
    if (!sliced.validRange) {
      mismatchText.textContent =
        "Offset range [" + evidence.start + ", " + evidence.end + ") is outside snapshot length (" + sliced.total + " code points). Highlight clamped.";
      mismatchBox.hidden = false;
    } else if (expectedPassage && sliced.match !== expectedPassage) {
      mismatchText.textContent =
        "Warning: snapshot slice at [" + evidence.start + ", " + evidence.end + ") differs from evidence.passage.";
      mismatchBox.hidden = false;
    } else {
      mismatchBox.hidden = true;
      mismatchText.textContent = "";
    }

    const flagsBox = $("drawer-flags");
    clearNode(flagsBox);
    if (evidence.truncated) {
      flagsBox.appendChild(el("span", "badge badge-warn", "truncated"));
    }
    if (evidence.access_status) {
      flagsBox.appendChild(el("span", statusBadgeClass(evidence.access_status), "access: " + evidence.access_status));
    }
    if (evidence.freshness) {
      flagsBox.appendChild(el("span", statusBadgeClass(evidence.freshness), "freshness: " + evidence.freshness));
    }
    if (Array.isArray(evidence.flags)) {
      for (const flag of evidence.flags) {
        flagsBox.appendChild(el("span", flagBadgeClass(flag), String(flag)));
      }
    }

    if (sliced.before) {
      viewer.appendChild(document.createTextNode(sliced.before));
    }
    const mark = el("mark", "hl-mark", sliced.match);
    mark.id = "snapshot-active-mark";
    viewer.appendChild(mark);
    if (sliced.after) {
      viewer.appendChild(document.createTextNode(sliced.after));
    }

    // Auto-scroll highlighted mark into view gently
    window.requestAnimationFrame(function () {
      const m = $("snapshot-active-mark");
      if (m && typeof m.scrollIntoView === "function") {
        m.scrollIntoView({ block: "center", behavior: "auto" });
      }
    });
  }

  function renderProvenanceTable(evidence) {
    const table = $("provenance-table");
    clearNode(table);
    const orderedKeys = [
      "id",
      "source_id",
      "url",
      "title",
      "provider",
      "retrieval_mode",
      "snapshot_digest",
      "normalization_version",
      "offset_unit",
      "start",
      "end",
      "locator",
      "score",
      "published_at",
      "retrieved_at",
      "access_status",
      "freshness",
      "untrusted",
      "truncated",
      "flags",
      "integrity",
      "quotation",
      "support",
      "passage"
    ];

    const seen = new Set();
    const keys = orderedKeys.concat(Object.keys(evidence)).filter(function (k) {
      if (seen.has(k) || !(k in evidence)) {
        return false;
      }
      seen.add(k);
      return true;
    });

    for (const key of keys) {
      const val = evidence[key];
      let text;
      if (val === null) {
        text = "null";
      } else if (Array.isArray(val)) {
        text = val.length ? val.join(", ") : "[]";
      } else if (typeof val === "object") {
        text = JSON.stringify(val);
      } else {
        text = String(val);
      }
      table.appendChild(el("dt", "prov-key", key));
      table.appendChild(el("dd", "prov-val", text));
    }
  }

  function renderDrawerJson(evidence, snapshot) {
    const payload = { evidence: evidence, snapshot: snapshot };
    $("drawer-json-viewer").textContent = JSON.stringify(payload, null, 2);
  }

  function invalidateCitation() {
    state.citationSeq++;
    state.citationController?.abort();
    state.citationController = null;
    resetCitationResult();
    updateAxisPills(state.activeEvidence?.integrity, "not_checked", "not_checked");
  }

  function updateQuoteCodePointCount() {
    invalidateCitation();
    const len = codePointLength($("cite-quote").value);
    $("quote-cp-count").textContent = len + (len === 1 ? " code pt" : " code pts");
  }

  function resetCitationResult() {
    $("cite-result").hidden = true;
    $("cite-status").textContent = "";
    $("cite-cancel").hidden = true;
    $("cite-submit").disabled = false;
  }

  function updateDrawerNavButtons() {
    $("drawer-prev").disabled = state.selectedIndex <= 0;
    $("drawer-next").disabled =
      state.selectedIndex < 0 || state.selectedIndex >= state.evidenceList.length - 1;
  }

  async function openInspector(index) {
    if (index < 0 || index >= state.evidenceList.length) {
      return;
    }

    // Abort previous drawer requests
    if (state.evidenceController) {
      state.evidenceController.abort();
    }
    if (state.citationController) {
      state.citationController.abort();
    }

    $("override-fields").hidden = $("override-quick-actions").hidden = true;
    $("override-toggle").setAttribute("aria-expanded", "false");
    state.selectedIndex = index;
    const item = state.evidenceList[index];
    state.activeEvidence = item;
    state.activeSnapshot = "";
    $("drawer-copy-json").disabled = $("drawer-download-json").disabled = true;
    highlightSelectedCard();
    updateDrawerNavButtons();

    // Populate drawer header immediately from search result
    $("drawer-rank").textContent = "#" + (index + 1);
    const modeBadge = $("drawer-retrieval-mode");
    modeBadge.className = item.retrieval_mode === "fixture" ? "badge badge-fixture" : "badge badge-neutral";
    modeBadge.textContent = item.retrieval_mode || "unknown";
    $("drawer-title").textContent = item.title || item.id || "Evidence snapshot";

    const urlRow = $("drawer-url-row");
    clearNode(urlRow);
    renderEvidenceUrl(urlRow, item.url);

    updateAxisPills(item.integrity, item.quotation, item.support);

    // Pre-fill citation checker
    $("cite-quote").value = typeof item.passage === "string" ? item.passage : "";
    $("cite-claim").value = $("claim-input").value.trim();
    $("cite-start").value = "";
    $("cite-end").value = "";
    $("cite-source-id").value = "";
    $("cite-digest").value = "";
    updateQuoteCodePointCount();
    resetCitationResult();

    // Render fallback metadata & passage while full snapshot fetches
    renderProvenanceTable(item);
    renderDrawerJson(item, "");
    clearNode($("snapshot-viewer"));
    $("snapshot-offset-meta").textContent = "Loading full snapshot…";
    $("offset-mismatch-note").hidden = true;
    clearNode($("drawer-flags"));
    $("drawer-error").hidden = true;
    $("drawer-loading").hidden = false;

    // Show drawer
    $("drawer-backdrop").hidden = false;
    $("inspector-drawer").hidden = false;
    switchDrawerTab(state.activeTab || "inspect");
    $("drawer-close").focus();

    const seq = ++state.evidenceSeq;
    const controller = new AbortController();
    state.evidenceController = controller;

    try {
      const encodedId = encodeURIComponent(String(item.id));
      const res = await fetch("/v1/evidence/" + encodedId, {
        method: "GET",
        cache: "no-store",
        credentials: "same-origin",
        signal: controller.signal
      });
      let data = null;
      try {
        data = await res.json();
      } catch (_) {
        data = null;
      }

      if (seq !== state.evidenceSeq) {
        return;
      }

      if (!res.ok) {
        const msg =
          data && typeof data.error === "string"
            ? data.error
            : "HTTP " + res.status + " fetching /v1/evidence/" + item.id;
        $("drawer-error-msg").textContent = msg;
        $("drawer-error").hidden = false;
        $("snapshot-offset-meta").textContent = "Snapshot unavailable";
        return;
      }

      const ev = data && data.evidence && typeof data.evidence === "object" ? data.evidence : item;
      const snap = data && typeof data.snapshot === "string" ? data.snapshot : "";

      state.activeEvidence = ev;
      state.activeSnapshot = snap;
      $("drawer-copy-json").disabled = $("drawer-download-json").disabled = !snap;

      if ($("cite-result").hidden) updateAxisPills(ev.integrity, ev.quotation, ev.support);
      renderDrawerSnapshot(ev, snap);
      renderProvenanceTable(ev);
      renderDrawerJson(ev, snap);
    } catch (err) {
      if (err && err.name === "AbortError") {
        return;
      }
      if (seq !== state.evidenceSeq) {
        return;
      }
      $("drawer-error-msg").textContent = "Network error while loading snapshot from GET /v1/evidence/{id}.";
      $("drawer-error").hidden = false;
      $("snapshot-offset-meta").textContent = "Snapshot unavailable";
    } finally {
      if (state.evidenceController === controller) {
        state.evidenceController = null;
        $("drawer-loading").hidden = true;
      }
    }
  }

  function closeInspector(restoreFocus) {
    state.citationSeq++;
    state.evidenceSeq++;
    if (state.evidenceController) {
      state.evidenceController.abort();
      state.evidenceController = null;
    }
    if (state.citationController) {
      state.citationController.abort();
      state.citationController = null;
    }
    const wasOpen = !$("inspector-drawer").hidden;
    $("inspector-drawer").hidden = true;
    $("drawer-backdrop").hidden = true;
    $("drawer-loading").hidden = true;
    if (restoreFocus && wasOpen && state.selectedIndex >= 0) {
      const card = document.querySelector('.evidence-card[data-index="' + state.selectedIndex + '"]');
      if (card) {
        card.focus();
      }
    }
  }

  // Citation & Claim Checker
  async function runCitationCheck(ev) {
    ev.preventDefault();
    if (!state.activeEvidence || !state.activeEvidence.id) {
      return;
    }

    if (state.citationController) {
      state.citationController.abort();
    }
    const controller = new AbortController();
    state.citationController = controller;
    const seq = ++state.citationSeq;

    const payload = {
      evidence_id: state.activeEvidence.id,
      quote: $("cite-quote").value
    };

    const claim = $("cite-claim").value.trim();
    if (claim) {
      payload.claim = claim;
    }

    const startRaw = $("cite-start").value.trim();
    if (startRaw !== "") {
      const startVal = Number.parseInt(startRaw, 10);
      if (Number.isFinite(startVal)) {
        payload.start = startVal;
      }
    }

    const endRaw = $("cite-end").value.trim();
    if (endRaw !== "") {
      const endVal = Number.parseInt(endRaw, 10);
      if (Number.isFinite(endVal)) {
        payload.end = endVal;
      }
    }

    const sourceId = $("cite-source-id").value.trim();
    if (sourceId) {
      payload.source_id = sourceId;
    }

    const digest = $("cite-digest").value.trim();
    if (digest) {
      payload.snapshot_digest = digest;
    }

    $("cite-submit").disabled = true;
    $("cite-cancel").hidden = false;
    $("cite-status").textContent = "Checking…";

    try {
      const res = await fetch("/v1/citations/check", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: controller.signal
      });
      let data = null;
      try {
        data = await res.json();
      } catch (_) {
        data = null;
      }

      if (seq !== state.citationSeq) {
        return;
      }

      controller.signal.throwIfAborted();
      if (!res.ok) {
        const msg =
          data && typeof data.error === "string"
            ? data.error
            : "HTTP " + res.status + " from POST /v1/citations/check";
        $("cite-result").hidden = false;
        $("cite-res-integrity").className = "badge badge-error";
        $("cite-res-integrity").textContent = "error";
        $("cite-res-quotation").className = "badge badge-neutral";
        $("cite-res-quotation").textContent = "not_checked";
        $("cite-res-support").className = "badge badge-neutral";
        $("cite-res-support").textContent = "not_checked";
        $("cite-res-reason").textContent = msg;
        $("cite-status").textContent = "Request failed";
        return;
      }

      const integrity = data && data.integrity ? String(data.integrity) : "invalid";
      const quotation = data && data.quotation ? String(data.quotation) : "not_checked";
      const support = data && data.support ? String(data.support) : "not_checked";
      const reason = data && data.reason ? String(data.reason) : "(no reason returned)";

      $("cite-res-integrity").className = statusBadgeClass(integrity);
      $("cite-res-integrity").textContent = integrity;

      $("cite-res-quotation").className = statusBadgeClass(quotation);
      $("cite-res-quotation").textContent = quotation;

      $("cite-res-support").className = statusBadgeClass(support);
      $("cite-res-support").textContent = support;

      $("cite-res-reason").textContent = reason;
      $("cite-result").hidden = false;
      $("cite-status").textContent = quotation === "exact" ? "Exact quotation found" : "Check complete";

      // Reflect separate axes in persistent drawer header
      updateAxisPills(integrity, quotation, support);
    } catch (err) {
      if (err && err.name === "AbortError") {
        if (seq === state.citationSeq) {
          $("cite-status").textContent = "Cancelled";
        }
        return;
      }
      if (seq !== state.citationSeq) {
        return;
      }
      $("cite-result").hidden = false;
      $("cite-res-integrity").className = "badge badge-error";
      $("cite-res-integrity").textContent = "error";
      $("cite-res-quotation").className = "badge badge-neutral";
      $("cite-res-quotation").textContent = "not_checked";
      $("cite-res-support").className = "badge badge-neutral";
      $("cite-res-support").textContent = "not_checked";
      $("cite-res-reason").textContent = "Network error calling POST /v1/citations/check.";
      $("cite-status").textContent = "Network error";
    } finally {
      if (state.citationController === controller) {
        state.citationController = null;
        $("cite-submit").disabled = false;
        $("cite-cancel").hidden = true;
      }
    }
  }

  // Settings Dialog
  function populateSettingsForm(s) {
    $("set-default-mode").value = s.mode;
    $("set-default-scenario").value = s.scenario;
    $("set-max-results").value = String(s.max_results);
    $("set-max-pages").value = String(s.max_pages);
    $("set-max-output-chars").value = String(s.max_output_chars);
    $("set-timeout-ms").value = String(s.timeout_ms);
    $("set-persist").checked = s.persist !== false;
  }

  function applySettingsToComposer(s) {
    setMode(s.mode);
    setScenario(s.scenario);
    $("max-results-input").value = String(s.max_results);
    $("max-pages-input").value = String(s.max_pages);
    $("max-output-chars-input").value = String(s.max_output_chars);
    $("timeout-ms-input").value = String(s.timeout_ms);
    updateBudgetSummary();
  }

  function openSettings() {
    populateSettingsForm(state.settings);
    const dlg = $("settings-dialog");
    if (typeof dlg.showModal === "function") {
      dlg.showModal();
    } else {
      dlg.setAttribute("open", "open");
    }
  }

  function closeSettings() {
    const dlg = $("settings-dialog");
    if (typeof dlg.close === "function" && dlg.open) {
      dlg.close();
    } else {
      dlg.removeAttribute("open");
    }
  }

  // Global keyboard shortcuts
  function isEditableElement(target) {
    if (!target) {
      return false;
    }
    const tag = (target.tagName || "").toUpperCase();
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
  }

  function handleGlobalKeydown(ev) {
    if ($("connection").open) return;
    const drawerOpen = !$("inspector-drawer").hidden;
    const settingsOpen = Boolean($("settings-dialog").open);

    if (ev.key === "Escape") {
      if (settingsOpen) {
        closeSettings();
        return;
      }
      if (drawerOpen) {
        if (state.citationController) {
          state.citationController.abort();
        } else {
          closeInspector(true);
        }
        return;
      }
      if ($("sidebar").classList.contains("sidebar-open")) {
        closeSidebar();
        return;
      }
      if (state.searchController) {
        cancelSearch();
      }
      return;
    }

    if (settingsOpen) {
      return;
    }

    if (ev.key === "/" && !isEditableElement(ev.target)) {
      ev.preventDefault();
      $("query-input").focus();
      $("query-input").select();
      return;
    }

    if (drawerOpen && !isEditableElement(ev.target)) {
      if (ev.key === "[" && state.selectedIndex > 0) {
        ev.preventDefault();
        openInspector(state.selectedIndex - 1);
      } else if (ev.key === "]" && state.selectedIndex < state.evidenceList.length - 1) {
        ev.preventDefault();
        openInspector(state.selectedIndex + 1);
      }
      return;
    }

    if (!drawerOpen && !isEditableElement(ev.target) && state.evidenceList.length > 0) {
      if (ev.key === "j" || ev.key === "ArrowDown") {
        ev.preventDefault();
        const nextIdx = Math.min(state.evidenceList.length - 1, state.selectedIndex + 1);
        state.selectedIndex = nextIdx < 0 ? 0 : nextIdx;
        highlightSelectedCard();
        const target = document.querySelector('.evidence-card[data-index="' + state.selectedIndex + '"]');
        if (target) {
          target.focus();
        }
      } else if (ev.key === "k" || ev.key === "ArrowUp") {
        ev.preventDefault();
        const prevIdx = state.selectedIndex <= 0 ? 0 : state.selectedIndex - 1;
        state.selectedIndex = prevIdx;
        highlightSelectedCard();
        const target = document.querySelector('.evidence-card[data-index="' + state.selectedIndex + '"]');
        if (target) {
          target.focus();
        }
      } else if (ev.key === "Enter" && state.selectedIndex >= 0 && document.activeElement === document.body) {
        ev.preventDefault();
        openInspector(state.selectedIndex);
      }
    }
  }

  // Event binding
  function bindEvents() {
    // Sidebar mobile
    $("sidebar-open").addEventListener("click", openSidebar);
    $("sidebar-close").addEventListener("click", closeSidebar);
    $("sidebar-backdrop").addEventListener("click", closeSidebar);

    // Brand home resets to default battery fixture
    $("brand-home").addEventListener("click", function (ev) {
      ev.preventDefault();
      runPreset("battery", DEFAULT_QUERY);
    });

    // Sample searches
    const sampleButtons = document.querySelectorAll(".sample-btn");
    for (const btn of sampleButtons) {
      btn.addEventListener("click", function () {
        runPreset(btn.dataset.scenario, btn.dataset.query);
      });
    }

    // Health check
    $("health-btn").addEventListener("click", checkHealth);
    $("settings-recheck-health").addEventListener("click", checkHealth);

    $("bundle-save").addEventListener("click", () => bundleAction(null));
    $("bundle-check").addEventListener("click", () => $("bundle-file").click());
    $("bundle-file").addEventListener("change", event => {
      const file = event.target.files[0];
      event.target.value = "";
      if (file) bundleAction(file);
    });

    // Top bar JSON actions
    $("top-copy-json").addEventListener("click", function () {
      if (state.searchResponse) {
        copyText(JSON.stringify(state.searchResponse, null, 2), "Search JSON");
      }
    });
    $("top-download-json").addEventListener("click", function () {
      if (state.searchResponse) {
        const tag = state.searchResponse.mode === "fixture" ? state.scenario : state.searchResponse.mode;
        const rid = safeFilenamePart(state.searchResponse.request_id || Date.now());
        downloadJson(state.searchResponse, "proofsearch-" + tag + "-" + rid + ".json");
      }
    });

    // Search form
    $("search-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      runSearch();
    });

    $("search-cancel").addEventListener("click", function () {
      cancelSearch();
    });

    // Mode toggle
    $("mode-fixture-btn").addEventListener("click", function () {
      setMode("fixture");
    });
    function showFault() {
      const row = $("fault-select").selectedOptions[0];
      $("fault-status").textContent = row.dataset.status;
      $("fault-detail").textContent = row.dataset.detail;
    }
    $("fault-select").addEventListener("change", showFault);
    showFault();
    $("mode-local-btn").addEventListener("click", () => {
      setMode("local");
      $("offer-text").focus();
    });
    for (const id of ["offer-text", "terms-text", "query-input"]) {
      $(id).addEventListener("input", () => {
        if (state.mode === "local" && (state.searchResponse || state.searchController)) resetWorkspace();
      });
    }
    $("paste-example").addEventListener("click", () => {
      resetWorkspace();
      $("query-input").value = localQuestion;
      $("offer-text").value = "Studio Pro costs $18 per month with a 12-month commitment.";
      $("terms-text").value = "Cancellation requires 30 days of written notice. Early cancellation may require payment of the remaining commitment.";
    });
    $("paste-clear").addEventListener("click", () => {
      resetWorkspace();
      $("offer-text").value = $("terms-text").value = "";
      $("query-input").value = localQuestion;
      $("offer-text").focus();
    });
    $("mode-live-btn").addEventListener("click", function () {
      setMode("live");
    });

    $("live-research").addEventListener("change", event => {
      $("research-host-field").hidden = !event.target.checked;
      if (event.target.checked) $("research-host").focus();
    });
    $("research-example").addEventListener("click", () => {
      $("query-input").value = "How do I cancel my GitHub Copilot personal subscription and when does cancellation take effect?";
      $("research-host").value = "docs.github.com";
      for (const id of ["objective", "claim", "include-domains", "exclude-domains", "published-after"]) {
        $(id + "-input").value = "";
      }
      $("max-results-input").value = "3";
      $("max-pages-input").value = "5";
      $("max-output-chars-input").value = "1800";
      $("timeout-ms-input").value = "30000";
      updateBudgetSummary();
      showFormError("");
      $("query-input").focus();
    });
    $("trace-save").addEventListener("click", () => {
      const data = state.searchResponse;
      if (!data?.review) return;
      downloadJson({format: "proofsearch-trace-v1", mode: data.mode, status: data.status,
        request_id: data.request_id, usage: data.usage, trace: data.trace,
        evidence_ids: data.evidence.map(e => e.id)}, "proofsearch-" + data.mode + "-trace.json");
    });

    // Scenario select
    $("scenario-select").addEventListener("change", function (ev) {
      setScenario(ev.target.value);
      const preset = document.querySelector('.sample-btn[data-scenario="' + state.scenario + '"]');
      if (preset) $("query-input").value = preset.dataset.query;
    });

    // Advanced controls toggle
    $("controls-toggle").addEventListener("click", function () {
      const panel = $("advanced-controls");
      const expanded = panel.hidden;
      panel.hidden = !expanded;
      $("controls-toggle").setAttribute("aria-expanded", String(expanded));
    });

    $("max-results-input").addEventListener("input", updateBudgetSummary);
    $("max-output-chars-input").addEventListener("input", updateBudgetSummary);
    $("timeout-ms-input").addEventListener("input", updateBudgetSummary);

    $("reset-controls-btn").addEventListener("click", function () {
      $("live-research").checked = false;
      $("research-host").value = "";
      $("research-host-field").hidden = true;
      $("objective-input").value = "";
      $("claim-input").value = "";
      $("include-domains-input").value = "";
      $("exclude-domains-input").value = "";
      $("published-after-input").value = "";
      $("max-results-input").value = String(state.settings.max_results);
      $("max-pages-input").value = String(state.settings.max_pages);
      $("max-output-chars-input").value = String(state.settings.max_output_chars);
      $("timeout-ms-input").value = String(state.settings.timeout_ms);
      showFormError("");
      updateBudgetSummary();
      showToast("Controls reset");
    });

    // Drawer events
    $("drawer-backdrop").addEventListener("click", function () {
      closeInspector(true);
    });
    $("drawer-close").addEventListener("click", function () {
      closeInspector(true);
    });
    $("drawer-prev").addEventListener("click", function () {
      if (state.selectedIndex > 0) {
        openInspector(state.selectedIndex - 1);
      }
    });
    $("drawer-next").addEventListener("click", function () {
      if (state.selectedIndex < state.evidenceList.length - 1) {
        openInspector(state.selectedIndex + 1);
      }
    });

    // Drawer tabs
    const tabBtns = document.querySelectorAll(".tab-btn");
    for (const btn of tabBtns) {
      btn.addEventListener("click", function () {
        switchDrawerTab(btn.dataset.tab);
      });
      btn.addEventListener("keydown", function (ev) {
        const names = ["inspect", "provenance", "json"];
        const idx = names.indexOf(btn.dataset.tab);
        if (ev.key === "ArrowRight") {
          ev.preventDefault();
          const next = names[(idx + 1) % names.length];
          switchDrawerTab(next);
          $("tab-" + next).focus();
        } else if (ev.key === "ArrowLeft") {
          ev.preventDefault();
          const prev = names[(idx + names.length - 1) % names.length];
          switchDrawerTab(prev);
          $("tab-" + prev).focus();
        }
      });
    }

    // Jump to highlight inside snapshot
    $("jump-highlight-btn").addEventListener("click", function () {
      const m = $("snapshot-active-mark");
      if (m && typeof m.scrollIntoView === "function") {
        m.scrollIntoView({ block: "center", behavior: "smooth" });
      }
    });

    // Citation form
    $("cite-quote").addEventListener("input", updateQuoteCodePointCount);
    $("citation-form").addEventListener("input", event => {
      if (event.target !== $("cite-quote")) invalidateCitation();
    });
    $("cite-reset-passage").addEventListener("click", function () {
      if (state.activeEvidence && typeof state.activeEvidence.passage === "string") {
        $("cite-quote").value = state.activeEvidence.passage;
        updateQuoteCodePointCount();
      }
    });
    $("cite-use-selection").addEventListener("click", function () {
      const viewer = $("snapshot-viewer");
      const sel = window.getSelection();
      const text = sel ? sel.toString() : "";
      const insideViewer =
        sel &&
        sel.rangeCount > 0 &&
        viewer.contains(sel.anchorNode) &&
        viewer.contains(sel.focusNode);
      if (!text || !insideViewer) {
        showToast("Select text inside the snapshot first");
        return;
      }
      $("cite-quote").value = text;
      updateQuoteCodePointCount();
      showToast("Quote updated from selection");
    });
    $("cite-clear-quote").addEventListener("click", function () {
      $("cite-quote").value = "";
      updateQuoteCodePointCount();
      $("cite-quote").focus();
    });

    $("override-toggle").addEventListener("click", function () {
      const panel = $("override-fields");
      const show = panel.hidden;
      panel.hidden = !show;
      $("override-quick-actions").hidden = !show;
      $("override-toggle").setAttribute("aria-expanded", String(show));
    });

    $("override-fill-btn").addEventListener("click", function () {
      if (!state.activeEvidence) {
        return;
      }
      $("cite-start").value = Number.isInteger(state.activeEvidence.start)
        ? String(state.activeEvidence.start)
        : "";
      $("cite-end").value = Number.isInteger(state.activeEvidence.end)
        ? String(state.activeEvidence.end)
        : "";
      $("cite-source-id").value = state.activeEvidence.source_id || "";
      $("cite-digest").value = state.activeEvidence.snapshot_digest || "";
      invalidateCitation();
    });

    $("override-clear-btn").addEventListener("click", function () {
      $("cite-start").value = "";
      $("cite-end").value = "";
      $("cite-source-id").value = "";
      $("cite-digest").value = "";
      invalidateCitation();
    });

    $("citation-form").addEventListener("submit", runCitationCheck);
    $("cite-cancel").addEventListener("click", function () {
      if (state.citationController) {
        state.citationController.abort();
      }
    });

    // Drawer JSON & Provenance actions
    $("copy-evidence-json-btn").addEventListener("click", function () {
      if (state.activeEvidence) {
        copyText(JSON.stringify(state.activeEvidence, null, 2), "Evidence JSON");
      }
    });
    $("drawer-copy-json").addEventListener("click", function () {
      if (state.activeEvidence && state.activeSnapshot) {
        copyText(
          JSON.stringify({ evidence: state.activeEvidence, snapshot: state.activeSnapshot }, null, 2),
          "Evidence & snapshot JSON"
        );
      }
    });
    $("drawer-download-json").addEventListener("click", function () {
      if (state.activeEvidence && state.activeSnapshot) {
        const eid = safeFilenamePart(state.activeEvidence.id || "evidence");
        downloadJson(
          { evidence: state.activeEvidence, snapshot: state.activeSnapshot },
          "proofsearch-evidence-" + eid + ".json"
        );
      }
    });

    // Settings dialog events
    $("settings-open").addEventListener("click", openSettings);
    $("settings-close").addEventListener("click", closeSettings);
    $("settings-cancel").addEventListener("click", closeSettings);
    $("settings-dialog").addEventListener("click", function (ev) {
      if (ev.target === $("settings-dialog")) {
        closeSettings();
      }
    });
    $("settings-reset").addEventListener("click", function () {
      populateSettingsForm(DEFAULT_SETTINGS);
    });
    $("settings-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      const next = {
        mode: $("set-default-mode").value === "live" ? "live" : "fixture",
        scenario: VALID_SCENARIOS.includes($("set-default-scenario").value)
          ? $("set-default-scenario").value
          : "battery",
        max_results: clampInt($("set-max-results").value, 1, 5, 5),
        max_pages: clampInt($("set-max-pages").value, 1, 5, 5),
        max_output_chars: clampInt($("set-max-output-chars").value, 100, 3000, 1800),
        timeout_ms: clampInt($("set-timeout-ms").value, 1000, 30000, 15000),
        persist: $("set-persist").checked
      };
      saveSettings(next);
      applySettingsToComposer(next);
      closeSettings();
      showToast("Settings saved");
    });

    // Global keyboard shortcuts
    document.addEventListener("keydown", handleGlobalKeydown);
  }

  // Init
  function init() {
    state.settings = loadSettings();
    applySettingsToComposer(state.settings);
    bindEvents();
    bindConnection();
    checkHealth();

    // Initial load always runs the default fixture query explicitly labeled as fixture.
    setMode("fixture");
    const requested = new URLSearchParams(location.search).get("case");
    if (requested === "local") {
      setMode("local");
      return;
    }
    const preset = VALID_SCENARIOS.includes(requested) ? requested : "commitment";
    setScenario(preset);
    $("query-input").value = document.querySelector('.sample-btn[data-scenario="' + preset + '"]').dataset.query;
    runSearch();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
