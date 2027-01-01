# Implementasi native camera — Task 1–15

Tanggal: 2027-01-01  
Rujukan: `docs/plans/2027-01-01-native-camera-engine.md`  
Commits terkait: `981fbbf` calibration, `ef6947d` tray test, `95836c3`/`ea4fc07` spec.

## Ringkasan

Task 1–15 mengganti pipeline gambar webcam dengan engine native C, menghubungkannya ke backend/tray/installer, lalu mengkalibrasi Auto memakai webcam laptop target. Implementasi akhir memakai lane low-light (`hd15`) untuk redup dan menengah, lane bright (`hd25`) untuk terang, dengan native engine sebagai jalur utama dan FFmpeg sebagai fallback.

## Catatan per task

| Task | Implementasi yang berhasil | Deviasi, temuan, atau batas |
|---|---|---|
| 1. DSP dan JPEG | Engine C11 memproses frame MJPEG/YUYV: temporal denoise, tone curve, skin-color adjustment, sharpening; unit test DSP/JPEG ditambahkan. | Pipeline mengubah frame berurutan, jadi metrik kualitas harus membandingkan input rekaman yang sama; klip ukur disimpan di `~/awc-baseline`, bukan repo. |
| 2. Native engine | Proses `awc-engine` menangkap kamera lewat V4L2, menulis loopback, menerima `open`/`look`/`close`/`quit`, mengirim status per frame; fake V4L2 dipakai untuk tes tanpa hardware. | Engine tetap satu thread sesuai plan; tidak ditambahkan jalur GPU atau dependency runtime baru. |
| 3. Python wrapper | `native_engine.py` mengelola subprocess, protokol kontrol, statistik, dan cleanup; tes proses/fake-device tersedia. | Tidak ada perubahan protokol eksternal yang memerlukan service baru. |
| 4. Backend | Backend menjalankan native engine dan mengelola kamera fisik, mode, state, dan fallback FFmpeg. | Fallback tetap dipertahankan untuk kegagalan build/engine. |
| 5. Installer/docs | `install.sh` membangun engine di mesin target; dokumentasi penggunaan/build dan lisensi diperbarui. | Binary dibangun lokal memakai `-march=native`, bukan didistribusikan lintas CPU. |
| 6. Alat ukur | `tools/measure.py` mengukur kualitas raw YUYV dan CPU proses daemon. | Metrik bersifat pengukuran lokal, bukan benchmark universal. |
| 7. Verifikasi webcam | Engine, kontrol profil, kualitas visual, FPS, dan CPU diuji pada webcam/laptop target. | Rekaman webcam tetap di luar repo (`~/awc-baseline`). Angka kualitas lama-vs-baru dari sesi awal tidak disalin ke spec ini; hasil yang bisa diverifikasi ulang ada pada file rekaman tersebut. |
| 8. Kontrol kamera | Kontrol kamera diukur pada perangkat nyata; profil final disimpan di `camera_controls.py`: `hd25` exposure 400, `hd24` 417, `hd15` 667, `hd10` 1000. | FPS aktual dibatasi kemampuan kamera/USB; karena itu tersedia fallback `hd24` dan `hd10`. |
| 9. Fallback low light | Revisi fallback low-light menjadi `hd10` (exposure 1000), mengganti rencana lama 16 fps. Tray, backend, wrapper, dan tes diselaraskan. | Hasil perangkat: `hd10` terukur 10.0 fps. |
| 10. Indeks cahaya | `light_index()` menormalkan luma dengan black level, exposure, dan response lane; controller memakai hysteresis serta memperlebar gap setelah flip berulang. | Kalibrasi awal tidak memisahkan kondisi menengah/terang dengan stabil; Task 15 merekam ulang pasangan dan mengganti konstanta provisional. |
| 11. Noise sebagai penentu | DSP mengirim estimasi `visible` setelah mempertimbangkan noise pada brightness subjek dan penguatan tone curve; state tampil pada JSON status. | Nilai batas awal tidak cocok di perangkat; disetel ulang ke `NOISE_LIMIT=1.17` pada Task 15. |
| 12. Metering berbobot wajah | Metering memadukan area tengah dengan piksel warna kulit yang terdeteksi, lalu menghaluskan kontribusi wajah. | Ini heuristik warna kulit, bukan face detector; keputusan tetap punya fallback ke metering tengah. |
| 13. Denoise/transisi adaptif | Kekuatan denoise dan sharpening mengikuti noise terlihat; perpindahan look diperlunak agar perubahan exposure/profile tidak menimbulkan lonjakan mencolok. | Perubahan profil tetap menimbulkan transient pada light index; stabilitas dinilai setelah settle dan dengan hysteresis. |
| 14. Local tone mapping | Peta lokal halus mengangkat area lebih gelap dan menahan highlight; `LOCAL_STRENGTH=0.6`. | Pada perbandingan backlight pengguna memilih hasil `0.6` dibanding `0`; nilai dipertahankan. |
| 15. Kalibrasi akhir | Pasangan rekaman baru, black level, response, gamma, ambang/noise policy, validasi Auto, `hd10`, backlight, dan CPU diselesaikan. | Uji stabilitas final 2 menit, bukan 5 menit, sesuai permintaan pengguna. Rasio kalibrasi masih lebih menyebar daripada target plan; detail di bawah. |

Tasks 1–14 sudah berada dalam riwayat sampai `98c82bd`; status dan bukti hardware yang bersifat lokal jangan disamakan dengan tes sintetis saja.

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

## Task 15 — kalibrasi

`light_index()` di `advan_workplus_backend.py` menghitung indeks dari luma yang dikoreksi black level, exposure profile, response lane, dan pangkat 1.8. Sampel pasangan yang dipakai:

| Kondisi | `hd25` luma → indeks | `hd15` luma → indeks | Keputusan |
|---|---:|---:|---|
| Redup | 81.2 → 3.441 | 120.6 → 3.65 | `hd15` |
| Menengah | 98.9 → 6.67 | 143.2 → 6.87 | `hd15` |
| Terang | 131.1 → 15.751 | 178.6 → 14.35 | `hd25` |

Plan meminta coba pangkat 1.8 dan 2.6 bila rasio pasangan menyebar lebih dari 10%. Dari data rekaman ulang, spread relatif rasio pada pangkat 1.8 adalah 14.9%, lebih kecil daripada pangkat 2.2 (18.1%) dan 2.6 (21.3%). Jadi pangkat 1.8 dipilih karena paling seragam dari tiga kandidat, walau target spread 10% tidak tercapai. Response dim dikalibrasi ke rata-rata rasio `1.3147`.

Menengah diperlakukan sebagai bagian dari low-light, bukan lane tersendiri. Ambang akhir menempatkan indeks sampel redup dan menengah di bawah `dim_exit`, sedangkan sampel terang berada di atas `dim_enter`.

## Task 15 — masalah dan solusi

### Auto berosilasi pada data kalibrasi awal

Pasangan awal membuat nilai medium tumpang tindih dengan bright. Ambang awal `dark=3.91`, `dim_enter=4.6`, `dim_exit=4.9` masih menghasilkan pergantian bolak-balik. Uji 2 menit mencatat empat perubahan profil. Transisi kamera juga menghasilkan lonjakan indeks sementara ketika exposure/profile berubah, jadi menaikkan satu ambang saja tidak menyelesaikan masalah.

### Kalibrasi ulang dan kebijakan akhir

Pasangan `hd25`/`hd15` direkam ulang berurutan di kondisi menengah dan terang, tanpa memindahkan laptop atau objek. Respons baru memberi jarak yang lebih jelas antara menengah dan terang. Kebijakan akhir memakai `dark=8.5`, `dim_enter=10.0`, `dim_exit=10.5`, `NOISE_LIMIT=1.17`. Menengah dengan demikian dipertahankan di `hd15`, sedangkan terang memakai `hd25`.

Rekaman hasil dan file pembanding disimpan di `~/awc-baseline`, di luar repo.

## Validasi akhir dan penerimaan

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
- `native/awc_dsp.c`: DSP, metering, denoise adaptif, dan local tone mapping.
- `native/awc_engine.c`, `native_engine.py`, `camera_controls.py`: capture/stream, kontrol kamera, fallback.
- `tools/measure.py`: metrik kualitas dan penggunaan CPU.
- `docs/plans/2027-01-01-native-camera-engine.md`: plan dan kriteria penerimaan asal.
- Rekaman webcam dan pembanding: `~/awc-baseline/`.
