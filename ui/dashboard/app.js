(function () {
  "use strict";

  // Provider-neutral local fixtures. This preview never performs network calls.
  const fixture = Object.freeze({
    runs: [
      { id: "run_024", workflow: "feature-build", status: "success", started: "2 min ago" },
      { id: "run_023", workflow: "security-check", status: "running", started: "8 min ago" },
      { id: "run_022", workflow: "incident-rehearsal", status: "unknown", started: "21 min ago" }
    ],
    tasks: [
      { id: "task_184", title: "Review recovery evidence", meta: "Waiting for operator context", status: "review" },
      { id: "task_183", title: "Reconcile callback delivery", meta: "Last update 5 min ago", status: "running" },
      { id: "task_181", title: "Validate artifact head", meta: "Fixture only", status: "ready" }
    ]
  });

  const statusClass = {
    success: "reui-status--success",
    running: "reui-status--running",
    unknown: "reui-status--unknown"
  };

  const statusLabel = {
    success: "Success",
    running: "Running",
    unknown: "UNKNOWN"
  };

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (character) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;"
    }[character]));
  }

  function renderRuns() {
    const table = document.querySelector("#runs-table");
    if (!table) return;
    table.innerHTML = fixture.runs.map((run) => (
      "<tr>" +
      "<td>" + escapeHtml(run.id) + "</td>" +
      "<td>" + escapeHtml(run.workflow) + "</td>" +
      "<td><span class=\"reui-status " + statusClass[run.status] + "\">" +
      escapeHtml(statusLabel[run.status]) + "</span></td>" +
      "<td>" + escapeHtml(run.started) + "</td>" +
      "</tr>"
    )).join("");
  }

  function renderTasks(query) {
    const list = document.querySelector("#task-list");
    if (!list) return;
    const normalized = String(query || "").trim().toLowerCase();
    const tasks = fixture.tasks.filter((task) => (
      !normalized || (task.title + " " + task.meta).toLowerCase().includes(normalized)
    ));
    if (!tasks.length) {
      list.innerHTML = '<p class="reui-muted">No tasks match this filter.</p>';
      return;
    }
    list.innerHTML = tasks.map((task) => (
      '<article class="reui-task">' +
      '<div class="reui-task-copy"><strong>' + escapeHtml(task.title) + '</strong>' +
      '<small>' + escapeHtml(task.id) + " · " + escapeHtml(task.meta) + "</small></div>" +
      '<span class="reui-status reui-status--" + escapeHtml(task.status) + ">" +
      escapeHtml(task.status) + "</span></article>"
    )).join("");
  }

  function bindEvents() {
    const filter = document.querySelector("#task-filter");
    if (filter) filter.addEventListener("input", (event) => renderTasks(event.target.value));
    document.querySelectorAll("[data-action]").forEach((button) => {
      button.addEventListener("click", () => {
        // Local preview intentionally exposes no mutation or provider command.
        button.blur();
      });
    });
  }

  function boot() {
    renderRuns();
    renderTasks("");
    bindEvents();
  }

  window.MandorReUI = Object.freeze({ fixture, renderRuns, renderTasks });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
}());
