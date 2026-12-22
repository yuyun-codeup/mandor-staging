# Contributing to Mandor 2

Repository ini mengikuti workflow pull-based dengan `main` sebagai integration
branch. `main` bukan bukti bahwa sistem sudah production-ready.

## Source of truth

- Desain, ADR, dan acceptance contract: `yuyun-codeup/mandor-workspace`.
- Source code, tests, dan runtime configuration: `yuyun-codeup/mandor-staging`.
- Produk lama tidak menjadi target perubahan.

## Worker queue

1. Pilih issue paling awal yang semua dependency-nya sudah selesai dan belum
   diklaim.
2. Claim issue dengan mencatat worker/branch pada issue atau koordinasi yang
   ditetapkan oleh koordinator.
3. Satu issue hanya boleh memiliki satu implementation owner pada satu waktu.
4. Jika terblokir, catat blocker, jangan mengerjakan issue yang dependensinya
   belum lulus.
5. Setelah PR selesai atau terblokir, worker mengambil issue ready berikutnya
   yang kompatibel.

Koordinator menjaga dependency DAG, mencegah double assignment, melakukan
requeue, dan menggabungkan hasil worker.

## Branch dan pull request

Gunakan branch baru dari `main` atau integration base yang ditentukan:

```text
feat/<issue>-<short-name>
fix/<issue>-<short-name>
docs/<issue>-<short-name>
qa/<issue>-<short-name>
```

Jangan push langsung ke `main`. PR harus:

- memiliki scope yang sempit dan tidak mencampur provider/API/UI yang belum siap;
- menyebut issue dengan `Part of #N` selama pekerjaan belum selesai;
- memakai `Closes #N` hanya ketika seluruh acceptance criteria issue sudah lulus;
- menyertakan checks, test result, dan blocker yang masih tersisa;
- tidak memasukkan token, credential, private connector URL, atau key material.

Koordinator melakukan scope review dan sanity check. PR hanya digabung setelah
checks wajib hijau dan perubahan dapat diintegrasikan tanpa melewati policy.
Merge ke `main` tidak otomatis berarti production release.

## Checks minimum

Jalankan dari root repository:

```bash
uv sync --locked --python 3.11
uv run --locked python -m pytest
uv run --locked ruff check .
```

Jalur CI dan paket uji pemilik menggunakan `uv.lock`. Lihat [panduan paket 13 grup](docs/qa/owner-feature-pack.md) untuk setup Node 24 dan Chromium. Ekstra `.[dev]` tetap tersedia untuk konsumen pip; pemasangan kompatibilitas tersebut bukan pengujian lock atau bukti E2E wheel.

Fitur foundation juga harus memenuhi acceptance contract dan import boundary:
domain tidak boleh mengimpor adapter provider. Test core tidak boleh memerlukan
network, credential, atau provider account.

## Bahasa

- README, docs, ADR, issue, PR, dan commit message boleh dan secara default
  menggunakan Bahasa Indonesia.
- Source code, identifiers, module names, tests, dan code-level technical text
  harus menggunakan English.
- Technical terms dan API names tetap English saat diperlukan untuk ketepatan.

## Review dan milestone

QA melakukan end-to-end, regression, security, dan failure testing ketika satu
fitur atau milestone selesai. Provider nyata, public publish, autonomous merge,
dan deployment production memerlukan gate dan keputusan terpisah.
