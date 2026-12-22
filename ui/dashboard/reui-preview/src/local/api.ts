export const groups = {
  Delivery: ["tasks", "runs", "steps", "attempts"],
  Assurance: ["recovery", "gates", "reviews", "publishes"],
  Signals: ["audit", "outbox", "deadletters"],
  Workspace: ["workflows", "config"],
} as const;
export type Section = (typeof groups)[keyof typeof groups][number];
export type Screen = Section | "overview" | "capabilities";
export const sections = Object.values(groups).flat() as Section[];
export const names: Record<Section, string> = {
  tasks: "Tasks",
  runs: "Runs",
  steps: "Steps",
  attempts: "Attempts",
  recovery: "Recovery",
  gates: "Approval gates",
  reviews: "Reviews",
  publishes: "Publish status",
  audit: "Audit trail",
  outbox: "Outbox",
  deadletters: "Dead letters",
  workflows: "Workflow pins",
  config: "Configuration",
};
export const descriptions: Record<Section, string> = {
  tasks: "Track work from intake through review.",
  runs: "Follow each execution and the workflow it was pinned to.",
  steps: "Inspect the stages that make up each run.",
  attempts: "Inspect execution state and fencing generations.",
  recovery: "Check stored recovery outcomes and recorded reasons.",
  gates: "See which human decisions are still waiting.",
  reviews: "Read decisions already recorded against a run.",
  publishes: "Inspect publish outcomes, without authorizing a publish.",
  audit: "See the project’s recorded audit events.",
  outbox: "Inspect pending and delivered events.",
  deadletters: "Inspect deliveries retained for investigation.",
  workflows: "See the workflow versions actually referenced by runs.",
  config: "Inspect revision metadata and the active configuration pointer.",
};
export type Card = { id: Section; allowed: boolean; count: number | null };
export type Overview = {
  mode: "local_read_only";
  role: string;
  storage: "readable";
  as_of: string;
  views: Card[];
  plugins: {
    state: "not_attached" | "unavailable" | "connected";
    items: {
      name: "fake-tracker" | "orca" | "specify" | "other";
      enabled: boolean;
      revision: number;
    }[];
  };
  health_observation: { state: "ok" | "degraded"; observed_at: string } | null;
};
export type Cell = {
  label: string;
  value: string | number | null;
  view?: Section;
};
export type Row = {
  ref: string;
  state: string;
  fields?: Cell[];
  specify?: {
    state: "observed" | "unavailable" | "not_attached";
    run_state?: string;
    steps?: string[];
  };
};
export type Records = {
  view: Section;
  states: string[];
  items: Row[];
  page: number;
  has_next: boolean;
  as_of: string;
};
const refPattern = /^[a-f0-9]{24}$/;
const statePattern = /^[a-z_]{1,32}$/;
const labels = new Set([
  "Revision",
  "Created",
  "Task",
  "Workflow pin",
  "Configuration",
  "Run",
  "Step kind",
  "Role",
  "Step",
  "Fence generation",
  "Reason",
  "Updated",
  "Required role",
  "Event",
  "Recorded",
  "Delivery attempts",
  "Published",
  "Runs using this pin",
  "Catalog workflow",
]);
const time = (v: unknown) =>
  typeof v === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(v);
const object = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
export function overview(v: unknown): Overview {
  if (
    !object(v) ||
    v.schema !== 1 ||
    v.mode !== "local_read_only" ||
    v.storage !== "readable" ||
    v.provider !== "disabled" ||
    v.release !== "not_authorized" ||
    !time(v.as_of) ||
    !["operator", "worker", "reviewer", "auditor", "project_admin"].includes(
      String(v.role),
    ) ||
    !Array.isArray(v.views) ||
    v.views.length !== sections.length ||
    new Set(v.views.map((x) => x?.id)).size !== sections.length ||
    !v.views.every(
      (c) =>
        object(c) &&
        sections.includes(c.id as Section) &&
        typeof c.allowed === "boolean" &&
        (c.allowed
          ? Number.isSafeInteger(c.count as number) && Number(c.count) >= 0
          : c.count === null),
    )
  )
    throw Error("source");
  const plug = v.plugins;
  if (
    !object(plug) ||
    !["not_attached", "unavailable", "connected"].includes(
      String(plug.state),
    ) ||
    !Array.isArray(plug.items) ||
    plug.items.length > 128 ||
    (plug.state !== "connected" && plug.items.length > 0) ||
    !plug.items.every(
      (i) =>
        object(i) &&
        ["fake-tracker", "orca", "specify", "other"].includes(String(i.name)) &&
        typeof i.enabled === "boolean" &&
        Number.isSafeInteger(i.revision),
    )
  )
    throw Error("source");
  const health = v.health_observation;
  if (
    health !== null &&
    (!object(health) ||
      !["ok", "degraded"].includes(String(health.state)) ||
      !time(health.observed_at))
  )
    throw Error("source");
  return v as unknown as Overview;
}
export function records(
  v: unknown,
  section: Section,
  detail: boolean,
): Records {
  if (
    !object(v) ||
    v.schema !== 1 ||
    v.view !== section ||
    !time(v.as_of) ||
    typeof v.has_next !== "boolean" ||
    !Number.isSafeInteger(v.page) ||
    Number(v.page) < 0 ||
    !Array.isArray(v.states) ||
    !v.states.every((s) => typeof s === "string" && statePattern.test(s)) ||
    !Array.isArray(v.items) ||
    v.items.length > (detail ? 1 : 12) ||
    (detail && v.items.length !== 1)
  )
    throw Error("source");
  const states = v.states;
  for (const r of v.items) {
    if (
      !object(r) ||
      typeof r.ref !== "string" ||
      !refPattern.test(r.ref) ||
      !states.includes(r.state)
    )
      throw Error("source");
    if (section === "runs" && detail) {
      const sp = r.specify;
      if (
        !object(sp) ||
        !["not_attached", "unavailable", "observed"].includes(String(sp.state))
      )
        throw Error("source");
      if (
        sp.state === "observed" &&
        (!["PAUSED", "COMPLETED", "REJECTED", "FAILED"].includes(
          String(sp.run_state),
        ) ||
          sp.evidence !== "synthetic_only" ||
          !Array.isArray(sp.steps) ||
          sp.steps.length > 128 ||
          !sp.steps.every((s) =>
            [
              "PENDING",
              "SIMULATED",
              "PAUSED",
              "APPROVED",
              "REJECTED",
              "FAILED",
              "PASSED",
              "SKIPPED",
              "NOT_RUN",
            ].includes(String(s)),
          ))
      )
        throw Error("source");
    }
    if (
      detail &&
      (!Array.isArray(r.fields) ||
        !r.fields.every(
          (f) =>
            object(f) &&
            labels.has(String(f.label)) &&
            (f.view
              ? sections.includes(f.view as Section) &&
                (f.value === null ||
                  (typeof f.value === "string" && refPattern.test(f.value)))
              : f.value === null ||
                Number.isSafeInteger(f.value) ||
                (typeof f.value === "string" &&
                  (time(f.value) || /^[a-z_.]{1,48}$/.test(f.value)))),
        ))
    )
      throw Error("source");
  }
  return v as unknown as Records;
}
const key = "mandor.operator.session";
function readSession(): string {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const supplied = fragment.get("session");
  history.replaceState(null, "", location.pathname);
  try {
    if (supplied !== null) {
      sessionStorage.removeItem(key);
      if (/^[A-Za-z0-9_-]{43}$/.test(supplied))
        sessionStorage.setItem(key, supplied);
    }
    return sessionStorage.getItem(key) ?? "";
  } catch {
    return supplied && /^[A-Za-z0-9_-]{43}$/.test(supplied) ? supplied : "";
  }
}
const session = readSession();
export type Failure = "denied" | "missing" | "source";
export async function get(path: string, signal: AbortSignal): Promise<unknown> {
  if (!session) throw Error("denied");
  const response = await fetch(path, {
    method: "GET",
    mode: "same-origin",
    credentials: "omit",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
    headers: { "X-Mandor-Session": session },
    signal,
  });
  if (!response.ok)
    throw Error(
      response.status === 403
        ? "denied"
        : response.status === 404
          ? "missing"
          : "source",
    );
  return response.json();
}
