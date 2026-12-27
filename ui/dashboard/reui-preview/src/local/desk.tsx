import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Badge } from "../vendor/reui/badge";
import { Alert, AlertDescription, AlertTitle } from "../vendor/reui/alert";
import {
  descriptions,
  get,
  groups,
  names,
  overview,
  records,
  sections,
  type Failure,
  type Overview,
  type Records,
  type Screen,
  type Section,
} from "./api";
import { PilotDesk } from "./pilot";
import "./desk.css";

const human = (s: string) =>
  s.replaceAll("_", " ").replaceAll("-", " ").replace(/^./, (x) => x.toUpperCase());
const when = (s: string) =>
  new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    timeZone: "UTC",
  }).format(new Date(s)) + " UTC";
const disabledAction: Partial<Record<Section, string>> = {
  gates: "Approve gate",
  reviews: "Submit review",
  publishes: "Publish",
  recovery: "Retry recovery",
  deadletters: "Replay delivery",
  config: "Activate configuration",
};
const related: Partial<Record<Section, Section[]>> = {
  tasks: ["runs", "publishes"],
  runs: ["steps", "attempts", "gates", "reviews"],
  steps: ["attempts", "gates", "reviews"],
};
type Route = {
  view: Screen;
  page: number;
  status: string;
  ref: string;
  parent: string;
};
const route = (view: Screen): Route => ({
  view,
  page: 0,
  status: "",
  ref: "",
  parent: "",
});
type Load<T> = { key: string; data?: T; error?: Failure; at?: number };
function useSource<T>(path: string, epoch: number, decode: (v: unknown) => T) {
  const [load, setLoad] = useState<Load<T>>({ key: "" });
  const key = path + "|" + epoch;
  useEffect(() => {
    if (!path) return;
    const c = new AbortController();
    get(path, c.signal)
      .then((raw) => decode(raw))
      .then((data) => {
        if (!c.signal.aborted) setLoad({ key, data, at: Date.now() });
      })
      .catch((err: unknown) => {
        if (!c.signal.aborted)
          setLoad({
            key,
            error:
              err instanceof Error &&
              ["denied", "missing"].includes(err.message)
                ? (err.message as Failure)
                : "source",
          });
      });
    return () => c.abort();
  }, [key]); // decoder is selected by route, included in path
  return load.key === key ? load : { key };
}
function Tag({ value }: { value: string }) {
  const tone = [
    "running",
    "active",
    "delivered",
    "approved",
    "succeeded",
    "readable",
  ].includes(value)
    ? "green"
    : [
          "unknown",
          "waiting",
          "waiting_gate",
          "pending",
          "quarantined",
          "reconciling",
          "blocked",
        ].includes(value)
      ? "amber"
      : ["failed", "rejected", "timed_out"].includes(value)
        ? "red"
        : "slate";
  return (
    <Badge radius="full" variant="secondary" className={"status " + tone}>
      {human(value)}
    </Badge>
  );
}
function Notice({
  status,
  onRetry,
}: {
  status: Failure | "loading" | "stale";
  onRetry: () => void;
}) {
  const text = {
    denied: [
      "Access is restricted",
      "This session cannot read this view. Open the private URL from the local launcher; browser input cannot change your role.",
    ],
    missing: [
      "Record not found",
      "This record is no longer visible in this project or the link came from a different session.",
    ],
    source: [
      "Source unavailable",
      "No fixture or cached values are shown. Check that the local source is compatible and readable.",
    ],
    loading: [
      "Reading local records",
      "Fetching the current project-scoped projection.",
    ],
    stale: [
      "Refresh required",
      "This reading is more than a minute old. Refresh rereads the same sealed backup; a newer snapshot needs a new session.",
    ],
  }[status];
  return (
    <Alert
      variant={status === "loading" ? "info" : "warning"}
      className="notice"
      role={status === "loading" ? "status" : "alert"}
    >
      <AlertTitle>{text[0]}</AlertTitle>
      <AlertDescription>
        {text[1]}
        {status !== "loading" && <button onClick={onRetry}>Retry read</button>}
      </AlertDescription>
    </Alert>
  );
}
function App() {
  const [r, setRoute] = useState(route("overview"));
  const [epoch, setEpoch] = useState(0);
  const [clock, setClock] = useState(Date.now());
  const h = useRef<HTMLHeadingElement>(null);
  const [moved, setMoved] = useState(false);
  const go = (next: Route) => {
    setMoved(true);
    setRoute(next);
  };
  const refresh = () => {
    setClock(Date.now());
    setEpoch((x) => x + 1);
  };
  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 5000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
    if (moved) h.current?.focus();
  }, [r.view, r.ref, moved]);
  const top = useSource<Overview>("/api/v1/overview", epoch, overview);
  const isList = sections.includes(r.view as Section),
    view = r.view as Section;
  const allowed =
    top.data?.views.find((c) => c.id === r.view)?.allowed === true;
  const path =
    isList && allowed
      ? "/api/v1/views/" +
        view +
        (r.ref
          ? "/" + r.ref
          : "?page=" +
            r.page +
            "&status=" +
            encodeURIComponent(r.status) +
            (r.parent ? "&parent=" + encodeURIComponent(r.parent) : ""))
      : "";
  const data = useSource<Records>(path, epoch, (v) =>
    records(v, view, !!r.ref),
  );
  const err =
    top.error ??
    (!top.data
      ? "loading"
      : isList && !allowed
        ? "denied"
        : isList
          ? (data.error ?? (!data.data ? "loading" : undefined))
          : undefined);
  const at = isList ? data.at : top.at;
  const stale = at !== undefined && clock - at > 60_000;
  const problem = err ?? (stale ? "stale" : undefined);
  const title =
    r.view === "overview"
      ? "Project overview"
      : r.view === "capabilities"
        ? "Access & capabilities"
        : names[view];
  const dataTime = isList ? data.data?.as_of : top.data?.as_of;
  const badge = (s: string) => <Tag value={s} />;
  const buttons = (key: Screen, label: string) => (
    <button
      key={key}
      className={"navItem " + (r.view === key ? "picked" : "")}
      aria-current={r.view === key ? "page" : undefined}
      onClick={() => go(route(key))}
    >
      {label}
    </button>
  );
  const detail = data.data?.items[0];
  return (
    <div className="desk">
      <a className="skip" href="#workspace">
        Skip to workspace
      </a>
      <aside className="rail">
        <div className="brand">
          <span className="mark" aria-hidden="true">
            M
          </span>
          <span>
            mandor<span className="brandDot">.</span>
          </span>
        </div>
        <label className="mobileNav">
          Workspace view
          <select
            value={r.view}
            onChange={(e) => go(route(e.target.value as Screen))}
          >
            <option value="overview">Overview</option>
            {Object.entries(groups).map(([group, ids]) => (
              <optgroup key={group} label={group}>
                {ids.map((id) => (
                  <option key={id} value={id}>
                    {names[id]}
                  </option>
                ))}
              </optgroup>
            ))}
            <option value="capabilities">Access &amp; capabilities</option>
          </select>
        </label>
        <div className="navTitle">Operator desk</div>
        <nav aria-label="Workspace navigation">
          {buttons("overview", "Overview")}
          {Object.entries(groups).map(([group, ids]) => (
            <div className="navGroup" key={group}>
              <strong>{group}</strong>
              {ids.map((id) => buttons(id, names[id]))}
            </div>
          ))}
          {buttons("capabilities", "Access & capabilities")}
        </nav>
        <div className="railNote">
          <span className="dot" /> Local session
        </div>
      </aside>
      <main id="workspace">
        <header className="bar">
          <span>
            Workspace <b>/</b> Operator desk
          </span>
          <span className="mode">
            <span className="dot" /> Read-only
          </span>
        </header>
        <div className="canvas">
          <div className="eyebrow">
            <span className="tick" /> PROJECT CONTROL
          </div>
          <div className="heading">
            <div>
              <h1 ref={h} tabIndex={-1}>
                {title}
              </h1>
              <p>
                {r.view === "overview"
                  ? "A clear view of execution, decisions and delivery in the bound project."
                  : r.view === "capabilities"
                    ? "What this local session can observe, and what stays outside its authority."
                    : descriptions[view]}
              </p>
            </div>
            <button className="refresh" onClick={refresh}>
              ↻ Refresh
            </button>
          </div>
          {problem ? (
            <Notice status={problem} onRetry={refresh} />
          ) : r.view === "overview" && top.data ? (
            <>
              <section className="hero" aria-label="Local source">
                <div className="eyebrow">SOURCE / 01</div>
                <h2>Local SQLite</h2>
                <p>
                  Reading the sealed backup selected at launch. Refresh rereads this snapshot, not a live system.
                </p>
                <div className="heroFacts">
                  <span>
                    <small>STORAGE</small>Readable
                  </span>
                  <span>
                    <small>BOUND ROLE</small>
                    {human(top.data.role)}
                  </span>
                  <span>
                    <small>PROVIDER</small>Disabled
                  </span>
                </div>
                <div className="observedHealth">
                  Last recorded project health:{" "}
                  {top.data.health_observation
                    ? human(top.data.health_observation.state) +
                      " · " +
                      top.data.health_observation.observed_at
                    : "No observation recorded"}
                  . This is not a current provider check.
                </div>
              </section>
              <div className="sectionTitle">
                <div>
                  <span className="eyebrow">WORKSPACE INDEX</span>
                  <h2>Operational lanes</h2>
                </div>
              </div>
              <div className="lanes">
                {Object.entries(groups).map(([group, ids], i) => (
                  <section className="lane" key={group}>
                    <div className="laneHeader">
                      <span className="index">0{i + 1}</span>
                      <h3>{group}</h3>
                    </div>
                    {ids.map((id) => {
                      const card = top.data!.views.find((c) => c.id === id)!;
                      return (
                        <button
                          key={id}
                          className="laneLink"
                          onClick={() => go(route(id))}
                        >
                          <span>{names[id]}</span>
                          <b>{card.allowed ? card.count : "Restricted"}</b>
                          <span aria-hidden="true">↗</span>
                        </button>
                      );
                    })}
                  </section>
                ))}
              </div>
            </>
          ) : r.view === "capabilities" ? (
            <section className="surface">
              <p className="eyebrow">CAPABILITY MATRIX</p>
              <h2>Read, never operate</h2>
              <dl className="capList">
                <div>
                  <dt>Project records</dt>
                  <dd>
                    Available to this bound project and role only. Record
                    handles are private to this session; free text and payloads
                    are withheld.
                  </dd>
                </div>
                <div>
                  <dt>Audit details</dt>
                  <dd>
                    {top.data?.views.find((c) => c.id === "audit")?.allowed
                      ? "Available in this session."
                      : "Not permitted by this session’s role."}
                  </dd>
                </div>
                <div>
                  <dt>Plugin bindings</dt>
                  <dd>
                    {top.data?.plugins.state === "connected" ? (
                      top.data.plugins.items.length ? (
                        <ul>
                          {top.data.plugins.items.map((i, n) => (
                            <li key={n}>
                              {human(i.name)} ·{" "}
                              {i.enabled ? "Enabled" : "Disabled"} · revision{" "}
                              {i.revision}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        "Connected; no installed bindings in this project."
                      )
                    ) : top.data?.plugins.state === "unavailable" ? (
                      "The explicitly attached registry could not be read. No binding data is shown."
                    ) : (
                      "Not connected. The registry is separate; this does not mean no plugins are installed."
                    )}
                  </dd>
                </div>
                <div>
                  <dt>Workflow definitions</dt>
                  <dd>
                    Only persisted workflow version pins are observable. A
                    workflow authoring registry is not attached.
                  </dd>
                </div>
                <div>
                  <dt>Provider & release health</dt>
                  <dd>
                    Not assessed. Database readability does not certify staging,
                    release readiness or any provider.
                  </dd>
                </div>
                <div>
                  <dt>Commands</dt>
                  <dd>
                    Approval, publishing, retry, configuration edits and
                    deployment are not exposed. No write routes are mounted.
                  </dd>
                </div>
              </dl>
            </section>
          ) : isList && data.data ? (
            <section className="surface">
              {r.ref && detail ? (
                <>
                  <button
                    className="back"
                    onClick={() => go({ ...r, ref: "" })}
                  >
                    ← Back to records
                  </button>
                  <div className="recordHead">
                    <div>
                      <p className="eyebrow">RECORD DETAIL</p>
                      <h2>Record {detail.ref.slice(0, 8).toUpperCase()}</h2>
                    </div>
                    {badge(detail.state)}
                  </div>
                  <dl className="capList">
                    {detail.fields?.map((f) => (
                      <div key={f.label}>
                        <dt>{f.label}</dt>
                        <dd>
                          {f.view && f.value ? (
                            <button
                              className="reference"
                              onClick={() =>
                                go({ ...route(f.view!), ref: String(f.value) })
                              }
                            >
                              Open {names[f.view]} ·{" "}
                              {String(f.value).slice(0, 8)}
                            </button>
                          ) : f.value === null ? (
                            "Not available"
                          ) : (
                            String(f.value)
                          )}
                        </dd>
                      </div>
                    ))}
                  </dl>
                  {view === "runs" && (
                    <div className="related">
                      <h3>Specify workflow</h3>
                      {detail.specify?.state === "observed" ? (
                        <div>
                          <p>
                            Recorded simulation: {detail.specify.run_state}.
                            Synthetic only; release stays HOLD.
                          </p>
                          <ol>
                            {detail.specify.steps?.map((s, i) => (
                              <li key={i}>
                                Step {i + 1}: {s}
                              </li>
                            ))}
                          </ol>
                        </div>
                      ) : (
                        <p>
                          {detail.specify?.state === "not_attached"
                            ? "No Specify preview registry is attached."
                            : "No readable, project-bound preview is available for this run."}
                        </p>
                      )}
                    </div>
                  )}
                  {disabledAction[view] && (
                    <div className="related">
                      <button
                        className="back"
                        disabled
                        aria-describedby="authority-note"
                      >
                        {disabledAction[view]}
                      </button>
                      <p id="authority-note">
                        Not enabled: this dashboard can inspect records but
                        cannot change them.
                      </p>
                    </div>
                  )}
                  {related[view] && (
                    <div className="related">
                      <h3>Related records</h3>
                      {related[view]!.map((s) => (
                        <button
                          key={s}
                          className="reference"
                          onClick={() =>
                            go({ ...route(s), parent: view + ":" + r.ref })
                          }
                        >
                          View {names[s]}
                        </button>
                      ))}
                    </div>
                  )}
                </>
              ) : (
                <>
                  {r.parent && (
                    <div className="scopeTag">
                      Filtered to related records{" "}
                      <button className="back" onClick={() => go(route(view))}>
                        Clear relationship
                      </button>
                    </div>
                  )}
                  <div className="listHead">
                    <h2>Project records</h2>
                    <label>
                      Filter by status{" "}
                      <select
                        value={r.status}
                        onChange={(e) =>
                          go({ ...r, status: e.target.value, page: 0, ref: "" })
                        }
                      >
                        <option value="">All statuses</option>
                        {data.data.states.map((s) => (
                          <option key={s} value={s}>
                            {human(s)}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  {!data.data.items.length ? (
                    <div className="empty">
                      <span aria-hidden="true">∅</span>
                      <h3>
                        {r.status
                          ? "No matching records"
                          : "No records to show"}
                      </h3>
                      <p>
                        {r.status
                          ? "Choose another status to widen this view."
                          : "This project has no records on this page yet."}
                      </p>
                    </div>
                  ) : (
                    <ul className="records" aria-label={title + " records"}>
                      {data.data.items.map((item) => (
                        <li key={item.ref}>
                          <button onClick={() => go({ ...r, ref: item.ref })}>
                            <span className="handle">
                              Record {item.ref.slice(0, 8).toUpperCase()}
                            </span>
                            {badge(item.state)}
                            <span className="chev" aria-hidden="true">
                              →
                            </span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                  <div className="pager">
                    <span>Page {r.page + 1}</span>
                    <div>
                      <button
                        disabled={!r.page}
                        onClick={() => go({ ...r, page: r.page - 1 })}
                      >
                        Previous
                      </button>
                      <button
                        disabled={!data.data.has_next}
                        onClick={() => go({ ...r, page: r.page + 1 })}
                      >
                        Next
                      </button>
                    </div>
                  </div>
                </>
              )}
            </section>
          ) : null}
          <footer>
            <span>
              <span className="dot" /> Sealed snapshot
            </span>
            <span>
              {dataTime && !problem
                ? "Read " + when(dataTime)
                : "No current observation"}
            </span>
          </footer>
        </div>
      </main>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(location.pathname === "/sandbox" ? <PilotDesk /> : <App />);
