# Observability lanjutan: local slice

Dokumen ini mencatat batas aman implementasi issue #33 pada fase staging.

## Batas arsitektur

- ObservabilityMetrics hanya menyimpan counter dan bounded observations di proses lokal.
- Label metrics menggunakan allow-list key dan nilai bounded; payload mentah atau nilai yang menyerupai secret tidak menjadi label.
- StructuredTraceLog menyimpan correlation ID, causation ID, event ID, operation, status, dan payload yang sudah di-redact serta dinormalisasi ke JSON-safe values.
- ProjectionConsumer membangun read model disposable dari event. Canonical state dan transactional outbox tetap menjadi sumber kebenaran.
- Tidak ada provider integration, network call, UI, atau side effect production.

## Ordering dan replay

Projection memakai sequence per project:

1. Event dengan sequence berikutnya langsung diterapkan.
2. Event yang melompati checkpoint masuk pending buffer dan berstatus buffered.
3. Saat gap datang, pending event didrain secara deterministik.
4. Event ID yang sudah diproses dan event dengan sequence lama berstatus replayed.
5. Event yang gagal diproyeksikan masuk dead-letter dengan payload aman.

rebuild(events) mengosongkan projection lalu mengurutkan event berdasarkan (project_id, sequence, event_id). Karena projection disposable, rebuild tidak menulis canonical state atau outbox.

## Checkpoint, lag, dan recovery

checkpoint(project_id) melaporkan sequence terakhir, pending count, dan dead-letter count. lag_visibility(head_sequences) memberi lag operator per project. recover_dead_letter() menerima event pengganti yang sudah diperbaiki dan hanya menghapus dead-letter setelah projection berhasil.

Bukti regression tersedia di tests/test_advanced_observability.py, meliputi:

- duplicate/replay dan out-of-order drain;
- deterministic rebuild;
- checkpoint dan lag;
- dead-letter recovery;
- secret redaction dan kategori trace;
- payload non-JSON yang dinormalisasi tanpa crash;
- schema version ditolak secara fail-closed.
