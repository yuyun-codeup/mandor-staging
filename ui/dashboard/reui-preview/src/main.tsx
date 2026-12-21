import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { fixtureStates, readSnapshot, type FixtureState } from "./fixtures";
import { Alert, AlertDescription, AlertTitle } from "./vendor/reui/alert";
import { Badge } from "./vendor/reui/badge";
import "./styles.css";

const pageSize = 2;

function App() {
  const [state, setState] = useState<FixtureState>("ready");
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(0);
  const fixture = fixtureStates[state];
  const snapshot = readSnapshot(state);
  const query = filter.trim().toLowerCase();
  const filtered = snapshot?.tasks.filter(({ title, description }) =>
    (title + " " + description).toLowerCase().includes(query),
  ) ?? [];
  const attentionEvents = snapshot?.events.filter((event) => event.kind === "attempt.dead_lettered") ?? [];
  const pageCount = Math.ceil(filtered.length / pageSize);

  return (
    <div className="shell">
      <header className="heading">
        <div>
          <p className="kicker">Mandor · Component preview</p>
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
        {snapshot && <>
          <div className="columns">
            <section className="panel" aria-labelledby="runs-heading">
              <h2 id="runs-heading">Recent runs</h2>
              <table>
                <caption className="sr-only">Synthetic project runs</caption>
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

          <section className="panel" aria-labelledby="tasks-heading">
            <div className="fixtures">
              <h2 id="tasks-heading">Tasks needing context</h2>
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
                  <details><summary>{task.title}</summary><p>{task.id} · {task.description}</p></details>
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
