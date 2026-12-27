# Terima satu webhook GitHub sandbox

Tujuan: menerima satu notifikasi untuk run yang Anda pin, bukan memicu pekerjaan atau mempercayai status di callback. Tidak ada server publik, tunnel, pembuatan webhook, dispatch workflow, merge, atau publish otomatis. Siapkan dulu [sandbox GitHub Actions](../../README.md), `config.json` yang sudah lolos `sandbox doctor`, dan catat run ID serta attempt yang benar. Gunakan hanya repo sandbox milik Anda.

**Apa yang bisa diverifikasi?** Mandor memeriksa HMAC-SHA256 pada **byte mentah** sesuai [GitHub](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries), lalu mencocokkan payload `workflow_run:completed` dengan repo ID/nama, head repo, SHA, branch, workflow ID/path, run ID, attempt dan event `workflow_dispatch`. Waktu `workflow_run.updated_at` yang ikut ditandatangani tidak boleh lebih lama dari 10 menit atau di depan lebih dari 30 detik. Ini usia perubahan run, bukan stempel waktu delivery. Header event dan delivery ID tidak ditandatangani; ID **dan** digest payload dipagari di SQLite lintas restart. Jangan bagikan store antar lingkungan atau hapus store untuk memaksa penerimaan ulang.

1. Siapkan direktori kerja privat (`umask 077`); file bukti harus baru dan di **luar** direktori journal. Buat secret sekali pakai acak 32–256 byte di pengelola secret lokal, masukkan nilai yang sama ke konfigurasi webhook GitHub sandbox dan environment `MANDOR_GITHUB_WEBHOOK_SECRET` proses lokal, bukan ke file repo, argumen CLI, log, atau issue. Terima hanya [Workflow runs](https://docs.github.com/en/webhooks/webhook-events-and-payloads#workflow_run), content type `application/json`, HTTPS dengan verifikasi sertifikat. Jangan gunakan token GitHub sebagai secret webhook.
2. Jalankan **salah satu** mode dalam window singkat. Scope contoh di bawah memakai Bash; ganti `123` dengan run ID operator:

   ```bash
   umask 077
   BIND=(--config ./config.json --run-id 123 --attempt 1 --store-dir ./hook-journal)
   uv run --locked mandor sandbox webhook-listen "${BIND[@]}" \
     --allow-loopback --port 8765 --timeout 90 --evidence ./hook-first.json
   ```

   Listener hanya pada `127.0.0.1`, menutup setelah **satu request** (termasuk yang ditolak) atau timeout. Output pertama menampilkan port. Operator mengatur sendiri proxy HTTPS yang sudah diotorisasi, meneruskan hanya POST `/mandor/github/webhook` dan menulis header Host upstream `127.0.0.1:8765`, length pasti, body JSON byte-for-byte; tanpa kompresi/chunked. Selebihnya tolak. Jangan arahkan repo publik atau produksi ke listener ini. Ping awal/aksi lain akan menghentikan percobaan; filter di proxy atau gunakan redelivery terkontrol saat listener siap. Agar run ID sudah diketahui, jalankan sandbox workflow secara manual dulu, lalu pilih delivery **completed** untuk run tersebut. Gunakan redelivery dalam jendela kesegaran, bukan menjalankan workflow lagi. Port tidak perlu dipublikasikan oleh Mandor. Tanpa proxy yang Anda kuasai, gunakan capture:

   ```bash
   uv run --locked mandor sandbox webhook-capture "${BIND[@]}" \
     --body ./body.bin --headers ./headers.json --evidence ./hook-capture.json
   ```

   Kedua file lokal milik operator, mode `0600`; body adalah tepat byte yang diterima oleh receiver sendiri, **bukan JSON yang diparse atau diformat ulang**. `headers.json` hanya berisi tiga pasangan string, dengan kunci huruf kecil: `x-github-event`, `x-github-delivery`, `x-hub-signature-256`. Jangan mengarang signature atau memasukkan data mentah ke GitHub Actions. Capture adalah replay, bukan bukti delivery live. Batas body 256 KiB, header HTTP 8 KiB; secret/payload mentah tidak masuk journal atau file bukti.

3. Bukti mencatat `mode` pertama (`loopback_received` atau `operator_capture`), `input_mode` kali ini, digest, scope, ID dan apakah duplikat. Duplikat persis tidak membuat pekerjaan baru; penggantian ID/payload atau scope konflik ditolak. `loopback_received` berarti masuk melalui socket lokal; Mandor tidak dapat membedakan redelivery/proxy/siapa pun yang menguasai secret sebagai sumber internet. Tanpa bukti jangan tandai `received`. Status/hasil job di payload **bukan** konfirmasi.
4. Rekonsiliasi terpisah dengan token instalasi read-only GitHub (`MANDOR_GITHUB_TOKEN`) berizin repo, Contents/Actions baca, menggunakan pemeriksaan run/job/step yang sama seperti `sandbox observe`:

   ```bash
   unset MANDOR_GITHUB_WEBHOOK_SECRET
   uv run --locked mandor sandbox webhook-reconcile "${BIND[@]}" \
     --allow-network --evidence ./hook-reconciled.json
   ```

   Hasil GET terpisah boleh gagal atau unknown sekalipun callback menyebut sukses. Tidak ada redispatch atau otorisasi rilis. Apabila proses berhenti setelah commit sebelum file bukti tercipta, gunakan scope/journal yang sama untuk reconcile; jangan buang journal atau mengulang side effect. Gagal mengambil data berarti tidak ada bukti sukses.
5. Hentikan listener dengan Ctrl-C atau timeout, nonaktifkan webhook dan ingress sementara, lalu lepaskan secret dan token dari environment. Simpan receipt/audit sanitasi sesuai kebijakan retensi; hapus berkas raw sementara sesuai prosedur operator setelah validasi. Jangan mengirim payload, signature, kredensial atau log mentah sebagai lampiran publik.

CI hanya membuktikan CLI, socket loopback, vektor signature resmi, binding, reduplikasi dan rekonsiliasi terkontrol. CI bukan bukti webhook/GET/GO dari lingkungan pemilik.
