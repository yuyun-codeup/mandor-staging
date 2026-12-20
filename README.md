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

Command test dan lint akan ditambahkan bersama package skeleton pada branch
implementasi pertama. Domain tidak boleh mengimpor adapter provider.
