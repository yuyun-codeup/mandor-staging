# Satu jalur uji pemilik: dari satu berkas ke draft dan review sandbox

**Hasil yang diuji:** Anda memilih satu provider coding dan satu file pada revisi sumber. Mandor merekam review/proposal sebagai artefak privat. Anda memeriksa hasilnya, menyiapkan satu kandidat di repo sandbox, lalu Mandor membaca ulang byte kandidat, run GitHub Actions, identitas draft dan review pada SHA yang benar. Tidak ada merge/rilis otomatis. Status hijau CI proyek Mandor **bukan** hasil uji vendor Anda.

## Mulai sekarang: sukses pertama tanpa akun atau tagihan

Dari checkout kandidat Mandor yang memuat CLI ini:

~~~sh
uv run --locked mandor owner-test doctor
~~~

Atau, dari wheel lokal **yang sama revisinya**:

~~~sh
uvx --from /path/to/mandor-0.1.0-py3-none-any.whl mandor owner-test doctor
~~~

Cari `state: local_cli_available`, `network_used: false` dan `provider_verified: false`. Daftar komponen menunjukkan kode yang terpasang, **bukan** bukti bahwa Docker, binary vendor, key, billing, atau layanan Anda telah lulus. Untuk panggilan provider asli pertama, lanjut ke langkah 1–2. Setelah dibuat, `status` menunjukkan langkah berikutnya dan apa yang perlu Anda setujui.

## 1. Siapkan instalasi, target, dan batasnya

Dari checkout Mandor tepercaya, gunakan `uv sync --locked`, lalu jalankan `uv run --locked mandor owner-test --help`. Untuk cold wheel terverifikasi: `uvx --from /path/to/mandor-0.1.0-py3-none-any.whl mandor owner-test --help`. Ini **bukan** instruksi mengunduh paket `mandor` dari registry publik. Untuk modul S3 opsional, siapkan environment dengan `uv sync --locked --extra s3`.

Siapkan sandbox milik Anda, aplikasi GitHub dengan akses baca yang sesuai, dan workflow acceptance bernama/berisi job yang [didukung](../operations/sandbox-actions.md). Jalankan workflow itu sendiri pada revisi yang telah Anda pilih. Siapkan `source-target.json` memakai [panduan binding GitHub](../integrations/github-sandbox-read.md): project_id, owner, repo, repository_id, workflow_id, branch, dan full head_sha. Gunakan nomor **issue nyata** dan ID **run/attempt** untuk file sumber. Akun reviewer nanti harus berbeda dari penulis PR. Secret hanya ada di environment lokal proses yang memerlukannya; jangan tulis ke session, chat, log, atau GitHub.

Contoh Bash. Seluruh variabel ditentukan pemilik. `$SESSION` adalah direktori **baru**, path absolut di luar checkout, dengan parent tepercaya tanpa symlink. `$REPO` adalah clone Git normal, tidak shallow/promisor untuk objek yang dipilih. `$SHA` adalah SHA-256 byte Git yang Anda baca dan setujui, bukan checksum file working tree yang mungkin berubah.

~~~bash
M=(uv run --locked mandor owner-test)
"${M[@]}" init --session "$SESSION" --target "$SOURCE_TARGET" --checkout "$REPO" \
  --file "$FILE" --source-sha256 "$SHA" --source-run-id "$SOURCE_RUN" --source-attempt "$ATTEMPT" \
  --issue "$ISSUE" --execution-mode direct --provider codex --model "$MODEL"
"${M[@]}" status --session "$SESSION"
"${M[@]}" source-observe --session "$SESSION" --allow-github-read
~~~

`init` dan `status` tidak memanggil provider. `source-observe` memverifikasi issue terbuka asli pada repo itu dan pin ID numeriknya, lalu membaca run/attempt/SHA/job/step dari GitHub; tidak memicu run. Sebelum melanjutkan pastikan hasilnya `succeeded`. Pada `pending`, boleh mengulangi **read**, bukan dispatch. Gunakan direktori session dan state privat yang sama sepanjang pengujian. `status` mencantumkan `coding_run_key` yang terikat pada repo, input, scope, provider, model, run, dan attempt.

## 2. Pilih tepat satu jalur coding

**Jalur langsung:** aktifkan hanya satu provider pada `init`. File yang diketahui/dipin dibagi dengannya, dan akun Anda bisa dikenai biaya. Anda dapat berhenti setelah `source-observe`. Sebelum billing, CLI membaca ulang issue dan menolak identity yang berubah. Perintah berikut adalah satu keputusan data/biaya yang terpisah dari pembacaan GitHub:

~~~bash
"${M[@]}" code --session "$SESSION" --tool "$PINNED_TOOL" \
  --confirm-sha256 "$SHA" --allow-github-read --allow-provider --share-file --accept-cost
~~~

- **Codex (pilihan awal):** `--provider codex`, model GPT teks yang didukung dan archive Codex Linux yang dipin pada `--tool`. Ikuti [prasyarat Codex](../operations/codex-review.md), termasuk Docker/image lokal, arsitektur, dedicated key dan batas billing Anda. Mandor meminta review kode baca-saja, bukan patch yang diterapkan otomatis.
- **Claude Code**: `--provider claude --model haiku`; `--tool` ialah binary native versi/pin resmi [yang didukung](../integrations/claude-code.md). Hasilnya usulan kode unit test, bukan bukti test itu sudah dieksekusi. Pilih file Python.
- **Grok via xAI Responses**: `--provider grok` dan ID model teks pada akun; **hilangkan `--tool`** karena [adapter API ini](../integrations/grok-owner-review.md) tidak mengeksekusi Grok Build. Hasil review disimpan privat.

Setelah sukses, lihat `$SESSION/result.txt` dengan viewer teks tanpa eksekusi, lalu cocokkan `artifact_sha256` pada `status`. Jangan menjalankan output atau memperlakukannya sebagai perintah. Jika terminal terputus: `recover-code --session "$SESSION"` hanya membaca state privat yang sudah ada. Status ambigu/timeout berarti **jangan kirim ulang** sampai Anda menilai catatan provider/billing; jangan ganti run key untuk memaksa retry.

**Alternatif: scheduler Mandor.** Pilih `--execution-mode canonical` pada `init` sebagai pengganti `direct`; pilihan ini dipin untuk seluruh sesi. Mandor menolak perintah jalur lain di session yang sama. Eksekusi manual di luar sesi atau state baru tidak bisa ia cegah. Jangan menjalankan `code` **dan** scheduler untuk permintaan berbayar yang sama. Bila komponen canonical owner-task tersedia, pakai run key dari `status`, project, model, SHA dan digest yang sama. Jalankan lewat owner-task dengan persetujuan native yang diminta. Kemudian `owner-test import-canonical --session "$SESSION" --state-dir "$PRIVATE_TASK_STATE"` hanya membaca task/run/attempt dan byte artefak dari state itu; tidak mengirim permintaan baru. Jika modul/hasil belum tersedia, langkah gagal tertutup. Receipt CLI biasa tidak menandai scheduler pernah jalan.

## 3. Verifikasi artefak dan siapkan kandidat (manual)

~~~bash
"${M[@]}" archive --session "$SESSION" --confirm-artifact "$ARTIFACT_SHA256"
~~~

Perintah itu menyimpan dan memeriksa kembali byte melalui CAS **lokal sungguhan**. Uji bucket AWS S3 bersifat opsional dan terpisah: setelah izin bucket/data eksplisit, `s3-put --session "$SESSION" --region "$REGION" --expected-owner "$ACCOUNT_ID" --bucket "$BUCKET" --confirm-bucket "$BUCKET" --confirm-artifact "$ARTIFACT_SHA256" --allow-artifact-upload`. Untuk rekonsiliasi jalankan `s3-read` dengan pin yang sama, tanpa flag upload. Jangan ulang PUT bila respons tidak pasti. [Cakupan AWS, IAM dan biaya](../operations/sandbox-s3.md). Tanpa S3, laporan tidak mengklaim bucket telah diuji.

**SHA sumber dan SHA kandidat berbeda:** keluaran baru dari model tidak otomatis ada pada commit sumber. Bila Anda mengizinkan **byte persis** artefak terlihat oleh audiens repo sandbox, buat secara manual satu commit langsung di atas base sandbox yang dipin, hanya pada `docs/mandor-pilot.md`. Ini menerbitkan **teks evidence yang sudah Anda periksa**, bukan menerapkan usulan model ke kode produk. Jika isinya sensitif atau harus disunting, **jangan** unggah atau ganti digest mengenali file lain sebagai hasil yang sama. Pengujian boleh berhenti pada CAS privat. Tinjau audiens repo sebelum langkah ini; gunakan sandbox privat jika perlu.

Siapkan target config kedua dengan project/repo/workflow yang sama tetapi branch dan SHA kandidat baru. Jalankan acceptance workflow sendiri pada candidate head tersebut. Bekukan ID/attempt baru dan reviewer sebenarnya; belum perlu menebak nomor PR.

~~~bash
"${M[@]}" freeze --session "$SESSION" --target "$CANDIDATE_TARGET" --run-id "$CANDIDATE_RUN" \
  --attempt "$CANDIDATE_ATTEMPT" --base-branch "$BASE_BRANCH" --base-sha "$BASE_SHA" \
  --reviewer-id "$REVIEWER_ID" --confirm-artifact "$ARTIFACT_SHA256"
"${M[@]}" candidate-observe --session "$SESSION" --allow-github-read
"${M[@]}" draft-prepare --session "$SESSION" --allow-github-read --confirm-artifact "$ARTIFACT_SHA256"
~~~

`draft-prepare` mencocokkan GitHub base/head, parent commit, diff satu file regular, byte remote dan digest; bila berubah, langkah ditolak. Buka `compare_url` **sendiri** setelah meninjau target; buat draft secara manual, lalu catat nomor PR aktual. Mandor tidak membuat draft. Jangan mengeklik merge/release untuk menyelesaikan pengujian ini.

## 4. Observasi draft, lalu review independen, lalu outbox

~~~bash
"${M[@]}" draft-verify --session "$SESSION" --pr "$ACTUAL_PR" --allow-github-read
# Setelah draft terverifikasi: operator menandai Ready for review dan meminta review di GitHub.
"${M[@]}" review --session "$SESSION" --allow-github-read
# Jalankan lagi sebagai pembacaan baru seusai reviewer independen menilai SHA yang dipin.
"${M[@]}" notify --session "$SESSION" --confirm-event "$EXACT_REVIEW_EVENT_ID"
"${M[@]}" status --session "$SESSION"
~~~

Draft teramati dan review independen adalah **dua waktu berbeda**. `review` menolak PR yang masih draft; reviewer yang salah, review lama, pencabutan, atau changes requested **bukan** persetujuan. `notify` membaca event yang betul-betul tercatat, lalu menyampaikan notifikasi ke **Maildir lokal**, bukan mengirim email/webhook ke dunia luar. Laporan lokal historis bukan attestasi remote permanen, gate staging atau izin rilis. Jika keputusan berubah, baca kembali review dan akui event baru.

Untuk **ReUI**, ekstrak bundle asli yang cocok dengan build, lalu `desk --session "$SESSION" --assets "$ASSETS_ABSOLUTE"` mencetak argv launcher loopback. Jalankan argv itu secara manual; auditor hanya melihat observasi Actions untuk candidate ini. Desk tidak memalsukan lifecycle lainnya atau menyalin source/teks review ke browser. Status CLI menampilkan rantai bukti yang lebih luas.

**Fitur lain:** [matriks penerimaan](sandbox-owner-acceptance.md) membedakan Orca/Specify, registry plugin, callback, kuota/restore, managed process dan governance. Fitur yang belum disambungkan ke session atau belum diuji ditandai belum dijalankan, bukan lulus. Orca desktop memerlukan Mac/aplikasi dan izin pemilik; Specify memvalidasi workflow, bukan otomatis menjalankan setiap tool. Tidak ada rilis, deployment SaaS, atau klaim GO dari `owner-test`.


### Bukti opsional pada session yang sama

- **Specify:** gunakan registry Specify aktif dan ledger privat yang telah mencatat fase sebelumnya (lihat [workflow resmi](../specify-workflows.md)). `specify-record --session "$SESSION" --registry "$PLUGIN_DB" --ledger "$LEDGER" --workflow "$PRIVATE_WORKFLOW" --workflow-sha256 "$WORKFLOW_SHA" --phase "$PHASE" --confirm-artifact "$ARTIFACT_SHA256"` mencatat byte hasil kerja aktual yang sesuai fase; tidak menjalankan/menyetujui fase lain. Workflow privat harus file biasa milik Anda mode 0600, maksimal 32 KiB. Untuk pemeriksaan upstream official gunakan `specify validate-upstream` secara terpisah.
- **Orca:** pada komputer dengan desktop, profil terisolasi dan repo terpin, jalankan `orca-handoff --session "$SESSION" --allow-local-read`. Ini mengamati aplikasi dan mengikat receipt owner; bukan tanda bahwa Orca mengeksekusi model atau mendeteksi semua sesi.
- **Callback:** ikuti [setup webhook](../integrations/sandbox-webhook.md) untuk merekam event terbatas di store privat. `webhook-reconcile --session "$SESSION" --store-dir "$CALLBACK_STORE" --allow-github-read` memeriksa wake-up terikat candidate lalu membaca state GitHub secara independen. `operator_capture` bukan callback live; `loopback_received` bukan bukti asal internet. Tanpa receipt asli pada store, status tetap belum diuji.

- **Registry plug-in:** bila Anda memang menjalankan provider lewat registry/pin proyek, `registry --session "$SESSION" --registry "$PLUGIN_DB"` membaca admission untuk run ini. Status membedakan pencatatan admission saja dan ikatan ke scope receipt native; tidak menginstal/enable/menjalankan model lagi. Jalur langsung tidak otomatis menghasilkan admission.

Bila permintaan direct terputus setelah berkas `dispatch.json` dicadangkan, `status` mengarahkan ke `recover-code`; pengulangan perintah coding pada session yang sama tidak pernah membuat request baru. Reservasi konservatif juga dapat terjadi jika prasyarat lokal belum siap. Verifikasi kondisi lokal dan riwayat billing sebelum memilih upaya baru.

Fitur opsional yang ditandai `no_bound_evidence_in_this_session` mungkin pernah Anda uji secara terpisah; Mandor tidak menganggap bukti itu sudah cocok dengan session ini. Untuk grafik canonical aktual (bukan tampilan Actions), gunakan snapshot privat dari `owner-task seal-desk` bila komponen tersebut terpasang, lalu launcher ReUI untuk database tertutup, project dan peran yang benar. Ini bukan bukti seluruh fitur atau GO.
