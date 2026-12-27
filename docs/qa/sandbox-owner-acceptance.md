# QA operator sandbox: batas bukti

Workflow **Sandbox owner acceptance (controlled transport)** menguji entry point terpasang dari checkout dan dari wheel yang sama dengan kandidat kode. Tidak memakai akun pengguna: satu fixture HTTP disisipkan hanya di driver tes, di bawah parser/validator produksi, sementara DNS dan koneksi socket ditolak. Tidak ada alamat endpoint atau mode fixture yang dapat dipilih pengguna untuk menyamarkan akses live.

| Apa yang diuji | Bukti | Batas |
| --- | --- | --- |
| Distribusi | `uv run --locked`, build wheel, `uvx --offline --from <wheel> mandor sandbox init`, lalu driver pada instalasi wheel di luar checkout | Tidak mempublikasikan wheel ke registry |
| Input pemilik | `init`, `doctor`, dan penolakan observasi tanpa opt-in; berkas config dan bukti dibuat terpisah | Validasi offline bukan uji izin token |
| Observasi satu run Actions | Pemanggilan CLI melewati adapter produksi, GET repo dan commit, run, jobs lalu konfirmasi run; data terikat tepat pada ID repo, workflow, SHA, run dan attempt | Mandor **mengamati** hasil run yang operator mulai sendiri; bukan menjalankan agen coding secara otomatis |
| Bukti negatif | Respons repo asing atau attempt berubah ditolak tanpa membuat berkas sukses | Tidak melewati batas target walau ada token untuk repo lain |
| Desk | Berkas hasilnya dibuka melalui batas ReUI yang sama untuk auditor; project, run atau peran salah ditolak | Uji Chromium dan tampilan berada di alur visual desk tersendiri; buka bundle yang sesuai SHA |
| Bukti manusia | [Gate QA staging](https://github.com/yuyun-codeup/mandor-staging/issues/53) dan [pilot sandbox terbatas](https://github.com/yuyun-codeup/mandor-staging/issues/13) | Menunggu target dan operator yang diberi izin; tidak pernah terisi otomatis dari CI |

**Cara membaca hasil:** cari workflow pada SHA penuh yang sedang diperiksa. Status hijau adalah hasil QA offline pada implementasi, bukan observasi GitHub dengan token nyata. Untuk pilot sebenarnya, tentukan scope, review SHA/workflow dan jalankan workflow di sandbox sendiri. Simpan bukti dengan akses terbatas. Jangan menempelkan token, konfigurasi privat, log mentah atau data pelanggan ke issue publik. Keputusan rilis tetap terpisah dari hasil observasi.
