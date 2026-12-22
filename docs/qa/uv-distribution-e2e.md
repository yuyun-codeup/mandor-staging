# Uji instalasi pemilik: `uv run` dan `uvx`

Gunakan uji ini untuk menjawab dua pertanyaan: apakah Mandor bisa dijalankan dari checkout
dengan lockfile yang ada, dan apakah wheel yang dibangun dari commit yang sama bisa dijalankan
tanpa checkout? Jalankan dari clone Git di Linux atau macOS, dengan Python 3.11+ dan versi
`uv`/`uvx` yang persis sama dengan `[tool.uv].required-version` di `pyproject.toml`.

```sh
python3 tools/check_uv_distribution.py > ../mandor-uv-e2e.json
```

Exit 0 berarti kedua jalur benar-benar dijalankan. Laporan JSON hanya ditulis setelah semua
pemeriksaan lulus. Harness membuat checkout sementara dari **HEAD yang sudah di-commit**;
perubahan lokal dan `.venv` lama tidak ikut diuji. Download Python dinonaktifkan. Persiapan
dependensi/build mungkin mengakses indeks paket; hanya fase ini menerima `HTTPS_PROXY` tanpa autentikasi
dan CA `SSL_CERT_FILE` bila diperlukan. Sesudah itu perintah aplikasi dijalankan dengan
resolver offline, tanpa variabel kredensial pemanggil, dan hanya menggunakan SQLite sementara.
Konfigurasi Git pengguna/sistem diabaikan. Untuk `uv run`, konfigurasi uv sistem digantikan
oleh [konfigurasi XDG kosong](https://docs.astral.sh/uv/concepts/configuration-files/) supaya
pengaturan proyek tetap berlaku. `uvx` tidak membaca konfigurasi host sama sekali.

| Jalur | Yang harus terjadi |
| --- | --- |
| Checkout: `uv run --locked mandor …` | Jalankan tanpa argumen atau dengan `--help` untuk melihat `smoke`; `--version` cocok dengan metadata; `smoke` memverifikasi rollback SQLite; subcommand tidak dikenal menghasilkan exit 2 tanpa traceback. |
| Wheel: `uvx --offline --from /path/absolut/mandor_lab-…whl mandor …` | Lima kasus yang sama dijalankan di direktori kosong dengan cache, HOME dan lingkungan tool baru. Checkout sementara dan venv pengembang telah dihapus. Asal modul serta entry point terpasang diverifikasi. |

Untuk mencoba dua perintah utamanya sendiri, dari checkout bersih:

```sh
uv run --locked mandor smoke
work=$(mktemp -d)
uv build --wheel --out-dir "$work/dist"
(
  cd "$work"
  unset PYTHONPATH VIRTUAL_ENV
  wheel=$(printf '%s\n' "$work"/dist/*.whl)
  UV_NO_CONFIG=1 UV_CACHE_DIR="$work/cache" UV_TOOL_DIR="$work/tools" \
    uvx --offline --from "$wheel" mandor smoke
)
```

Perintah manual di atas meninggalkan wheel di direktori sementara untuk diperiksa.
Jangan gunakan `uvx mandor` sebagai pengganti: tanpa `--from`, nama bisa dicari di indeks,
bukan diuji dari wheel milik commit ini. Lihat [alat terisolasi uv](https://docs.astral.sh/uv/guides/tools/)
dan [perilaku lockfile](https://docs.astral.sh/uv/concepts/projects/sync/).

**Bukti.** Buka **Actions → uv distribution E2E** pada PR/main atau tekan **Run workflow**.
Cocokkan `source_sha`, `github_run_id`/`github_run_attempt`, versi Python/uv/paket, nama wheel, dan `wheel_sha256` pada artefak
`uv-distribution-e2e-<run>-<attempt>` dengan kandidat yang ditinjau. `locked_checkout` dan `isolated_wheel` menyimpan exit code aktual
serta ringkasan enam field smoke yang diverifikasi, bukan stdout aplikasi mentah. Job menguji Python 3.11.
Artefak hanya diunggah saat pemeriksaan berhasil; kesalahan ada di log job. Ini smoke distribusi
berbasis fixture (`HOLD`, `publish_authorized=false`), bukan pengganti
[paket uji 13 grup](owner-feature-pack.md), uji provider nyata, sign-off staging atau izin rilis.
