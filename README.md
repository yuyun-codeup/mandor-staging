# Mandor 2 Staging

Repository implementasi Mandor 2 pada fase private/staging.

## Source of truth

Desain, ADR, dan acceptance contract berada di repository private
[yuyun-codeup/mandor-workspace](https://github.com/yuyun-codeup/mandor-workspace).
Repository ini berisi source code, test, dan konfigurasi runtime. Produk lama
tidak menjadi target perubahan.

## Fase 0/1

Implementasi awal dibatasi pada satu project, satu primary repository, SQLite,
fake/local adapters, dan human publish gate. Provider nyata, cloud runner,
dashboard produksi, dan public publish ditunda sampai acceptance contract lulus.

Target vertical slice:

```text
task -> claim -> run -> fake attempt -> artifacts -> review
     -> human approval -> fake/local publish -> audit/outbox -> restart recovery
```

Semua core test harus berjalan tanpa network, credential, atau provider account.

## Development

Setelah environment Python 3.11 aktif:

```bash
python -m pip install -e ".[dev]"
pytest
ruff check .
```

Foundation fixture dan transition tests menjadi gate sebelum storage atau adapter
provider dikembangkan. Merge memerlukan hasil CI hijau pada commit yang sedang
direview.

Domain tidak boleh mengimpor adapter provider. Perubahan implementasi mengikuti
contract dan acceptance test pada workspace desain.

## Dashboard operator (local/fake)

Mulai dari [panduan uji pemilik](docs/owner-preview.md) untuk build bersih atau
bundle CI yang dapat dibuka di loopback. Gunakan [dashboard ReUI read-only](ui/dashboard/reui-preview/README.md) untuk
menjelajahi gambaran proyek sintetis, antrean, detail run/task, audit, dan
kasus UNKNOWN/dead-letter. Jalankan build lokal lalu buka lewat loopback. Ini
adalah titik masuk dashboard untuk #72, bukan rollout #27 atau uji staging.
