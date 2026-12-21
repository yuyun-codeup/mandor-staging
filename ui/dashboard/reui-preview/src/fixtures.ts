export const fixtureStates = {
  ready: { label: "Ready", title: "Snapshot ready", note: "Showing the synthetic project snapshot.", variant: "success", showRows: true },
  stale: { label: "Stale", title: "Stale snapshot", note: "Last synthetic update was 30 minutes ago.", variant: "warning", showRows: true },
  degraded: { label: "Degraded / offline", title: "Offline snapshot", note: "Showing cached fixture data only.", variant: "warning", showRows: true },
  empty: { label: "Empty", title: "No activity yet", note: "This fixture has no runs or tasks.", variant: "info", showRows: false },
  loading: { label: "Loading", title: "Loading snapshot", note: "No data is shown until a snapshot is available.", variant: "info", showRows: false },
  error: { label: "Error", title: "Could not load snapshot", note: "No project data is available.", variant: "destructive", showRows: false },
  denied: { label: "Permission denied", title: "Permission denied", note: "Project runs and tasks are not shown.", variant: "destructive", showRows: false },
} as const;
export type FixtureState = keyof typeof fixtureStates;

export const runs = [
  { id: "run_024", workflow: "feature-build", status: "Success", variant: "success-light" },
  { id: "run_023", workflow: "quality-check", status: "Running", variant: "info-light" },
  { id: "run_022", workflow: "incident-rehearsal", status: "UNKNOWN", variant: "warning-light" },
] as const;

export const tasks = [
  { id: "task_184", title: "Review recovery evidence", description: "Waiting for operator context." },
  { id: "task_183", title: "Reconcile callback delivery", description: "This check uses a synthetic callback." },
  { id: "task_181", title: "Validate artifact head", description: "Fixture only. No provider or artifact accessed." },
] as const;

export function readSnapshot(state: FixtureState) {
  return fixtureStates[state].showRows ? { runs, tasks } : null;
}
