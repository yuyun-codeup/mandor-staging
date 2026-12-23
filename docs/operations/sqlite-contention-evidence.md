# SQLite contention measurement protocol

Status: **measurement pending staging rehearsal**. This document intentionally
does not claim a production scale result. The current SQLite foundation uses WAL,
busy timeout, and short explicit transactions. A scale decision must use observed
data rather than a guessed threshold.

## Reproducible rehearsal

Run from an isolated staging checkout with no provider/network dependency:

1. Before timing, identify the actual staging database filesystem/mount and
   confirm all processes accessing that database are on one host. SQLite
   [WAL does not support a network filesystem](https://www.sqlite.org/wal.html#overview).
   Record the actual application connection's `journal_mode`, `synchronous`,
   `busy_timeout`, SQLite version and source ID; verify the build provenance
   against #53. If filesystem, host access, or provenance is unknown or
   incompatible with WAL, hold the matrix; a temporary fixture cannot prove
   the staging mount. Prepare a new disposable rehearsal database on the
   approved target with representative task/run/attempt/job/outbox rows.
2. Start N writer workers (N = 1, 2, 4, 8, 16) that each execute the same
   command mix for a fixed 5-minute window:
   - short immediate transaction inserting/updating a task or job;
   - idempotency replay;
   - outbox insert;
   - read-model query.
3. Record for every operation: start/end timestamp, transaction duration,
   lock/busy error, retry count, project scope, and correlation ID.
4. Restart one worker during the window, expire a lease, and run recovery scan.
   Record recovery latency and whether any duplicate mutation occurs.
5. Export only aggregate evidence: operation count, p50/p95/p99 latency,
   contention error rate, retry rate, WAL/database size, recovery completion, and
   test commit SHA. Do not export payloads, prompts, or secrets.

## Scope of recovery evidence

The current application store sets WAL with `synchronous=NORMAL`. SQLite
[documents](https://www.sqlite.org/pragma.html#pragma_synchronous) that an
acknowledged transaction in this mode may be rolled back after a system crash
or power failure. Worker/process restart and fixture reopen do not test that
class. Record measured process recovery time separately from the acceptable
loss of acknowledged records under host failure (owner decision; not inferred
from this test). If durability settings or storage must change, review and
benchmark the chosen exact configuration separately. Do not reuse the latency
numbers or claim host-failure evidence from this rehearsal.

## Decision thresholds (provisional)

| Signal | Continue SQLite | Trigger ADR/scale investigation |
| --- | --- | --- |
| Write lock/busy errors | < 0.1% | >= 0.1% for two windows |
| Transaction p95 | < 250 ms | >= 250 ms for two windows |
| Transaction p99 | < 1 s | >= 1 s |
| Recovery completion | 100% in < 15 min | any duplicate mutation or unresolved UNKNOWN |
| WAL growth | within retention/backup budget | unbounded growth or failed checkpoint |

A threshold breach opens an ADR and compares bounded SQLite tuning (batching,
transaction shortening, queue backpressure, checkpoint policy) against a
PostgreSQL migration. PostgreSQL is not introduced merely because it exists;
migration requires measured evidence, schema compatibility, backup/restore
rehearsal, and an owner.

## Evidence record template

- Run ID / commit SHA:
- Date window / operator:
- Actual application SQLite version / source ID / verified build provenance:
- Database filesystem/mount and single-host access verification:
- Effective journal mode / synchronous / busy timeout:
- Recovery failure class / acceptable acknowledged-record loss (owner decision, if set):
- Worker counts and command mix:
- p50 / p95 / p99 transaction latency:
- lock/busy errors and retry rate:
- recovery latency / duplicate-mutation check:
- WAL/database size and backup verification:
- Decision and ADR link:
- Reviewer:

Until this template is filled with staging data, production readiness remains
blocked even if local CI is green.

## Driver lokal multi-writer (bukan pengukuran staging)

[Driver concurrent writer](sqlite-concurrent-writers.md) mengukur 1/2/4/8/16 thread dan koneksi SQLite terpisah dengan workload pendek dan lease takeover fixture. Hasil ini berbeda dari harness serial serta window contoh di bawah; keduanya tidak memenuhi rehearsal staging #12/#53.

## Laporan fixture CI (bukan pengukuran staging)

Di tab **Actions → SQLite fixture evidence**, pilih **Run workflow** pada revisi yang
ingin diuji, atau buka run dari PR yang mengubah exporter, evaluator, atau fixture.
Unduh artefak `sqlite-fixture-<run-id>-<attempt>` dari halaman run (retensi 14 hari).
Arsip berisi satu file `sqlite-fixture.json`. Pada PR, `aggregate.commit_sha` adalah
SHA checkout yang benar-benar diuji, yang dapat berupa commit gabungan sementara.
`aggregate.run_id` dan `run_attempt` membedakan eksekusi dan percobaan ulang.

Reproduksi dari root checkout (ID 1 adalah contoh lokal, bukan ID run CI):

```sh
PYTHONPATH=src python tools/sqlite_benchmark_evidence.py \
  --commit-sha "$(git rev-parse HEAD)" --run-id 1 --run-attempt 1 \
  --windows tools/fixtures/sqlite-windows.v1.json
```

Dalam laporan versi 2, baca **dua sumber terpisah**:

- `aggregate`: enam konflik sengaja dipicu dan dipulihkan oleh harness serial
  yang memakai SQLite disposable. Jumlahnya deterministik; waktu bisa berbeda
  tiap run. Waktu kumulatif itu **bukan** p95/p99 dari traffic atau window staging.
- `synthetic_windows`: `history` dan `signals` berasal hanya dari contoh JSON
  eksplisit; `input_sha256` adalah digest byte input. Input standar mewakili
  dua slot sintetis berurutan tepat di ambang busy 0,1% dan p95 250 ms. Sinyal
  itu diharapkan bahkan jika timing harness rendah. Untuk mengulang hasilnya
  gunakan file dan SHA checkout yang sama.

Untuk menguji contoh lain, salin fixture dan ubah `previous` atau `current`.
Gunakan `null` untuk window yang tidak tersedia, bukan nol. Slot berbeda seri atau
terputus tidak memenuhi ambang dua window; sinyal satu-window tetap dievaluasi
saat window saat ini tersedia. File hilang, kunci hilang/duplikat, tipe salah,
dan agregat tidak konsisten menyebabkan exit nonzero tanpa laporan. Jangan
masukkan data operator atau produksi. Tidak adanya sinyal **bukan** persetujuan
rilis, ukuran kapasitas produksi, atau keputusan untuk migrasi database.
