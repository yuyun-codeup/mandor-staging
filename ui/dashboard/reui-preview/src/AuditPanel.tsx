import { useState } from "react";
import type { AuditGroup } from "./fixtures";

type AuditQuery = Readonly<{ action: string; page: number }>;
// The application read boundary evaluates these pages when the offline fixture is built.
export function AuditPanel({ groups }: { groups: readonly AuditGroup[] }) {
  const [query, setQuery] = useState<AuditQuery>({ action: "", page: 0 });
  const group = groups.find(candidate => candidate.action === query.action);
  const pages = group?.pages.length ?? 0;
  const page = Math.min(query.page, Math.max(0, pages - 1));
  const items = group?.pages[page] ?? [];
  return (
    <section className="panel run-panel" aria-labelledby="audit-heading">
      <h2 id="audit-heading">Project audit</h2>
      <p className="muted">Synthetic records from the project-scoped read model (UTC).</p>
      <label className="control"><span>Audit action</span>
        <select value={query.action} onChange={event => setQuery({ action: event.target.value, page: 0 })}>
          <option value="">All actions</option>
          {groups.map(group => group.action).filter(Boolean).map(action =>
            <option key={action} value={action}>{action}</option>
          )}
        </select>
      </label>
      {items.length > 0 ? <table>
        <caption className="sr-only">Synthetic project audit timeline</caption>
        <thead><tr><th scope="col">Record</th><th scope="col">Action</th><th scope="col">UTC</th></tr></thead>
        <tbody>{items.map(record => (
          <tr key={record.audit_id}>
            <td>{record.audit_id}</td><td>{record.action}</td>
            <td><time dateTime={record.occurred_at}>{record.occurred_at.slice(11, 19)}</time></td>
          </tr>
        ))}</tbody>
      </table> : <p>No audit records for this selection.</p>}
      {pages > 0 && <nav className="pager" aria-label="Audit pages">
        <button type="button" disabled={page === 0} onClick={() => setQuery({ ...query, page: page - 1 })}>Previous audit page</button>
        <span aria-live="polite">Page {page + 1} of {pages}</span>
        <button type="button" disabled={page + 1 >= pages} onClick={() => setQuery({ ...query, page: page + 1 })}>Next audit page</button>
      </nav>}
    </section>
  );
}
