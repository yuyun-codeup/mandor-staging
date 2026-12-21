import { StrictMode, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import operatorFixture from "./operator-fixture.generated.json";
import { fixtureStates, type FixtureState } from "./fixtures";
import { Alert, AlertDescription, AlertTitle } from "./vendor/reui/alert";
import { Badge } from "./vendor/reui/badge";
import "./styles.css";
import "./operator.css";

const views = ["Overview", "Task and run detail", "Review and publish", "Audit, outbox and dead letters"] as const;
type View = typeof views[number];
type Role = "project_admin" | "worker";
type Catalog = typeof operatorFixture.views;
type Snapshot = Catalog[keyof Catalog];
type EventRow = Snapshot["log"][number];
const size = 3;

function Status({ value }: { value: string }) {
  const variant = ["unknown", "stale", "degraded", "engaged", "reconciling"].includes(value) ? "warning-light"
    : ["ok", "active", "succeeded", "delivered", "approved", "disengaged"].includes(value) ? "success-light"
    : ["failed", "rejected"].includes(value) ? "destructive-light" : "info-light";
  return <Badge variant={variant} radius="full">{value === "unknown" ? "UNKNOWN" : value.replaceAll("_", " ")}</Badge>;
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  const id = title.toLowerCase().replaceAll(/[^a-z0-9]+/g, "-");
  return <section className="panel operator-panel" aria-labelledby={id}><h3 id={id}>{title}</h3>{children}</section>;
}

function Table({ title, headers, rows }: { title: string; headers: string[]; rows: ReactNode[][] }) {
  if (!rows.length) return <p className="muted">No {title.toLowerCase()} in this snapshot.</p>;
  return <table className="operator-table">
    <caption className="sr-only">{title}</caption>
    <thead><tr>{headers.map(header => <th key={header} scope="col">{header}</th>)}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={index}>
      {row.map((cell, column) => <td key={column}>{cell}</td>)}
    </tr>)}</tbody>
  </table>;
}

function Notice({ title, children }: { title: string; children: ReactNode }) {
  return <Alert role="note" variant="warning">
    <AlertTitle>{title}</AlertTitle><AlertDescription>{children}</AlertDescription>
  </Alert>;
}

function DisabledAction({ title }: { title: string }) {
  return <div className="operator-action"><button type="button" disabled>{title}</button>
    <span className="muted">Unavailable in this read-only sandbox.</span></div>;
}

function Overview({ data }: { data: Snapshot }) {
  const info = data.overview;
  const max = Math.max(1, ...Object.values(info.queue));
  return <>
    <div className="operator-grid">
      <Panel title="Project health"><p>{data.name}</p><Status value={info.health} />
        <dl className="queue-counts"><div><dt>Active runs</dt><dd>{info.active_runs}</dd></div>
          <div><dt>UNKNOWN attempts</dt><dd>{info.unknown}</dd></div>
          <div><dt>Dead letters</dt><dd>{info.dead_letters}</dd></div></dl>
      </Panel>
      <Panel title="Latency SLO">
        {info.slo ? <><p className="operator-metric">{info.slo.p95_ms} <small>ms</small></p>
          <p>p95 latency · {info.slo.budget_ms} ms budget</p>
          <Status value={info.slo.p95_ms > info.slo.budget_ms ? "degraded" : "ok"} />
          <p className="muted"><time dateTime={info.slo.observed_at}>{info.slo.observed_at}</time> · synthetic observation</p></>
          : <p className="muted">No SLO observations in this snapshot.</p>}
      </Panel>
    </div>
    <Panel title="Dispatch queue">
      {Object.entries(info.queue).map(([state, count]) => <div className="operator-bar" key={state}>
        <label htmlFor={`queue-${state}`}>{state === "unknown" ? "UNKNOWN" : state} · {count}</label>
        <meter id={`queue-${state}`} min={0} max={max} value={count} />
      </div>)}
      {info.unknown > 0 && <Notice title="UNKNOWN dispatch outcome">Completion is unconfirmed. Reconcile before retrying.</Notice>}
    </Panel>
    <Panel title="Current runs"><Table title="Runs" headers={["Run", "Workflow", "State"]}
      rows={data.runs.map(row => [row.run_id, row.workflow_id, <Status value={row.state} />])} /></Panel>
  </>;
}

function Timeline({ rows }: { rows: EventRow[] }) {
  if (!rows.length) return <p className="muted">No recorded state transitions for this run.</p>;
  return <ol className="operator-timeline">{rows.map(row => <li key={row.audit_id}>
    <time dateTime={row.occurred_at}>{row.occurred_at}</time>
    <strong>{row.action}</strong>
    {(row.from_state || row.to_state) && <span>{row.from_state ?? "Initial"} → {row.to_state ?? "Not recorded"}</span>}
    <span>Correlation: {row.correlation_id ?? "not recorded"} · Causation: {row.causation_id ?? "not recorded"}</span>
  </li>)}</ol>;
}

function Detail({ data }: { data: Snapshot }) {
  const [run, setRun] = useState(data.runs[0]?.run_id ?? "");
  const active = data.runs.find(row => row.run_id === run);
  const task = data.tasks.find(row => row.task_id === active?.task_id);
  const attempts = data.attempts.filter(row => row.run_id === run);
  const steps = data.steps.filter(row => row.run_id === run);
  const evidence = data.gates.filter(gate => gate.run_id === run && gate.evidence_required);
  const events = data.log.filter(row => row.timeline && row.run_id === run);
  const recovery = data.recovery.filter(row => row.resource_type === "attempt" && attempts.some(a => a.attempt_id === row.resource_id));
  return <>
    <Panel title="Task and run">
      {active && task ? <>
        <label className="control">Inspect run<select value={run} onChange={event => setRun(event.target.value)}>
          {data.runs.map(item => <option key={item.run_id}>{item.run_id}</option>)}
        </select></label>
        <dl className="run-facts" aria-live="polite">
          <div><dt>Task</dt><dd>{task.title} · {task.task_id}</dd></div>
          <div><dt>Task state</dt><dd><Status value={task.state} /></dd></div>
          <div><dt>Run state</dt><dd><Status value={active.state} /></dd></div>
          <div><dt>Run created</dt><dd><time dateTime={active.created_at}>{active.created_at}</time></dd></div>
        </dl>
      </> : <p className="muted">No task/run associations in this snapshot.</p>}
    </Panel>
    <Panel title="Steps and attempts">
      <Table title="Steps" headers={["Step", "Kind", "State"]} rows={steps.map(step => [
        step.step_id, step.kind, <Status value={step.state} />,
      ])} />
      <Table title="Attempts" headers={["Attempt", "State", "Lease and fence"]} rows={attempts.map(item => [
        item.attempt_id, <Status value={item.state} />,
        <span><Status value={item.lease_status} /> · Fence {item.fence_generation}
          {item.lease_expires_at && <><br /><time dateTime={item.lease_expires_at}>{item.lease_expires_at}</time></>}</span>,
      ])} />
      {attempts.some(item => item.lease_status === "stale") && <Notice title="Stale lease">This lease is expired at the snapshot time. No work is resumed here.</Notice>}
    </Panel>
    <div className="operator-grid">
      <Panel title="Transition timeline"><Timeline rows={events} /></Panel>
      <Panel title="Artifacts and recovery">
        <p>{evidence.length ? "This run has restricted artifact evidence requirements." : "No artifact requirement is attached to this run."} Artifact contents and locations are withheld.</p>
        <Table title="Recovery records" headers={["Resource", "Reason", "State"]} rows={recovery.map(item => [
          item.resource_id, item.reason.replaceAll("_", " "), <Status value={item.state} />,
        ])} />
        <DisabledAction title="Reconcile attempt" />
      </Panel>
    </div>
  </>;
}

function Review({ data }: { data: Snapshot }) {
  return <>
    <Panel title="Human approval">
      <Table title="Approval gates" headers={["Gate and run", "Authority", "Evidence"]} rows={data.gates.map(row => [
        <span>{row.gate_id}<br />{row.run_id}</span>, <span>{row.required_role} · <Status value={row.state} /></span>,
        row.evidence_required ? "Required · restricted" : "Not required",
      ])} />
      <Table title="Recorded review decisions" headers={["Review", "Run", "Decision"]} rows={data.reviews.map(row => [
        row.review_id, row.run_id, row.decision.replaceAll("_", " "),
      ])} />
      <DisabledAction title="Approve publish" />
    </Panel>
    <Panel title="Publish status">
      <p>Emergency brake · <Status value={data.emergency_brake} /></p>
      {data.publishes.map(row => <article className="operator-publish" key={row.publish_operation_id}>
        <p><strong>{row.publish_operation_id}</strong> · <Status value={row.state} /></p>
        <dl className="run-facts">
          <div><dt>Reviewed head</dt><dd><code>{row.reviewed_head ?? "Unavailable"}</code></dd></div>
          <div><dt>Recorded target head</dt><dd><code>{row.observed_target_head ?? "Unavailable"}</code></dd></div>
        </dl>
        {row.target_drift && <Notice title="Target drift detected">The recovery record requires a fresh reconciliation before release.</Notice>}
      </article>)}
      {!data.publishes.length && <p className="muted">No publish operations in this snapshot.</p>}
      <DisabledAction title="Publish changes" />
    </Panel>
  </>;
}

function Events({ data }: { data: Snapshot }) {
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState("newest");
  const [page, setPage] = useState(0);
  const matching = data.audit_allowed ? data.log.filter(row => [row.action, row.correlation_id ?? ""]
    .some(value => value.toLowerCase().includes(filter.trim().toLowerCase()))) : [];
  const ordered = sort === "newest" ? [...matching].reverse() : matching;
  const pages = Math.ceil(ordered.length / size);
  return <>
    <Panel title="Audit timeline">
      {data.audit_allowed ? <>
        <div className="operator-controls">
          <label className="control">Filter audit by action or correlation<input type="search" value={filter}
            onChange={event => { setFilter(event.target.value); setPage(0); }} /></label>
          <label className="control">Sort audit<select value={sort}
            onChange={event => { setSort(event.target.value); setPage(0); }}>
            <option value="newest">Newest first</option><option value="oldest">Oldest first</option>
          </select></label>
        </div>
        <Table title="Audit records" headers={["Action", "Correlation", "Time (UTC)"]} rows={ordered
          .slice(page * size, page * size + size).map(row => [
            row.action, row.correlation_id ?? "Not recorded", <time dateTime={row.occurred_at}>{row.occurred_at}</time>,
          ])} />
        {pages > 0 && <nav className="pager" aria-label="Operator audit pages">
          <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
          <span role="status">Page {page + 1} of {pages}</span>
          <button type="button" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>Next</button>
        </nav>}
      </> : <Alert variant="warning" role="status"><AlertTitle>Audit access denied</AlertTitle>
        <AlertDescription>This role can see operational summaries but not the project audit.</AlertDescription></Alert>}
    </Panel>
    <Panel title="Outbox delivery">
      <Table title="Outbox records" headers={["Event", "Delivery", "Attempts"]} rows={data.outbox.map(row => [
        <span>{row.event_id}<br />{row.event_type}</span>, <Status value={row.published_at ? "delivered" : "pending"} />,
        row.attempts,
      ])} />
      <DisabledAction title="Replay event" />
    </Panel>
    <Panel title="Dead letters">
      {data.dead_letters.length > 0 && <Notice title="Dead letters require review">Inspect the reason and reconcile with an authorized operator.</Notice>}
      <Table title="Dead-letter records" headers={["Record", "Job", "Safe reason"]} rows={data.dead_letters.map(row => [
        row.dead_letter_id, row.job_id, row.reason.replaceAll("_", " "),
      ])} />
      <DisabledAction title="Reconcile dead letter" />
    </Panel>
  </>;
}

function Operator() {
  const [view, setView] = useState<View>("Overview");
  const [state, setState] = useState<FixtureState>("ready");
  const [role, setRole] = useState<Role>("project_admin");
  const item = fixtureStates[state];
  const catalogState = state === "incident" || state === "empty" ? state
    : state === "ready" || state === "stale" || state === "degraded" ? "ready" : undefined;
  const data = catalogState ? operatorFixture.views[`${catalogState}:${role}`] : null;

  return <div className="shell operator">
    <header className="heading">
      <div><p className="kicker">Mandor · Control plane</p><h1>Operator dashboard</h1>
        <p className="muted">Project visibility, evidence and recovery. Local fixtures only.</p></div>
      <Badge variant="primary-light" radius="full" size="xl">LOCAL / READ-ONLY</Badge>
    </header>
    <div className="panel operator-controls">
      <label className="control">View state<select value={state} onChange={event => setState(event.target.value as FixtureState)}>
        {Object.entries(fixtureStates).map(([value, fixture]) => <option key={value} value={value}>{fixture.label}</option>)}
      </select></label>
      <label className="control">Fixture role<select value={role} onChange={event => setRole(event.target.value as Role)}>
        <option value="project_admin">Project administrator</option><option value="worker">Worker</option>
      </select></label>
    </div>
    <nav className="operator-nav" aria-label="Operator views">{views.map(name => <button key={name}
      type="button" aria-current={view === name ? "page" : undefined} onClick={() => setView(name)}>{name}</button>)}</nav>
    <section className="operator-view" aria-labelledby="operator-view-title" aria-busy={state === "loading"}>
      <h2 id="operator-view-title">{view}</h2>
      <Alert variant={item.variant} role={state === "denied" || state === "error" ? "alert" : "status"}>
        <AlertTitle>{item.title}</AlertTitle><AlertDescription>{item.note}</AlertDescription>
      </Alert>
      {data && <div id="operator-records" key={`${state}:${role}:${view}`}>
        {view === "Overview" && <Overview data={data} />}
        {view === "Task and run detail" && <Detail data={data} />}
        {view === "Review and publish" && <Review data={data} />}
        {view === "Audit, outbox and dead letters" && <Events data={data} />}
      </div>}
    </section>
    <footer className="muted">ReUI · Synthetic evidence. No provider or production access.</footer>
  </div>;
}

createRoot(document.getElementById("root")!).render(<StrictMode><Operator /></StrictMode>);
