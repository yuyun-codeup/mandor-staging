# Dashboard ReUI local/fake

Sub-slice ini menyediakan preview dashboard operator yang read-only dengan fixture
local/fake. Ini bukan dashboard production dan tidak melakukan network, provider,
credential, publish, deployment, atau mutation.

## Menjalankan preview

Dari root repository, jalankan server lokal sederhana:

```bash
python -m http.server 8000 --directory ui/dashboard
```

Buka `http://127.0.0.1:8000` pada browser lokal. Server tersebut hanya untuk
preview operator; tidak ada provider atau credential yang digunakan.

## Cakupan

- overview project, queue/run summary, dan detail task/run;
- state success, running, UNKNOWN, loading, empty, error, permission, dan degraded;
- fixture read model provider-neutral;
- ReUI tokens dan komponen responsif/accessibility dasar.

## Bukti

Screenshot/visual review harus dicatat pada PR saat reviewer menjalankan preview.
Sub-slice ini tidak mengklaim bukti staging atau production.
