# Artefak uji pemilik: satu objek di AWS S3

Mode ini untuk **AWS S3 general purpose** di region komersial. Bukan MinIO, GCS, S3 Express, endpoint kustom atau migrasi store utama. [LocalObjectStorage](object-storage.md) tetap tersedia tanpa jaringan. Secara default CLI mencoba satu payload publik tetap. Untuk **artefak asli pilihan Anda**, tersedia jalur berbeda yang butuh digest dan izin berbagi eksplisit. Retensi/WORM, cleanup dan IAM bucket tetap tanggung jawab pemilik; Mandor tidak mengubah kebijakan, membuat bucket, list atau delete. Percobaan nyata dapat menimbulkan biaya permintaan dan storage.

**Persiapan oleh operator** setelah scope sandbox disetujui: gunakan bucket sendiri di region yang benar, dengan awalan `mandor-sandbox-`, pastikan akun owner 12 digit dan project cocok. Batasi session role sementara ke `s3:GetObject` dan, untuk create saja, `s3:PutObject` untuk ARN objek persis `arn:aws:s3:::<bucket>/mandor-sandbox/<project>/sha256/<digest>`. Jangan beri ListBucket, DeleteObject, PutBucketPolicy, overwrite tanpa precondition atau akses lintas proyek. Jika memakai SSE-KMS atau Object Lock khusus, cek kebutuhan provider sendiri; Mandor tidak menambah grant atau melakukan bypass. Jangan taruh credentials/log di issue atau chat.

Dari checkout tepercaya yang sama, pasang extra terpin. Modul inti dan `plan` tidak menggunakan SDK, request jaringan atau secret saat dijalankan.

~~~sh
uv sync --locked --extra s3
uv run --locked --extra s3 mandor storage-sandbox plan \
  --region ap-southeast-3 --bucket "$SANDBOX_BUCKET" \
  --expected-owner "$ACCOUNT_ID" --project "$PROJECT"
~~~

`plan` menunjukkan digest dan ukuran payload, **bukan** memverifikasi IAM atau koneksi. Gunakan pengelola secret lokal untuk mengekspor **session credentials sementara** ke `MANDOR_S3_ACCESS_KEY_ID`, `MANDOR_S3_SECRET_ACCESS_KEY`, dan `MANDOR_S3_SESSION_TOKEN` pada proses operator. Mandor tidak memakai `AWS_PROFILE`, metadata service, AWS credential discovery, proxy/endpoint dari environment, atau redirect.

~~~sh
uv run --locked --extra s3 mandor storage-sandbox put \
  --region ap-southeast-3 --bucket "$SANDBOX_BUCKET" --expected-owner "$ACCOUNT_ID" \
  --project "$PROJECT" --confirm-bucket "$SANDBOX_BUCKET" --allow-create

uv run --locked --extra s3 mandor storage-sandbox read \
  --region ap-southeast-3 --bucket "$SANDBOX_BUCKET" --expected-owner "$ACCOUNT_ID" \
  --project "$PROJECT" --confirm-bucket "$SANDBOX_BUCKET"
~~~

Setiap request memakai HTTPS ke host regional tetap, signer SigV4 SDK botocore, dan `x-amz-expected-bucket-owner`. `put` mengirim [PutObject bersyarat](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html) dengan `If-None-Match: *` dan checksum, lalu melakukan HEAD + GET untuk memeriksa ukuran/digest byte. Respons 412 hanya dianggap replay jika data yang sudah ada **identik**; 409, redirect atau PUT ambigu bukan sukses dan tidak diulang otomatis. Bila koneksi putus, gunakan **read**, bukan put membabi buta. Hasil `immutable_probe_verified` atau `existing_probe_verified` hanya untuk objek itu; tidak membuktikan fitur lain/staging/rilis. Simpan bukti privat dan hapus kredensial dari sesi setelah selesai.

Dari wheel lokal Mandor, gunakan environment uv privat baru: `uv venv <venv>`, `uv pip install --python <venv>/bin/python 'mandor[s3] @ file:///absolute/path/mandor-0.1.0-py3-none-any.whl'`; untuk lingkungan offline siapkan wheelhouse SDK dan dependensinya lebih dulu. Tidak ada publikasi registry.

**Uji otomatis:** `uv run --locked --extra s3 pytest tests/test_sandbox_s3.py` mengirim request yang ditandatangani lewat server HTTP disposable di loopback, memeriksa replay 412, integritas data, isolasi key, 409, redirect, artefak korup, metadata terlalu besar, urutan HEAD/GET, dan membandingkan dengan store lokal. Semua credential dalam tes buatan. Tidak ada hasil AWS nyata dari CI.

### Artefak asli dari review coding-agent

Setelah Anda membaca hasil review/proposal privat dan menyetujui **byte persis** yang boleh dikirim ke bucket, gunakan nilai `artifact_sha256` dari receipt yang telah Anda verifikasi. Jangan pilih receipt berisi metadata sensitif, token, transkrip, atau source code yang tidak diotorisasi. Pilih **satu** artefak regular 1–65536 byte milik Anda, mode 0600 (atau 0400), tanpa symlink di seluruh path atau hardlink; gunakan direktori privat. `--sha256` tidak boleh dihitung ulang untuk mengabaikan digest yang tidak cocok.

~~~sh
# Variabel ini berisi path privat lokal, bukan isi artefak atau credential.
TARGET=(--region "$REGION" --bucket "$SANDBOX_BUCKET" --expected-owner "$ACCOUNT_ID" --project "$PROJECT")
uv run --locked --extra s3 mandor storage-sandbox plan "${TARGET[@]}" --input "$FILE" --sha256 "$APPROVED_DIGEST"
uv run --locked --extra s3 mandor storage-sandbox put "${TARGET[@]}" --confirm-bucket "$SANDBOX_BUCKET" \
  --allow-create --allow-artifact-upload --input "$FILE" --sha256 "$APPROVED_DIGEST"
uv run --locked --extra s3 mandor storage-sandbox read "${TARGET[@]}" --confirm-bucket "$SANDBOX_BUCKET" \
  --sha256 "$APPROVED_DIGEST"
~~~

Contoh shell tersebut memakai Bash. CLI tidak menampilkan konten. Bila status `unknown`, `created_unverified`, atau `existing_unverified`, objek **mungkin telah dibuat atau sudah ada**: jalankan `read` dengan digest yang sama, jangan mengulang PUT secara otomatis. Verifikasi selesai hanya setelah metadata dan byte objek cocok; ini bukan GO untuk publikasi atau rilis. Kegagalan read tidak membuktikan objek tidak pernah ditulis.
