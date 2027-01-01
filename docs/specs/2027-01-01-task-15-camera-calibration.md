# Task 15 — Kalibrasi dan validasi kamera

Tanggal: 2027-01-01  
Commit kode kalibrasi: `981fbbf` (`fix(auto): calibrate light and noise limits`)

## Ringkasan

Task 15 mengkalibrasi indeks cahaya Auto dari rekaman webcam nyata, menguji perpindahan profil, lalu mengukur FPS dan CPU pada laptop target. Implementasi akhir membedakan dua lane: kondisi redup dan menengah memakai `hd15`; kondisi terang memakai `hd25`.

## Hasil dibanding plan

| Plan | Hasil implementasi |
|---|---|
| Ukur black level untuk lane 25/15 | Selesai: `BLACK_LEVEL = {"bright": 0.073468, "dim": 0.138385}`. Klip black-level disimpan di `~/awc-baseline`. |
| Kalibrasi indeks cahaya antar exposure | Selesai: `RESPONSE = {"bright": 1.0, "dim": 1.3147}` dan pangkat indeks `1.8`. |
| Ambang redup/terang dengan hysteresis | Selesai: `dark=8.5`, `dim_enter=10.0`, `dim_exit=10.5`. Nilai tetap dapat dioverride lewat environment variables yang sudah ada. |
| Tetapkan batas noise/visibilitas | Selesai: `NOISE_LIMIT=1.17`. Di grey zone, noise di atas batas memilih lane redup; indeks di bawah `dark` langsung memilih lane redup. |
| Auto stabil 5 menit per kondisi | Tidak dilakukan untuk validasi akhir. Pengguna meminta uji 2 menit. Uji final low dan terang masing-masing punya 115 sampel aktif dan nol pergantian mode. |
| Lampu mati/nyala, `hd10`, backlight | Selesai dengan batas ukur yang dijelaskan di bagian validasi. |
| CPU/FPS target, sebagai langkah akhir | Selesai setelah validasi lainnya. Angka ada di bawah. |

## Kalibrasi

`light_index()` di `advan_workplus_backend.py` menghitung indeks dari luma yang dikoreksi black level, exposure profile, response lane, dan pangkat 1.8. Sampel pasangan yang dipakai:

| Kondisi | `hd25` luma → indeks | `hd15` luma → indeks | Keputusan |
|---|---:|---:|---|
| Redup | 81.2 → 3.441 | 120.6 → 3.65 | `hd15` |
| Menengah | 98.9 → 6.67 | 143.2 → 6.87 | `hd15` |
| Terang | 131.1 → 15.751 | 178.6 → 14.35 | `hd25` |

Plan meminta coba pangkat 1.8 dan 2.6 bila rasio pasangan menyebar lebih dari 10%. Dari data rekaman ulang, spread relatif rasio pada pangkat 1.8 adalah 14.9%, lebih kecil daripada pangkat 2.2 (18.1%) dan 2.6 (21.3%). Jadi pangkat 1.8 dipilih karena paling seragam dari tiga kandidat, walau target spread 10% tidak tercapai. Response dim dikalibrasi ke rata-rata rasio `1.3147`.

Menengah diperlakukan sebagai bagian dari low-light, bukan lane tersendiri. Ambang akhir menempatkan indeks sampel redup dan menengah di bawah `dim_exit`, sedangkan sampel terang berada di atas `dim_enter`.

## Masalah dan solusi

### Auto berosilasi pada data kalibrasi awal

Pasangan awal membuat nilai medium tumpang tindih dengan bright. Ambang awal `dark=3.91`, `dim_enter=4.6`, `dim_exit=4.9` masih menghasilkan pergantian bolak-balik. Uji 2 menit mencatat empat perubahan profil. Transisi kamera juga menghasilkan lonjakan indeks sementara ketika exposure/profile berubah, jadi menaikkan satu ambang saja tidak menyelesaikan masalah.

### Kalibrasi ulang dan kebijakan akhir

Pasangan `hd25`/`hd15` direkam ulang berurutan di kondisi menengah dan terang, tanpa memindahkan laptop atau objek. Respons baru memberi jarak yang lebih jelas antara menengah dan terang. Kebijakan akhir memakai `dark=8.5`, `dim_enter=10.0`, `dim_exit=10.5`, `NOISE_LIMIT=1.17`. Menengah dengan demikian dipertahankan di `hd15`, sedangkan terang memakai `hd25`.

Rekaman hasil dan file pembanding disimpan di `~/awc-baseline`, di luar repo.

## Validasi akhir

| Pemeriksaan | Hasil |
|---|---|
| Auto low/medium, 2 menit | 115/115 sampel aktif `hd15`; indeks `6.8–9.8`; FPS `14.9–15.0`; tidak berganti mode. |
| Auto terang, 2 menit | 115/115 sampel aktif `hd25`; indeks `18.2–20.2`; FPS `24.8–25.0`; tidak berganti mode. |
| `hd10` | FPS terukur `10.0`. |
| Lampu mati lalu nyala | Sampel pertama pada masing-masing jendela 12 detik sudah menunjukkan lane yang diminta (`hd15`, lalu bright lane). Waktu transisi tepat tidak dicatat; batas 5 detik plan belum dibuktikan dengan timestamp perubahan lampu. |
| Backlight | Klip sama diproses dengan local strength `0` dan `0.6`; pengguna memilih hasil `0.6`, sehingga nilai itu dipertahankan. |
| Pemeriksaan aplikasi | `advan-workplus-camera check`: loopback, kamera, FFmpeg, dan `v4l2-ctl` OK; log menunjukkan native engine aktif. |
| CPU aktif `hd25` | `23.4%` dari satu core; target `<=25%` lulus. FPS status `24.9`. |
| CPU aktif `hd15` | `10.3%` dari satu core. FPS status `15.0`. |
| CPU idle | `0.4%` dari satu core; target `<=3%` lulus. |
| Python | `python3 -m unittest discover -s tests -p 'test_*.py'`: 55 tes lulus. |
| Native DSP | `make -C native clean test`: lulus. |
| Diff | `git diff --check`: lulus sebelum commit kalibrasi. |

Status recorder FFmpeg kadang menampilkan warning non-monotonic DTS saat membaca loopback, tetapi proses keluar dengan status 0 dan seluruh sampel status kamera tetap aktif.

## Perubahan plan yang tersisa

- Uji kestabilan akhir dipersingkat dari 5 menit menjadi 2 menit atas permintaan pengguna; hasil final membuktikan stabilitas hanya pada jendela 2 menit.
- Kondisi menengah tidak diperlakukan sebagai lane ketiga: pengguna menetapkan medium sebagai low-light, sehingga targetnya `hd15`.
- Transisi lampu dinilai dari sampel status pertama pada jendela 12 detik, bukan pengukuran timestamp presisi terhadap saat lampu berubah.
- Rasio kalibrasi pangkat 1.8 masih memiliki spread 14.9%, di atas sasaran plan 10%; dipilih karena paling rendah di antara kandidat yang diuji, bukan karena sasaran tercapai.

## File utama

- `advan_workplus_backend.py`: black level, response, pangkat indeks, ambang, dan noise policy.
- `tests/test_hd_logic.py`: angka kalibrasi dan keputusan lane berdasarkan pasangan ukur.
- `docs/plans/2027-01-01-native-camera-engine.md`: plan dan kriteria penerimaan asal.
- Rekaman webcam dan pembanding: `~/awc-baseline/`.
