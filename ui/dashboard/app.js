(() => {
  "use strict";

  // A disconnected demo read model. No network, persistence or command path.
  const runs = [
    ["run_024", "feature-build", "Success", "2 min ago"],
    ["run_023", "security-check", "Running", "8 min ago"],
    ["run_022", "incident-rehearsal", "UNKNOWN", "21 min ago"]
  ];
  const tasks = [
    ["task_184", "Review recovery evidence", "Waiting for operator context", "Review"],
    ["task_183", "Reconcile callback delivery", "Last update 5 min ago", "Running"],
    ["task_181", "Validate artifact head", "Fixture only", "Ready"]
  ];
  const states = {
    ready: "Showing the local project snapshot.",
    stale: "Stale snapshot: the last update was 30 minutes ago.",
    degraded: "Offline: showing the last cached snapshot. Live updates are unavailable.",
    empty: "No runs or tasks yet for this fixture project.",
    loading: "Loading the project snapshot…",
    error: "Could not load the project snapshot. No data is available.",
    denied: "Permission denied. Project data is not displayed."
  };
  const $ = (selector) => document.querySelector(selector);
  function element(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  const pageSize = 2;
  let page = 0;

  function renderTasks() {
    const query = $("#task-filter").value.trim().toLowerCase();
    const matches = tasks.filter((task) => task.join(" ").toLowerCase().includes(query));
    page = Math.min(page, Math.max(0, Math.ceil(matches.length / pageSize) - 1));
    const list = $("#task-list");
    list.replaceChildren();
    if (!matches.length) list.append(element("p", "No tasks match this filter.", "reui-muted"));
    for (const [id, title, meta, status] of matches.slice(page * pageSize, (page + 1) * pageSize)) {
      const card = element("article", "", "reui-task");
      const details = element("details", "");
      details.append(element("summary", title), element("p", id + " · " + meta));
      card.append(details, element("span", status, "reui-status reui-status--running"));
      list.append(card);
    }
    $("#page-info").textContent = matches.length
      ? "Page " + (page + 1) + " of " + Math.ceil(matches.length / pageSize) : "0 results";
    $("#previous-page").disabled = page === 0;
    $("#next-page").disabled = (page + 1) * pageSize >= matches.length;
  }

  function showState(state) {
    if (!Object.hasOwn(states, state)) state = "error";
    const region = $("#read-model");
    region.replaceChildren();
    const status = $("#fixture-status");
    status.dataset.state = state;
    status.textContent = states[state];
    region.setAttribute("aria-busy", String(state === "loading"));
    const hasRows = ["ready", "stale", "degraded"].includes(state);
    document.querySelector(".reui-nav").hidden = !hasRows;
    if (!hasRows) return;
    region.append($("#read-model-template").content.cloneNode(true));
    if (state !== "ready") {
      $(".reui-hero-health").remove();
      $("#project-health-title").textContent = state === "stale" ? "Snapshot out of date" : "Cached snapshot only";
    }
    for (const [id, workflow, runStatus, started] of runs) {
      const row = element("tr", "");
      const statusCell = element("td", "");
      statusCell.append(element("span", runStatus, "reui-status reui-status--" + runStatus.toLowerCase()));
      row.append(element("td", id), element("td", workflow), statusCell, element("td", started));
      $("#runs-table").append(row);
    }
    page = 0;
    $("#task-filter").addEventListener("input", () => { page = 0; renderTasks(); });
    $("#next-page").addEventListener("click", () => { page += 1; renderTasks(); });
    $("#previous-page").addEventListener("click", () => { page -= 1; renderTasks(); });
    renderTasks();
  }
  // MandorReUI is a preview name; the authored shell is not a vendor import.
  $("#fixture-state").addEventListener("change", (event) => showState(event.target.value));
  showState($("#fixture-state").value);
})();
