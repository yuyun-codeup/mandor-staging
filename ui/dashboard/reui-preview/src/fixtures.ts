import auditPages from "./audit-pages.v1.json";
import backlogFixture from "./dispatch-backlog.v1.json";
import runFixture from "./runs.v1.json";

export const fixtureStates = {
  ready: { label: "Ready", title: "Snapshot ready", note: "Showing the synthetic project snapshot.", variant: "success", showRows: true },
  stale: { label: "Stale", title: "Stale snapshot", note: "Last synthetic update was 30 minutes ago.", variant: "warning", showRows: true },
  degraded: { label: "Degraded / offline", title: "Offline snapshot", note: "Showing cached fixture data only.", variant: "warning", showRows: true },
  empty: { label: "Empty", title: "No activity yet", note: "This fixture has no runs or tasks.", variant: "info", showRows: false },
  loading: { label: "Loading", title: "Loading snapshot", note: "No data is shown until a snapshot is available.", variant: "info", showRows: false },
  error: { label: "Error", title: "Could not load snapshot", note: "No project data is available.", variant: "destructive", showRows: false },
  denied: { label: "Permission denied", title: "Permission denied", note: "Project runs and tasks are not shown.", variant: "destructive", showRows: false },
  incident: { label: "Dead-letter", title: "Dead-letter snapshot", note: "Showing a synthetic attempt that needs review.", variant: "warning", showRows: true },
} as const;
export type FixtureState = keyof typeof fixtureStates;

type QueryRun = { run_id: string; workflow_id: string; state: string };

function runPresentation(state: string) {
  switch (state) {
    case "pending": return { status: "Pending", variant: "invert-light" } as const;
    case "running": return { status: "Running", variant: "info-light" } as const;
    case "succeeded": return { status: "Succeeded", variant: "success-light" } as const;
    case "failed": return { status: "Failed", variant: "destructive-light" } as const;
    case "cancelled": return { status: "Cancelled", variant: "invert-light" } as const;
    default: throw new Error("Invalid fixture run state");
  }
}

function presentRun(row: QueryRun) {
  return { id: row.run_id, workflow: row.workflow_id, ...runPresentation(row.state) };
}

// UI-only context. Timestamps, attempts and task links are not returned by the run projection.
export const runContext: Readonly<Record<string, { startedAt: string; attemptId: string } | undefined>> = {
  run_024: { startedAt: "2026-01-15T10:10:00Z", attemptId: "att_021" },
  run_023: { startedAt: "2026-01-15T10:05:00Z", attemptId: "att_020" },
  run_022: { startedAt: "2026-01-15T10:00:00Z", attemptId: "att_019" },
};

export const queueStages = {
  waiting: "Waiting", active: "Active", held: "Held", complete: "Complete",
} as const;

type Task = {
  readonly id: string;
  readonly title: string;
  readonly description: string;
  readonly stage: keyof typeof queueStages;
  readonly runId: string | null;
};

const tasks: readonly Task[] = [
  { id: "task_184", title: "Review recovery evidence", description: "Waiting for operator context.", stage: "waiting", runId: null },
  { id: "task_183", title: "Reconcile callback delivery", description: "This check uses a synthetic callback.", stage: "active", runId: "run_023" },
  { id: "task_181", title: "Validate artifact head", description: "Fixture only. No provider or artifact accessed.", stage: "complete", runId: "run_024" },
] as const;

type FixtureEvent =
  | { readonly kind: "run.completed"; readonly id: string; readonly runId: string }
  | {
      readonly kind: "attempt.dead_lettered";
      readonly id: string;
      readonly runId: string;
      readonly attemptId: string;
      readonly reason: string;
    };

export const deliveryStatuses = {
  delivered: { label: "Delivered", variant: "success-light" },
  pending: { label: "Pending", variant: "info-light" },
  dead_letter: { label: "Dead-letter", variant: "warning-light" },
} as const;

export type DeliveryStatus = keyof typeof deliveryStatuses;

type FixtureDelivery = {
  readonly eventId: string;
  readonly channel: "Audit" | "Notification";
  readonly status: DeliveryStatus;
  readonly attempts: number;
};

const currentDeliveries: readonly FixtureDelivery[] = [
  { eventId: "evt_041", channel: "Audit", status: "delivered", attempts: 1 },
  { eventId: "evt_040", channel: "Notification", status: "pending", attempts: 0 },
];

export type AuditRow = Readonly<{ audit_id: string; action: string; occurred_at: string }>;

export type AuditGroup = Readonly<{ action: string; pages: readonly (readonly AuditRow[])[] }>;

type FixtureSnapshot = {
  readonly dispatchBacklog: Readonly<Record<"pending" | "retry" | "unknown", number>>;
  readonly auditGroups: readonly AuditGroup[];
  readonly runs: ReadonlyArray<ReturnType<typeof presentRun>>;
  readonly tasks: readonly Task[];
  readonly events: readonly FixtureEvent[];
  readonly deliveries: readonly FixtureDelivery[];
};

const completedEvent = { kind: "run.completed", id: "evt_041", runId: "run_024" } as const;
const healthy: FixtureSnapshot = {
  dispatchBacklog: backlogFixture.healthy,
  auditGroups: auditPages.groups,
  runs: runFixture.healthy.map(presentRun),
  tasks,
  events: [completedEvent],
  deliveries: currentDeliveries,
};

const incident: FixtureSnapshot = {
  dispatchBacklog: backlogFixture.incident,
  auditGroups: auditPages.groups,
  runs: runFixture.incident.map(presentRun),
  deliveries: [
    ...currentDeliveries,
    { eventId: "evt_042", channel: "Notification", status: "dead_letter", attempts: 3 },
  ],
  tasks: tasks.map((task): Task => task.id === "task_184"
    ? { ...task, stage: "held", runId: "run_022" }
    : task),
  events: [
    completedEvent,
    {
      kind: "attempt.dead_lettered", id: "evt_042", runId: "run_022", attemptId: "att_019",
      reason: "The fixture retry limit was reached without a completion report.",
    },
  ],
};

export function readSnapshot(state: FixtureState): FixtureSnapshot | null {
  if (!fixtureStates[state].showRows) return null;
  return state === "incident" ? incident : healthy;
}
