# Pembaca GitHub sandbox

Adapter ini menghubungi `https://api.github.com` lewat HTTPS hanya ketika **operator**
memanggil pembaca tersebut. Ia tidak membuat installation token, menjalankan workflow,
menulis issue, men-deploy, atau mengizinkan publish. Mandor menolak repo/commit yang
berbeda dari target yang dipilih. Tidak ada fallback ke data contoh.

## Prasyarat operator

1. Siapkan repo sandbox terpisah, ID numeriknya, dan SHA commit Git lengkap
   (40 karakter hex kecil). Target ini harus cocok dengan persetujuan rehearsal.
2. Di **mesin operator**, siapkan GitHub App installation access token berumur pendek
   untuk **hanya repo sandbox**; izin minimum: Metadata dan Contents **read**,
   serta Actions **read** untuk mengamati run. Gunakan secret manager lokal untuk
   mengisi environment **MANDOR_GITHUB_TOKEN** pada proses ini. Jangan tempel token
   ke CLI, chat, file tracked, issue, artefak CI atau laporan.
   [Dokumentasi GitHub: installation access tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app).
   Pembaca tidak menginspeksi izin efektif token: pembatasan instalasi/izin tetap
   merupakan tanggung jawab operator. PAT, OAuth user token, `GH_TOKEN`, dan
   kredensial git lokal tidak digunakan.
3. Setelah verifikasi staging dan otorisasi sandbox, isi variabel **non-secret**
   berikut, mengganti placeholder dengan target Anda. Jalankan dari checkout yang
   sama dengan artefak yang ditinjau:

```sh
export MANDOR_OWNER='your-owner' MANDOR_REPO='your-sandbox'
export MANDOR_REPO_ID='123456' MANDOR_REVIEWED_SHA='<40-lowercase-hex>'
uv run --locked python -c 'import os; from mandor.sandbox_github import SandboxGitHub; c = SandboxGitHub(os.environ["MANDOR_OWNER"], os.environ["MANDOR_REPO"], int(os.environ["MANDOR_REPO_ID"]), os.environ["MANDOR_REVIEWED_SHA"]); c.verify_target(); print("repository_and_commit_verified")'
```

Pemeriksaan ini membaca metadata repo dan objek Git commit; keberhasilan
**bukan** bukti eksekusi workflow, status kesiapan staging, atau persetujuan rilis.
Untuk run tertentu, pemanggil terintegrasi harus memverifikasi ID run, attempt,
workflow, repo, dan SHA sebelum merangkum status. Jangan mencetak JSON mentah.

## Batas

Tidak mendukung GitHub Enterprise Server, origin khusus, proxy lingkungan, pengalihan
HTTP, mutasi atau download log/artefak. Tidak retry otomatis. Maksimum 32 permintaan
per sesi, 1 MiB per respons dan 100 pekerjaan per attempt. Metadata yang lebih besar
dari batas ditolak, bukan dinyatakan lengkap. Timeout socket 8 detik dan pemeriksaan
deadline saat membaca body membatasi I/O; resolusi DNS mengikuti sistem operasi.

`access_denied`: periksa scope/masa berlaku di mesin Anda. `repository_mismatch`
atau `commit_mismatch`: hentikan uji dan periksa ulang target; jangan berpindah ke
repo lain secara otomatis. `rate_limited` atau `request_limit`: hentikan pengambilan
metadata, jangan membuat loop retry. `not_found` dapat berarti repo tidak terlihat
oleh instalasi; jangan meningkatkan izin global hanya untuk mengatasi 404.

Untuk mengimpor issue dan keputusan review PR ke store lokal privat, lihat
[panduan review sandbox](github-sandbox-review.md).
