# Durable project scope and quotas

`mandor.project_access.DurableProjectAccessController` is the local, provider-neutral
implementation of the multi-project boundary. It is intentionally separate from
provider credentials and from the human publish gate.

## What it owns

- Project membership and the least-privilege role matrix.
- Atomic, persisted quotas for concurrency, artifact bytes, retention, and queue depth.
- Project-prefixed and digest-based storage keys.
- Cross-project read/write denial with stable reason codes.
- Append-only access and quota audit records.
- A project-only snapshot export/restore path that leaves neighboring projects unchanged.

Use opaque actor and project identifiers. A secret, token, credential, raw payload, or
filesystem path must never be put into an identifier, audit row, or quota snapshot.

## Local use

```python
from mandor.project_access import DurableProjectAccessController, Role

with DurableProjectAccessController("mandor-access.sqlite") as access:
    access.register_project("project-a", owner_actor_id="operator-a")
    access.grant_role("project-a", "worker-a", Role.WORKER)
    access.reserve("project-a", "concurrency", actor_id="worker-a")
```

The controller uses SQLite transactions and foreign keys. Reopen the same database to
recover roles, usage, and audit history. `export_project()` and `restore_project()` are
bounded local snapshots; they are not staging backup evidence.

## Verification

Run the complete suite with the locked project toolchain:

```sh
uv sync --locked
uv run --locked pytest tests/test_project_access_durable.py -q
uv run --locked ruff check src/mandor/project_access.py tests/test_project_access_durable.py
```

This feature is local/fake-only. A staging rehearsal is still required before using
operational measurements or claiming production readiness. No provider, network,
credential, publish, deploy, or release side effect is enabled by this controller.
