import { useState } from "react";
import type { AuditRow } from "./fixtures";

type AuditQuery = Readonly<{ action: string; page: number }>;
const pageSize = 2;

// Read only from the scoped, sanitized snapshot in canonical read-model order.
function readAuditPage(records: readonly AuditRow[], query: AuditQuery) {
  const matches = query.action ? records.filter(row => row.action === query.action) : records;
  const pages = Math.ceil(matches.length / pageSize);
  const page = Math.min(query.page, Math.max(0, pages - 1));
  return { items: matches.slice(page * pageSize, (page + 1) * pageSize), page, pages };
}

export function AuditPanel({ records }: { records: readonly AuditRow[] }) {
  const [query, setQuery] = useState<AuditQuery>({ action: "", page: 0 });
  const { items, page, pages } = readAuditPage(records, query);
  return (
    <section className="panel run-panel" aria-labelledby="audit-heading">
      <h2 id="audit-heading">Project audit</h2>
      <p className="muted">Synthetic records from the project-scoped read model (UTC).</p>
      <label className="control"><span>Audit action</span>
        <select value={query.action} onChange={event => setQuery({ action: event.target.value, page: 0 })}>
          <option value="">All actions</option>
          {Array.from(new Set(records.map(row => row.action))).sort().map(action =>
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
