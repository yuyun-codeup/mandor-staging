import { useEffect, useState } from "react";
import { Badge } from "../vendor/reui/badge";
import { Alert, AlertTitle, AlertDescription } from "../vendor/reui/alert";
import { get } from "./api";

const labels = {
  pending: ["awaiting_runner", "Pending", "The runner had not started."],
  running: ["runner_active", "Running", "The job was still in progress."],
  succeeded: ["acceptance_job_passed", "Succeeded", "The acceptance job passed."],
  failed: ["run_not_successful", "Failed", "The run did not finish successfully."],
  unknown: ["unrecognized_run_state", "Unknown", "The provider state could not be classified."],
} as const;

type Report = { state: keyof typeof labels; pin: string; attempt: number; role: string };
function decode(raw: unknown): Report {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw Error();
  const v = raw as Record<string, unknown>;
  if (v.schema !== 1 || v.mode !== "sandbox_observation" ||
      v.publish_authorized !== false || v.release_authorized !== false ||
      typeof v.state !== "string" || !Object.prototype.hasOwnProperty.call(labels, v.state) ||
      v.reason !== labels[v.state as keyof typeof labels][0] ||
      typeof v.role !== "string" || !["operator", "project_admin", "auditor"].includes(v.role) ||
      typeof v.pin !== "string" || !/^[0-9a-f]{12}$/.test(v.pin) ||
      !Number.isSafeInteger(v.attempt) || Number(v.attempt) < 1) throw Error();
  return { state: v.state as keyof typeof labels, pin: v.pin, attempt: Number(v.attempt), role: v.role };
}

export function PilotDesk() {
  const [data, setData] = useState<Report>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const abort = new AbortController();
    get("/api/v1/overview", abort.signal).then(decode).then(report => {
      if (!abort.signal.aborted) setData(report);
    }).catch(() => { if (!abort.signal.aborted) setFailed(true); });
    return () => abort.abort();
  }, []);
  return (
    <main className="pilotDesk">
      <header className="bar"><b>mandor. / Operator desk</b><span className="mode">Read-only</span></header>
      <div className="canvas">
        <div className="eyebrow">SANDBOX / ACCEPTANCE</div>
        <div className="heading"><div><h1>Sandbox observation</h1>
          <p>A frozen report selected on this workstation, not a live monitor.</p></div></div>
        {failed ? <Alert variant="warning" role="alert"><AlertTitle>Report unavailable</AlertTitle>
          <AlertDescription>No fixture or cached result is shown. Open the private session from the launcher.</AlertDescription></Alert> :
         !data ? <p role="status">Opening the local report…</p> : <>
          <section className="hero" aria-label="Operator-selected report"><div className="eyebrow">SOURCE / GITHUB ACTIONS</div>
            <h2>Acceptance workflow</h2>
            <Badge variant="secondary" radius="full">{labels[data.state][1]}</Badge>
            <p>{labels[data.state][2]} This is the reported outcome at capture time.</p>
            <div className="heroFacts"><span><small>REVIEWED COMMIT</small>{data.pin}</span>
              <span><small>RUN ATTEMPT</small>{data.attempt}</span>
              <span><small>SESSION ROLE</small>{data.role.replace("_"," ")}</span></div>
          </section>
          <section className="surface"><h2>What this establishes</h2>
            <p>The file matches the project, repository, revision, workflow and run selected at launch. Mandor has not authenticated the file or rechecked GitHub in this session.</p>
            <p>No tasks, approvals or releases are inferred. To see a newer observation, capture a new report and start a new session.</p>
            <Badge variant="secondary" radius="full">Release on hold</Badge>
          </section></>}
      </div>
    </main>
  );
}
