import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  deliveryStatuses, fixtureStates, queueStages, readSnapshot, runContext,
  type DeliveryStatus, type FixtureState,
} from "./fixtures";
import { Alert, AlertDescription, AlertTitle } from "./vendor/reui/alert";
import { Badge } from "./vendor/reui/badge";
import { AuditPanel } from "./AuditPanel";
import "./styles.css";

const pageSize = 2;

function App() {
  const [state, setState] = useState<FixtureState>("ready");
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(0);
  const [runId, setRunId] = useState("");
  const [deliveryFilter, setDeliveryFilter] = useState<DeliveryStatus | "all">("all");
  const fixture = fixtureStates[state];
  const snapshot = readSnapshot(state);
  const selectedRun = snapshot?.runs.find((run) => run.id === runId) ?? snapshot?.runs[0];
  const context = selectedRun ? runContext[selectedRun.id] : undefined;
  const linkedTasks = snapshot?.tasks.filter((task) => task.runId === selectedRun?.id) ?? [];
  const queue = snapshot?.tasks.reduce((counts, task) => {
    counts[task.stage] += 1;
    return counts;
  }, { waiting: 0, active: 0, held: 0, complete: 0 });
  const query = filter.trim().toLowerCase();
  const filtered = snapshot?.tasks.filter(({ title, description }) =>
    (title + " " + description).toLowerCase().includes(query),
  ) ?? [];
  const attentionEvents = snapshot?.events.filter((event) => event.kind === "attempt.dead_lettered") ?? [];
  const pageCount = Math.ceil(filtered.length / pageSize);
  const deliveries = snapshot?.deliveries.filter(
    (delivery) => deliveryFilter === "all" || delivery.status === deliveryFilter,
  ) ?? [];

  return (
    <div className="shell">
      <header className="heading">
        <div>
          <p className="kicker">Mandor · Operator dashboard</p>
          <h1>Operator overview</h1>
          <p className="muted">Local fixtures. Read-only. No provider connections.</p>
        </div>
        <Badge variant="primary-light" radius="full" size="xl">FAKE / LOCAL</Badge>
      </header>

      <section className="panel fixtures" aria-labelledby="fixture-title">
        <div>
          <h2 id="fixture-title">Fixture state</h2>
          <p className="muted">Switch the simulated read model.</p>
        </div>
        <label className="control">
          <span>View state</span>
          <select value={state} onChange={(event) => {
            const next = event.target.value;
            if (!Object.hasOwn(fixtureStates, next)) return;
            setState(next as FixtureState);
            setRunId("");
            setDeliveryFilter("all");
            setFilter("");
            setPage(0);
          }}>
            {Object.entries(fixtureStates).map(([value, item]) => (
              <option key={value} value={value}>{item.label}</option>
            ))}
          </select>
        </label>
      </section>

      <Alert id="fixture-status" variant={fixture.variant}
        role={state === "error" || state === "denied" ? "alert" : "status"}>
        <AlertTitle>{fixture.title}</AlertTitle>
        <AlertDescription>{fixture.note}</AlertDescription>
      </Alert>

      <div id="project-data" aria-busy={state === "loading"}>
        {snapshot && queue && <>
          <section className="panel queue-panel" aria-labelledby="queue-heading">
            <h2 id="queue-heading">Queue summary</h2>
            <p className="muted">Tasks by stage in this snapshot, before filtering.</p>
            <dl className="queue-counts">
              {(["waiting", "active", "held"] as const).map((stage) => (
                <div key={stage}><dt>{queueStages[stage]}</dt><dd>{queue[stage]}</dd></div>
              ))}
            </dl>
            <p className="muted" data-testid="dispatch-backlog">
              Dispatch jobs (local snapshot): {snapshot.dispatchBacklog.pending} pending ·{" "}
              {snapshot.dispatchBacklog.retry} retry · {snapshot.dispatchBacklog.unknown} unknown
            </p>
            {snapshot.dispatchBacklog.unknown > 0 && <Alert variant="warning" role="note">
              <AlertTitle>UNKNOWN dispatch outcome</AlertTitle>
              <AlertDescription>Completion is not confirmed. Reconciliation is needed before retrying.</AlertDescription>
            </Alert>}
          </section>
          <div className="columns">
            <section className="panel" aria-labelledby="runs-heading">
              <h2 id="runs-heading">Project runs</h2>
              <p className="muted">Local runs query, sorted by run ID.</p>
              <table>
                <caption className="sr-only">Project-scoped run snapshot</caption>
                <thead><tr>
                  <th scope="col">Run</th><th scope="col">Workflow</th><th scope="col">Status</th>
                </tr></thead>
                <tbody>{snapshot.runs.map((run) => (
                  <tr key={run.id}>
                    <td>{run.id}</td><td>{run.workflow}</td>
                    <td><Badge variant={run.variant} radius="full" size="lg">{run.status}</Badge></td>
                  </tr>
                ))}</tbody>
              </table>
            </section>
            <section className="panel" aria-labelledby="attention-heading">
              <h2 id="attention-heading">Attention</h2>
              {attentionEvents.length === 0 && (
                <p className="muted">No attention events in this snapshot.</p>
              )}
              {attentionEvents.map((event) => (
                <Alert key={event.id} variant="warning" role="note">
                  <AlertTitle>Dead-letter requires review</AlertTitle>
                  <AlertDescription>
                    <details>
                      <summary>Attempt details for {event.runId}</summary>
                      <p>Attempt: {event.attemptId} · Event: {event.id}</p>
                      <p>{event.reason}</p>
                    </details>
                  </AlertDescription>
                </Alert>
              ))}
            </section>
          </div>

          {selectedRun && <section className="panel run-panel" aria-labelledby="run-detail-heading">
            <h2 id="run-detail-heading">Run details</h2>
            <label className="control"><span>Inspect run</span>
              <select value={selectedRun.id} onChange={(event) => setRunId(event.target.value)}>
                {snapshot.runs.map((run) => <option key={run.id} value={run.id}>{run.id} · {run.workflow}</option>)}
              </select>
            </label>
            <dl className="run-facts" aria-live="polite">
              {context && <div><dt>Attempt (UI fixture)</dt><dd>{context.attemptId}</dd></div>}
              <div><dt>Run status</dt><dd>{selectedRun.status}</dd></div>
              {context && <div><dt>Started (UTC, UI fixture)</dt><dd><time dateTime={context.startedAt}>{context.startedAt}</time></dd></div>}
              <div><dt>Related tasks (UI fixture)</dt><dd>{linkedTasks.map((task) => task.title).join(", ") || "No related tasks."}</dd></div>
            </dl>
          </section>}

          <section className="panel delivery-panel" aria-labelledby="delivery-heading">
            <div className="fixtures">
              <div>
                <h2 id="delivery-heading">Outbox deliveries</h2>
                <p className="muted">Synthetic delivery status and attempt counts.</p>
              </div>
              <label className="control">
                <span>Delivery status</span>
                <select value={deliveryFilter} onChange={(event) => {
                  const status = event.target.value;
                  if (status === "all" || Object.hasOwn(deliveryStatuses, status)) {
                    setDeliveryFilter(status as DeliveryStatus | "all");
                  }
                }}>
                  <option value="all">All deliveries</option>
                  {Object.entries(deliveryStatuses).map(([status, details]) => (
                    <option key={status} value={status}>{details.label}</option>
                  ))}
                </select>
              </label>
            </div>
            <p className="delivery-count muted" role="status">
              {deliveries.length === 0
                ? "No deliveries match this status."
                : `${deliveries.length} of ${snapshot.deliveries.length} deliveries`}
            </p>
            {deliveries.length > 0 && <table>
              <caption className="sr-only">Synthetic outbox deliveries</caption>
              <thead><tr><th scope="col">Event / channel</th><th scope="col">Status</th>
                <th scope="col">Attempts</th></tr></thead>
              <tbody>{deliveries.map((delivery) => (
                <tr key={`${delivery.eventId}:${delivery.channel}`}>
                  <td>{delivery.eventId}<span className="muted delivery-channel">{delivery.channel}</span></td>
                  <td><Badge variant={deliveryStatuses[delivery.status].variant} radius="full">
                    {deliveryStatuses[delivery.status].label}
                  </Badge></td>
                  <td>{delivery.attempts}</td>
                </tr>
              ))}</tbody>
            </table>}
          </section>

          <AuditPanel key={state} groups={snapshot.auditGroups} />

          <section className="panel" aria-labelledby="tasks-heading">
            <div className="fixtures">
              <h2 id="tasks-heading">Project tasks</h2>
              <label className="control">
                <span>Filter tasks</span>
                <input type="search" value={filter} onChange={(event) => {
                  setFilter(event.target.value);
                  setPage(0);
                }} />
              </label>
            </div>
            <div id="task-list" aria-live="polite">
              {!pageCount && <p>No tasks match this filter.</p>}
              {filtered.slice(page * pageSize, (page + 1) * pageSize).map((task) =>
                <article key={task.id} className="task">
                  <details><summary>{task.title}</summary>
                    <p>{task.id} · {task.description}</p>
                    <p>Queue stage: {queueStages[task.stage]} · Run: {task.runId ?? "Not assigned"}</p>
                  </details>
                </article>,
              )}
            </div>
            {pageCount > 0 && <nav className="pager" aria-label="Task pages">
              <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
              <span aria-live="polite">Page {page + 1} of {pageCount}</span>
              <button type="button" disabled={page >= pageCount - 1} onClick={() => setPage(page + 1)}>Next</button>
            </nav>}
          </section>
        </>}
      </div>

      <footer className="muted">ReUI Badge and Alert · Local development evidence only</footer>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
