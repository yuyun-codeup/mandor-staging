# Object storage lokal Mandor

Untuk uji AWS S3 sandbox yang diotorisasi operator, lihat [adaptor S3 put/get](sandbox-s3.md). Jalur ini terpisah dari store lokal.

Issue #32 memiliki adapter `LocalObjectStorage` yang durable dan provider-neutral.
Adapter ini dipakai untuk pengembangan serta rehearsal lokal/fake; ia **tidak**
terhubung ke object store, provider, credential, staging, publish, atau production.

## Kontrak

`ObjectStorage` adalah protocol yang dipenuhi oleh `FakeObjectStorage` dan
`LocalObjectStorage`. Keduanya menyediakan:

- upload multipart `begin_upload` → `write` → `finalize` dengan SHA-256;
- finalize atomik, content-addressed, dan idempotent untuk digest yang sama;
- `head` untuk metadata tanpa membaca bytes dan `get` yang memverifikasi ukuran
  serta digest sebelum mengembalikan bytes;
- project isolation, metadata redaction, audit records, legal hold, retention,
  dan tombstone fail-closed;
- metadata-only/recovery checks melalui helper artifact rehearsal yang sama.

`LocalObjectStorage` menyimpan metadata, upload chunks, retention state, dan audit
di `metadata.sqlite`, lalu menulis canonical bytes secara atomik ke
`objects/<project>/<sha256>`. Membuka instance baru dengan root yang sama
memulihkan state yang telah difinalisasi. Upload yang belum difinalisasi tidak
terlihat lewat `head` atau `get`; `reconcile()` hanya membersihkan temporary file
yang tidak canonical dan tidak pernah membuat metadata baru.

## Contoh lokal

```python
from mandor.artifacts import LocalObjectStorage

store = LocalObjectStorage(".mandor-artifacts")
handle = store.put(
    "project-demo",
    b"hello",
    content_type="text/plain",
    metadata={"classification": "internal"},
)
assert store.get("project-demo", handle.digest) == b"hello"
```

Untuk migrasi atau restore fixture, gunakan `migrate_fixture`, `restore_batch`,
atau `rehearse_restore` dengan `ObjectStorage`; jangan membuat jalur restore
kedua yang mengganti database live. Sumber tidak dihapus selama migrasi dan
restore selalu memakai tujuan disposable.

## Gate yang tetap berlaku

CI dan fake/local evidence hanya membuktikan kontrak implementasi. Integrasi
object store nyata, pengukuran retention/SLO, backup-restore staging, dan
provider E2E tetap menunggu issue #12/#53, operator yang berwenang, reviewer
independen, dan keputusan go/no-go. `publish_authorized` tidak pernah berubah
menjadi `true` karena adapter ini atau karena CI hijau.

Validasi dari checkout bersih:

```sh
uv sync --locked
uv run --locked pytest
uv run --locked ruff check .
```

