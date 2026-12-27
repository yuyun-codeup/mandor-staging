# Orca: observasi workspace tanpa menjalankan agen

`orca` adalah plugin bawaan Mandor berjenis `observer`, dengan satu kapabilitas,
`observe`. Ia tidak memulai aplikasi, membuka terminal, membuat worktree,
menjalankan perintah pengguna, menghubungi provider remote, atau mengizinkan
publish. README ini membedakan tiga hal:

| Perintah Mandor | Sumber | Menghubungi desktop? |
| --- | --- | --- |
| `orca demo` | Fixture buatan; registry SQLite sementara dihapus setelah selesai | Tidak |
| `orca doctor` | Konfigurasi lokal, state registry, pemeriksaan launcher jika dipasang | Tidak |
| `orca snapshot FILE` | Rekaman operator; head, scope, dan usia diperiksa | Tidak |
| `orca status --allow-local-read` | Status desktop dan registrasi satu repo pada profil terisolasi | Ya, **hanya** atas izin operator |

## Coba sekarang, tanpa Orca

```sh
uv run --locked mandor plugins describe orca
uv run --locked mandor orca demo
# Dari luar checkout dengan wheel Mandor yang sudah dibangun:
uvx --offline --no-index --from /absolute/path/mandor-0.1.0-py3-none-any.whl mandor orca demo
```

Hasil demo memuat `source=synthetic_fixture`, satu worktree `in-review`,
`desktop_contacted=false`, dan `publish_authorized=false`. Itu sekaligus
menguji jalur install → enable → pembacaan melalui plugin pada registry
disposable. Tidak ada upload ke PyPI, instalasi Orca, provider, atau bukti staging.

## Mengikat plugin ke satu proyek

Gunakan akun OS operator lokal. Buat direktori privat milik sendiri
`~/.config/mandor` (mode 0700); jangan simpan pengaturan atau rekaman asli
di checkout publik. Daftarkan plugin ke file *registry plugin*, bukan
database aplikasi. Contoh untuk proyek `demo`:

```sh
uv run --locked mandor plugins --db "$HOME/.config/mandor/plugins.sqlite3" --project demo install orca
uv run --locked mandor plugins --db "$HOME/.config/mandor/plugins.sqlite3" --project demo enable orca --expected 1
```

Buat `~/.config/mandor/orca.json`, mode **0600**. Berikut *contoh*, bukan
konfigurasi siap untuk desktop sungguhan. Gunakan path absolut kanonik tanpa
symlink. Program menggunakan home milik UID OS, bukan `HOME` atau settings
dari repository.

```json
{
  "schema": 1,
  "scope": {
    "project": "demo",
    "repo_id": "sample-repo",
    "repo_root": "/srv/demo/checkout",
    "worktree_root": "/srv/demo/worktrees",
    "runtime_id": "sample-runtime",
    "primary_head": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  },
  "registry": "/home/operator/.config/mandor/plugins.sqlite3"
}
```

`doctor` kini dapat melaporkan plugin aktif dan `runtime=not_probed`.
`launcher=not_configured` normal untuk impor snapshot saja. Menonaktifkan
plugin langsung menghentikan akses. Authorisasi proyek dilakukan sebelum
membaca rekaman atau menjalankan proses. Belum ada API jaringan untuk plugin ini.
Backend dapat menginjeksikan `OrcaObserver(registry, principal, scope)` dengan
ACL aplikasi; principal **tidak** boleh berasal dari payload eksternal.

## Mengimpor snapshot worktree

Format bundel Mandor v1 terdiri dari `schema: 1`, `project_id`,
`captured_at` (detik Unix UTC), dan objek `status`, `repo`, serta
`listing`. Ketiganya adalah **envelope JSON Orca utuh**
(`id`, `ok`, `result`, `_meta.runtimeId`), bukan salinan teks tabel.
Bentuk `status` dan `repo` berasal dari status lokal dan `repo show`.
`listing` memakai kontrak `worktree list --repo id:REPO --limit 64 --json`.
Mandor **tidak pernah mengeksekusi** perintah list itu pada desktop nyata.
Ambil rekaman hanya dengan prosedur operator terpisah pada profil uji
terisolasi yang memang berizin. Jangan menaruh JSON mentah di log/tiket.

```sh
uv run --locked mandor orca snapshot /absolute/path/approved-snapshot.json
```

Batas: 256 KiB, maksimal 64 worktree, usia maksimal 15 menit, bukan dari masa
depan; timestamp disertakan operator, **bukan** tanda tangan atau bukti
independen. `_meta.runtimeId` harus sesuai di semua envelope. Cakupan hasil
wajib lengkap dan lokal, tepat satu working tree utama pada path dan SHA yang
dipin. Setiap baris wajib matching repo, host dan path di root yang disetujui.
Duplikat, host tidak dikenal, data tersembunyi/arsip, hasil terpotong atau
head utama yang sudah berubah menggagalkan **seluruh** pembacaan. Status
Orca kustom dipetakan ke `unknown`; nama, branch, komentar, path dan ID
worktree mentah tidak diekspor. ID checkout yang memiliki identitas instance lokal
terverifikasi tetap sama setelah folder berganti nama; ID tipe lokasi tidak
diklaim stabil setelah rename. Worktree yang sedang dihapus atau prunable ditolak. SHA yang lolos adalah observasi, bukan izin
merge/publish. Hasil berlabel `recorded`, bukan observasi live.

## Pemeriksaan desktop opsional

Dukungan kontrak dibatasi ke [Orca v1.4.318](https://github.com/stablyai/orca/releases/tag/v1.4.318).
Linux memakai **orca-ide**, bukan screen reader GNOME `orca`. macOS memakai
launcher di bundle Orca, bukan binary Electron langsung. Windows `.cmd`,
AppImage mount sementara, launcher custom, dan versi yang belum divalidasi
ditolak. Gunakan instalasi sistem yang telah diverifikasi operator; hash launcher
saja tidak mengautentikasi seluruh isi aplikasi.

Pada konfigurasi di atas, tambahan `desktop` memiliki tepat dua field:
`executable` (launcher resmi) dan `profile`
(`~/.config/mandor/orca-profiles/<project>` **dalam bentuk absolut**,
milik operator, mode 0700). Lokasi launcher yang diterima: macOS
`/Applications/Orca.app/Contents/Resources/bin/orca`; Linux
`resources/bin/orca-ide` di bawah `/opt/Orca`, `/opt/orca-ide`,
`/usr/lib/orca-ide`, atau `/usr/lib/orca`. Direktori/binary yang
dapat ditulis pihak lain, symlink, atau launcher yang berbeda dari upstream
ditolak. Jangan memakai profil desktop sehari-hari. Pastikan profil uji satu
repo tersebut sudah dipersiapkan secara terpisah, tidak memakai host remote
dan tidak punya kredensial produksi.

Setelah mendapat izin untuk repo dan profil itu **dan aplikasinya sudah hidup**,
operator dapat memakai `uv run --locked mandor orca status --allow-local-read`.
Mandor menggunakan empat panggilan tetap: versi launcher, status dengan
`--environment local --json`, `repo show` dengan selector ID eksplisit
pada environment lokal yang sama, lalu status lagi untuk mendeteksi runtime
yang berganti. JSON exit 0 saja tidak cukup: aplikasi, graph, runtime/scope,
kapabilitas `runtime-source-fence.v1` dan versi juga diperiksa. Status ini
memverifikasi registrasi repo, **tidak** membaca HEAD live atau memberikan
bukti freshness untuk snapshot. Deadline total lima detik; stdout dibatasi,
stderr tidak diteruskan; tidak ada shell, stdin, context terminal, token,
pemilihan host dari env, atau fallback otomatis. Orca sendiri menggunakan
bootstrap IPC lokal miliknya; Mandor tidak membaca atau menyimpan token itu.

Alasan list bukan live: [implementasi upstream worktree](https://github.com/stablyai/orca/blob/a00f02cf34e7c0a87f1383e17332879d9230829b/src/main/runtime/workspaces/catalog/runtime-managed-worktree-queries.ts)
mengumpulkan katalog sebelum memfilter repo; [repo.list](https://github.com/stablyai/orca/blob/a00f02cf34e7c0a87f1383e17332879d9230829b/src/main/runtime/rpc/methods/projects/repo.ts)
juga bisa memperkaya data remote identity. Hasil tersaring bukan bukti bahwa
runtime hanya memeriksa repo itu. Mandor tidak memakai `repo list`,
`worktree ps`, atau `worktree list` untuk probe live.
Referensi: [manual CLI resmi](https://orca.dev/docs/cli/reference),
[status lokal](https://github.com/stablyai/orca/blob/a00f02cf34e7c0a87f1383e17332879d9230829b/src/cli/runtime/status/status.ts),
[lookup repo](https://github.com/stablyai/orca/blob/a00f02cf34e7c0a87f1383e17332879d9230829b/src/main/runtime/repositories/runtime-repository-settings-controller.ts),
[schema worktree](https://github.com/stablyai/orca/blob/a00f02cf34e7c0a87f1383e17332879d9230829b/src/shared/worktree/catalog/runtime-worktree-contracts.ts).

**Batas bukti:** rangkaian pengujian memakai executable fixture dan envelope
sintetis, bukan rekaman sesi desktop langsung. Kompatibilitas binary/desktop
sesungguhnya masih menunggu smoke test operator pada OS dan versi yang dipin.
Tidak ada izin produksi atau bukti provider asli dari tes ini.


## Hubungkan hasil satu agen ke desktop Orca

`agent-handoff` tidak menyalakan agen atau terminal dari Orca. Pilih profil
desktop **lokal terisolasi** di atas dan buka repo yang sama secara manual.
Jika perlu terminal, pilih sendiri satu terminal di profil tersebut. Mandor
tidak membaca terminal, riwayat sesi, prompt, atau daftar host. Commit yang
disetujui di `scope.primary_head` wajib sama dengan hasil `git rev-parse HEAD`
repo terdaftar (klon mandiri). File yang diperiksa adalah blob Git di commit itu,
bukan isi working tree yang belum di-commit.

1. Jalankan **satu** tugas coding agent dengan izin dan batas biaya terpisah.
   `mandor codex`, `mandor claude` dan `mandor grok-review` menghasilkan
   receipt serta teks hasil lokal. Jangan jalankan tugas berbayar kedua hanya
   untuk membuat handoff. Jangan eksekusi teks/proposal.
2. Untuk Codex gunakan `mandor codex receipt --state-dir "$STATE" --project "$PROJECT" --run-key "$KEY" --output "$PRIVATE/review.txt"`
   dengan stdout disimpan ke `"$PRIVATE/receipt.json"`. Buat `$PRIVATE` baru
   dengan mode 0700 dan `umask 077` dahulu. Untuk Claude gunakan
   `receipt.json` dan `proposal.txt` di direktori run; untuk Grok gunakan
   `receipt.json` dan `review.txt`. Selalu gunakan file data native yang lengkap,
   bukan log terminal atau screenshot. Keduanya harus file privat, di luar
   clone/worktree, tidak berupa link dan hanya dapat ditulis pemilik.
3. Pada host POSIX dengan desktop sudah hidup, jalankan dengan path absolut:

```sh
uv run --locked mandor orca agent-handoff --allow-local-read \
  --provider codex --run-key "$KEY" --file "$FILE" --source-sha256 "$SOURCE_SHA256" \
  --receipt "$PRIVATE/receipt.json" --artifact "$PRIVATE/review.txt"
```

Tiga sumber dipisahkan: Orca memberikan status desktop/registrasi repo;
Git lokal memberikan commit + digest file; operator memasok receipt dan teks
hasil yang cocok dengan project, run, provider, input, serta digest hasil.
Owner dapat membuat file lokal sendiri: ini **bukan** bukti independen bahwa
provider dipanggil, model tertentu menghasilkan teks, atau sesi Orca
menjalankannya. Handoff tidak membaca credential, membuka terminal, memanggil
provider, menulis file, mengirim hasil review, menerapkan patch, atau memberi
izin rilis. Untuk membuktikan panggilan nyata, operator/reviewer menyimpan
bukti provider terpisah saat pilot. Ganti profil/HEAD, hasil hilang/rusak,
receipt belum sukses, issuer berbeda, atau plugin dinonaktifkan: perbaiki
binding atau ambil kembali hasil tugas yang sama; **jangan** ulangi panggilan
berbayar secara otomatis.
