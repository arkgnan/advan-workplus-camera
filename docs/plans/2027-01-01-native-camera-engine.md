# Native Camera Engine (C + AVX2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Gambar webcam lebih bersih, terang, dan detail pada 25 fps (good light) dan 15 fps (low light), dengan beban CPU jauh lebih kecil daripada pipeline FFmpeg sekarang.

**Architecture:** Satu proses C (`awc-engine`) menangkap MJPEG dari webcam, melakukan denoise, tone, dan sharpening, lalu menulis langsung ke `v4l2loopback`. Python tetap memegang tray, pemilihan mode, dan kontrol kamera lewat `v4l2-ctl`; Python mengirim perintah teks ke stdin engine dan membaca statistik dari stdout-nya. Pipeline FFmpeg lama tetap ada sebagai fallback otomatis.

**Tech Stack:** C11, libjpeg-turbo (TurboJPEG API), V4L2, GNU Make, Python 3 standard library, `unittest`.

---

## 0. Baca ini dulu

### Aturan untuk pelaksana

1. Kerjakan task **berurutan**, 0 sampai 15. Jangan melompat.
2. **Task 0-8:** salin blok kode **persis**. Jangan merapikan, mengganti nama, atau "memperbaiki" konstanta. **Task 9-15:** kodenya referensi yang belum diuji; boleh disesuaikan, dengan aturan di awal Bagian B.
3. Blok **CARI / GANTI**: teks CARI muncul tepat satu kali di file. Kalau tidak ketemu, atau ketemu lebih dari satu, **berhenti dan laporkan**. Jangan menebak.
4. Kalau hasil perintah berbeda dari "Hasil yang diharapkan", **berhenti dan laporkan** output lengkapnya. Jangan mengubah test supaya lolos.
5. Semua perintah dijalankan dari root repo di laptop Linux, kecuali disebut lain, dan memakai **bash**. CachyOS sering memakai fish; ketik `bash` dulu di terminal. Proyek ini tidak bisa dijalankan di Windows.
6. Jangan menjalankan `sudo`, `modprobe`, atau `git push` tanpa izin pengguna.
7. Jangan merekam webcam sebelum pengguna mengizinkan (Task 7, 8, dan 15). Rekaman disimpan di `~/awc-baseline`, tidak pernah di dalam repo.
8. Jangan menambah VA-API, Vulkan, OpenCL, AI, thread, atau opsi konfigurasi selain yang tertulis di dokumen ini.

### Keputusan yang sudah final

| Keputusan | Alasan |
|---|---|
| C + AVX2 di CPU, tanpa GPU/VA-API | Disetujui pengguna. Beban 720p kecil; GPU menambah kerumitan. |
| AVX2 lewat `-O3 -march=native`, tanpa intrinsics | Engine di-compile di laptop pemakai. Satu kode sumber juga jalan di CPU tanpa AVX2. |
| Satu thread | Sekitar 6 ms per frame, sedangkan jatah 40 ms (25 fps). |
| FFmpeg tetap jadi fallback | Compiler belum tentu ada; engine bisa gagal mulai. |
| `HD_PROFILES` tidak diubah sampai Task 8 | Kontrol kamera hanya boleh berubah berdasarkan rekaman nyata. |
| FPS utama tetap 25/15. Fallback 24 fps dan, mulai Task 9, 10 fps | Terang didapat dari menggabungkan frame, bukan memperpanjang exposure. |

### Masalah pada pipeline sekarang

1. `removegrain=m0=4` membatasi tiap piksel ke nilai tengah tetangganya, sehingga detail kulit dan rambut hilang.
2. Gamma 1.45-1.55 ikut mengangkat noise yang tersisa.
3. `hqdn3d` menilai gerakan per piksel, sehingga noise besar dianggap gerakan dan lolos.
4. `colorbalance` hanya menerima RGB: dua konversi warna per frame, ditambah hitungan HSL per piksel.
5. Setiap frame lewat FFmpeg -> Python -> FFmpeg kedua (sekitar 46 MB/s pada 25 fps, dua kali).
6. Saat idle, gambar diam tetap dikirim 30 kali per detik.
7. Pada FFmpeg 8.1, output YUYV tetap full range (0-255), sedangkan aplikasi video umumnya menganggapnya limited range (16-235). Akibatnya bayangan dan highlight terpotong. Engine baru mengonversi dengan benar.
8. `colorbalance=rm` ternyata hanya mengurangi merah di bayangan. Midtone wajah tidak tersentuh, dan bayangan bisa tampak kehijauan. Engine meniru perilaku ini dulu; Task 7 Step 7 menyetelnya dengan rekaman nyata.

### Algoritma per frame

Urutannya penting: **denoise -> terangkan -> tajamkan**.

1. **Decode** MJPEG ke YUV planar. Frame terpotong dibuang.
2. **Ukur gerakan** per blok 8x8 terhadap hasil frame sebelumnya: selisih absolut rata-rata dan pergeseran kecerahan rata-rata.
3. **Perkirakan noise** untuk 8 tingkat kecerahan dari blok yang paling diam. Ambang gerakan mengikuti noise ini.
4. **Bobot frame baru** `w`: 0.12-0.25 di area diam, 1.0 di area bergerak. Area bergerak diperluas satu blok dan dihaluskan antarblok.
5. **Denoise:** `hist += (input - hist) * w`. `input` diberi blur 3x3 terbatas yang makin kuat bila `w` besar.
6. **Tone curve:** `f(x) = x(1+k)/(1+kx)`. Hitam tetap hitam, putih tetap putih. `k` dihitung dari kecerahan tengah gambar dan berubah perlahan.
7. **Skin tone:** geser U/V untuk mengurangi merah. Besar dan rentang kecerahannya meniru `colorbalance` lama yang diukur langsung: aktif di level output 27-100, puncaknya di 64.
8. **Sharpening** yang mengabaikan selisih kecil (noise) dan membatasi halo.

`luma` yang dilaporkan engine sengaja dihitung dengan rumus `eq` lama. Karena itu `THRESHOLDS` (127/151) untuk pindah mode **tidak berubah** di Task 0-8. Task 10 menggantinya dengan indeks cahaya, dan tetap membutuhkan rumus yang sama.

### Bukti dari prototipe

Bagian ini hanya untuk Task 0-8. Task 9-15 belum diuji sama sekali.

Diuji pada 1 Januari 2027 di container Alpine (GCC 15.2, FFmpeg 8.1.4, Intel Core Ultra 7 255U), dengan video sintetis yang dikompresi MJPEG. **Belum diuji di laptop Advan atau webcam asli.**

| Ukuran (mode low light) | FFmpeg lama | Engine baru |
|---|---|---|
| Noise relatif, noise berat (lebih kecil lebih baik) | 5.19% | 2.95% |
| Noise relatif, noise ringan | 1.55% | 1.07% |
| Detail, noise berat (lebih besar lebih baik) | 0.81 | 1.09 |
| Jejak ghosting | ~0 | ~0 |
| Waktu CPU filter per frame | 75 ms (satu thread), 183 ms (thread bawaan) | sekitar 3.5 ms |
| Waktu decode per frame | sekitar 2 ms | 2-4 ms |

Yang sudah terbukti: semua kode Task 1-6 compile tanpa warning, test C lolos (juga dengan UndefinedBehaviorSanitizer), dan test Python non-GUI lolos dengan kamera palsu. Yang **belum**: webcam asli, `v4l2loopback` asli, AddressSanitizer (tidak tersedia di Alpine), glibc, dan `tests/test_tray.py` (butuh PySide6).

### Target penerimaan

| Ukuran | Target |
|---|---|
| FPS terukur | >= 24.5 (good light), >= 14.5 (low light), >= 9.5 (fallback low light) |
| CPU saat aktif 25 fps | <= 25% dari satu core |
| CPU saat idle | <= 3% dari satu core |
| `noise_pct` | lebih rendah dari FFmpeg pada rekaman yang sama |
| `detail` | tidak lebih rendah dari FFmpeg |
| Penilaian mata | tidak ada jejak saat tangan digerakkan; pengguna lebih suka hasil baru |

### Peta file

| File | Status | Tanggung jawab |
|---|---|---|
| `native/awc_dsp.h`, `native/awc_dsp.c` | baru | Algoritma gambar. Tanpa I/O. |
| `native/awc_jpeg.h`, `native/awc_jpeg.c` | baru | Decode MJPEG. |
| `native/awc_v4l2.h`, `native/awc_v4l2.c` | baru | Tangkap kamera dan tulis loopback. |
| `native/awc_engine.c` | baru | Proses utama dan protokol teks. |
| `native/Makefile` | baru | Build dan test. |
| `native/tests/test_dsp.c` | baru | Unit test C. |
| `native/tests/fake_v4l2.c` | baru | Kamera palsu untuk test. |
| `native_engine.py` | baru | Pembungkus proses engine untuk Python. |
| `tests/test_native_engine.py` | baru | Test end-to-end tanpa hardware. |
| `tools/measure.py` | baru | Ukur noise, detail, dan CPU. |
| `advan_workplus_backend.py` | ubah | Pakai engine bila ada. |
| `install.sh`, `.gitignore`, dokumen | ubah | Build saat install. |
| `camera_controls.py` | ubah di Task 8 dan 9 | Profil kontrol kamera. |
| `advan_workplus_tray.py` | ubah di Task 9 | Menu fallback 10 fps. |
| `uninstall.sh` | **tidak berubah** | Sudah menghapus seluruh folder install. |

### Protokol engine

`awc-engine serve LOOPBACK SLATE`, satu perintah per baris:

| Python -> engine | Arti |
|---|---|
| `open /dev/video0 bright` | Buka kamera dengan look `bright`, `dim`, atau `off` |
| `look dim` | Ganti look tanpa memutus stream |
| `close` | Tutup kamera, kembali ke slate |
| `quit`, atau stdin tertutup | Keluar |

| Engine -> Python | Arti |
|---|---|
| `ready` | Loopback terbuka, slate terkirim |
| `opened`, `closed` | Konfirmasi |
| `stat WAKTU LUMA BANDING MOTION NOISE LIFT` | Satu baris per frame |
| `error TEKS` | Kamera gagal; engine tetap hidup kecuali loopback yang rusak |

Task 11 menambah satu kolom di akhir baris `stat`: `VISIBLE`.

---

## Task 0: Persiapan

**Files:** tidak ada yang berubah.

- [ ] **Step 1: Pastikan repo bersih dan buat branch**

```bash
git status --short
git switch -c feat/native-engine
```

Hasil yang diharapkan: perintah pertama tidak menampilkan perubahan kode (folder `docs/` boleh muncul), lalu `Switched to a new branch 'feat/native-engine'`.

- [ ] **Step 2: Periksa dependensi build**

```bash
cc --version | head -1; make --version | head -1; pkg-config --modversion libturbojpeg; ffmpeg -version | head -1
```

Hasil yang diharapkan: empat baris versi, tanpa `not found`. Kalau ada yang kurang, minta pengguna menjalankan ini di CachyOS:

```bash
sudo pacman -S --needed base-devel libjpeg-turbo ffmpeg v4l-utils
```

- [ ] **Step 3: Catat hasil test awal**

```bash
python3 -m unittest discover -s tests -p 'test_*.py' 2>&1 | tail -4
```

Hasil yang diharapkan: `OK`. Kalau sudah gagal sebelum ada perubahan, berhenti dan laporkan.

---

## Task 1: Inti pemrosesan gambar

**Files:**
- Create: `native/Makefile`, `native/tests/test_dsp.c`
- Create: `native/awc_dsp.h`, `native/awc_dsp.c`, `native/awc_jpeg.h`, `native/awc_jpeg.c`

- [ ] **Step 1: Buat folder**

```bash
mkdir -p native/tests
```

- [ ] **Step 2: Tulis `native/Makefile`**

Baris perintah di Makefile **wajib** diawali karakter TAB, bukan spasi.

```makefile
# Built on the target machine, so -march=native selects AVX2 when the CPU has it.
CC ?= cc
OUT ?= .
CFLAGS ?= -O3 -march=native
CPPFLAGS += -D_GNU_SOURCE
WARN = -std=c11 -Wall -Wextra
JPEG_CFLAGS := $(shell pkg-config --cflags libturbojpeg)
JPEG_LIBS := $(shell pkg-config --libs libturbojpeg)
CORE = awc_dsp.c awc_jpeg.c
HEADERS = awc_dsp.h awc_jpeg.h awc_v4l2.h
SAN = -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all

all: $(OUT)/awc-engine

$(OUT)/awc-engine: awc_engine.c awc_v4l2.c $(CORE) $(HEADERS)
	$(CC) $(WARN) $(CPPFLAGS) $(CFLAGS) $(JPEG_CFLAGS) -o $@ awc_engine.c awc_v4l2.c $(CORE) $(JPEG_LIBS) -lm

$(OUT)/test-dsp: tests/test_dsp.c $(CORE) $(HEADERS)
	$(CC) $(WARN) $(CPPFLAGS) $(CFLAGS) $(JPEG_CFLAGS) -I. -o $@ tests/test_dsp.c $(CORE) $(JPEG_LIBS) -lm

$(OUT)/fake_v4l2.so: tests/fake_v4l2.c
	$(CC) $(WARN) $(CPPFLAGS) -O1 -shared -fPIC -o $@ tests/fake_v4l2.c -ldl

test: $(OUT)/test-dsp
	$(OUT)/test-dsp

sanitize:
	$(MAKE) -B CFLAGS="$(SAN)" test
	$(RM) $(OUT)/test-dsp

clean:
	$(RM) $(OUT)/awc-engine $(OUT)/test-dsp $(OUT)/fake_v4l2.so

.PHONY: all test sanitize clean
```

- [ ] **Step 3: Tulis test `native/tests/test_dsp.c`**

```c
/* Unit tests for the image pipeline. Synthetic frames only, no camera. */
#include "awc_dsp.h"
#include "awc_jpeg.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <turbojpeg.h>

static int failures;
#define CHECK(cond, ...) do { if (!(cond)) { failures++; \
    printf("FAIL %s:%d %s | ", __FILE__, __LINE__, #cond); printf(__VA_ARGS__); puts(""); } } while (0)

static uint8_t Y[AWC_W * AWC_H], U[AWC_CW * AWC_H], V[AWC_CW * AWC_H];
static uint8_t out[AWC_W * AWC_H * 2];
static uint32_t seed = 1;

static int noise(int amplitude)
{
    seed ^= seed << 13; seed ^= seed >> 17; seed ^= seed << 5;
    return (int)(seed % (unsigned)(2 * amplitude + 1)) - amplitude;
}

static void fill(int level, int amplitude)
{
    for (size_t i = 0; i < sizeof Y; i++) Y[i] = (uint8_t)(level + (amplitude ? noise(amplitude) : 0));
    memset(U, 128, sizeof U);
    memset(V, 128, sizeof V);
}

static awc_image image(void) { return (awc_image){Y, U, V, AWC_W, AWC_CW, 0}; }

static double luma_std(void)
{
    double s = 0, q = 0, n = 0;
    for (size_t i = 0; i < sizeof out; i += 2) { s += out[i]; q += out[i] * out[i]; n++; }
    return sqrt(q / n - s / n * s / n);
}

static void test_tone(void)
{
    CHECK(awc_tone(0, 1.5f) == 0, "black stays black");
    CHECK(fabsf(awc_tone(1, 1.5f) - 1) < 1e-5f, "white stays white");
    for (int i = 1; i <= 100; i++) CHECK(awc_tone(i / 100.f, 1.6f) > awc_tone((i - 1) / 100.f, 1.6f), "step %d", i);
    float k = awc_lift_for(0.3f, 0.5f, 5);
    CHECK(fabsf(awc_tone(0.3f, k) - 0.5f) < 1e-4f, "lift reaches target");
    CHECK(awc_lift_for(0.7f, 0.5f, 5) == 0, "bright scene not lifted");
    CHECK(awc_lift_for(0, 0.5f, 1.6f) == 1.6f, "lift is limited");
}

static void test_off_only_converts_range(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_OFF);
    int in[3] = {0, 128, 255}, want[3] = {16, 126, 235};
    for (int i = 0; i < 3; i++) {
        fill(in[i], 0);
        awc_process(s, &im, out, &st);
        CHECK(abs(out[0] - want[i]) <= 1, "in %d out %d", in[i], out[0]);
        CHECK(out[1] == 128 && out[3] == 128, "neutral chroma %d %d", out[1], out[3]);
    }
    awc_destroy(s);
}

static void test_still_noise_is_reduced(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_DIM);
    double first = 0;
    for (int f = 0; f < 40; f++) {
        fill(60, 6);
        awc_process(s, &im, out, &st);
        if (f == 0) first = luma_std();
    }
    double last = luma_std();
    CHECK(last < first * 0.4, "first %.2f last %.2f", first, last);
    awc_destroy(s);
}

/* A moved object must reach its new brightness at once: no ghost trail. */
static void test_motion_has_no_trail(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_DIM);
    for (int f = 0; f < 40; f++) {
        fill(60, 4);
        if (f < 39)
            for (int y = 300; y < 420; y++) memset(Y + y * AWC_W + 600, 180, 120);
        awc_process(s, &im, out, &st);
    }
    double inside = 0, outside = 0;
    for (int y = 320; y < 400; y++)
        for (int x = 0; x < 80; x++) {
            inside += out[2 * (y * AWC_W + 620 + x)];
            outside += out[2 * (y * AWC_W + 200 + x)];
        }
    CHECK(fabs(inside - outside) / 6400 < 3, "ghost %.2f", (inside - outside) / 6400);
    awc_destroy(s);
}

static void test_stats_match_controller_scale(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_BRIGHT);
    fill(100, 0);
    awc_process(s, &im, out, &st);
    /* eq=contrast=1.03:gamma=1.45:gamma_weight=0.85 maps 100 to 126 */
    CHECK(fabsf(st.luma - 126) <= 2, "luma %.1f", st.luma);
    CHECK(st.banding < 0.01f, "banding %.2f", st.banding);
    CHECK(st.motion == 0, "motion %.2f", st.motion);
    for (int y = 0; y < AWC_H; y++) memset(Y + y * AWC_W, (y / 20) % 2 ? 110 : 90, AWC_W);
    awc_reset(s);
    awc_process(s, &im, out, &st);
    CHECK(st.banding > 5, "banding %.2f", st.banding);
    awc_destroy(s);
}

/* Red correction acts on shadows only, like the FFmpeg colorbalance setting. */
static void test_red_correction_band(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_BRIGHT);
    fill(34, 0);
    awc_process(s, &im, out, &st);
    CHECK(out[0] > 50 && out[0] < 80, "shadow level %d", out[0]);
    CHECK(out[3] <= 119 && out[1] >= 131, "shadow chroma %d %d", out[1], out[3]);
    awc_reset(s);
    fill(140, 0);
    awc_process(s, &im, out, &st);
    CHECK(out[1] == 128 && out[3] == 128, "bright chroma %d %d", out[1], out[3]);
    awc_destroy(s);
}

static void test_extremes_stay_in_range(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    for (int look = AWC_OFF; look <= AWC_DIM; look++) {
        awc_set_look(s, look);
        for (int f = 0; f < 6; f++) {
            for (size_t i = 0; i < sizeof Y; i++) Y[i] = noise(1) > 0 ? 255 : 0;
            for (size_t i = 0; i < sizeof U; i++) { U[i] = noise(1) > 0 ? 255 : 0; V[i] = 255 - U[i]; }
            awc_process(s, &im, out, &st);
            int lo = 255, hi = 0;
            for (size_t i = 0; i < sizeof out; i++) { if (out[i] < lo) lo = out[i]; if (out[i] > hi) hi = out[i]; }
            CHECK(lo >= 15 && hi <= 240, "look %d range %d..%d", look, lo, hi);
        }
    }
    awc_destroy(s);
}

static void test_jpeg(int sub)
{
    awc_jpeg *j = awc_jpeg_create();
    tjhandle tj = tjInitCompress();
    unsigned char *jpg = NULL;
    unsigned long size = 0;
    static uint8_t rgb[AWC_W * AWC_H * 3];
    memset(rgb, 90, sizeof rgb);
    CHECK(tjCompress2(tj, rgb, AWC_W, 0, AWC_H, TJPF_RGB, &jpg, &size, sub, 85, 0) == 0, "encode");
    awc_image im;
    CHECK(awc_jpeg_decode(j, jpg, size, &im) == 0, "decode");
    CHECK(im.chroma_vshift == (sub == TJSAMP_420), "vshift %d", im.chroma_vshift);
    CHECK(abs(im.y[5000] - 90) <= 1 && im.u[5000] == 128, "pixels %d %d", im.y[5000], im.u[5000]);
    CHECK(awc_jpeg_decode(j, jpg, size / 2, &im) == -1, "cut frame rejected");
    CHECK(awc_jpeg_decode(j, jpg, 0, &im) == -1, "empty frame rejected");
    tjFree(jpg);
    tjDestroy(tj);
    awc_jpeg_destroy(j);
}

int main(void)
{
    test_tone();
    test_off_only_converts_range();
    test_still_noise_is_reduced();
    test_motion_has_no_trail();
    test_stats_match_controller_scale();
    test_red_correction_band();
    test_extremes_stay_in_range();
    test_jpeg(TJSAMP_422);
    test_jpeg(TJSAMP_420);
    puts(failures ? "FAILED" : "OK");
    return failures != 0;
}
```

- [ ] **Step 4: Jalankan test, pastikan gagal**

```bash
make -C native test
```

Hasil yang diharapkan: GAGAL dengan pesan `No rule to make target 'awc_dsp.c'`.

- [ ] **Step 5: Tulis `native/awc_dsp.h`**

```c
/* Image pipeline for Advan WorkPlus Camera. Pure functions, no I/O. */
#ifndef AWC_DSP_H
#define AWC_DSP_H

#include <stddef.h>
#include <stdint.h>

#define AWC_W 1280
#define AWC_H 720
#define AWC_CW (AWC_W / 2)
#define AWC_FRAME_BYTES ((size_t)AWC_W * AWC_H * 2)

typedef enum { AWC_OFF, AWC_BRIGHT, AWC_DIM } awc_look;

/* Planar full-range (JPEG) input. Chroma is always AWC_CW wide.
 * chroma_vshift: 0 = 4:2:2 (720 chroma rows), 1 = 4:2:0 (360 rows). */
typedef struct {
    const uint8_t *y, *u, *v;
    int y_stride, c_stride;
    int chroma_vshift;
} awc_image;

typedef struct {
    float luma;    /* centre brightness on the scale used by THRESHOLDS */
    float banding; /* horizontal light-band score */
    float motion;  /* mean row brightness change since previous frame */
    float noise;   /* estimated noise, mean absolute difference, 0..255 */
    float lift;    /* current tone-curve strength */
} awc_stats;

typedef struct awc_state awc_state;

awc_state *awc_create(void);
void awc_destroy(awc_state *s);
/* Forget history; call after opening the camera. */
void awc_reset(awc_state *s);
/* Change look without dropping history. */
void awc_set_look(awc_state *s, awc_look look);
/* Filter one frame into limited-range YUYV (AWC_FRAME_BYTES bytes). */
void awc_process(awc_state *s, const awc_image *in, uint8_t *yuyv, awc_stats *stats);

/* Exposed for unit tests. */
float awc_tone(float x, float lift);
float awc_lift_for(float mean, float target, float max_lift);

#endif
```

- [ ] **Step 6: Tulis `native/awc_dsp.c`**

```c
/* Order matters: denoise first, brighten second, sharpen last.
 * Loops are plain C written so GCC/Clang vectorise them (AVX2 with
 * -O3 -march=native). Keep loop bodies free of branches and calls. */
#include "awc_dsp.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define BLOCK 8
#define BW (AWC_W / BLOCK)
#define BH (AWC_H / BLOCK)
#define BINS 8            /* noise is tracked separately per brightness band */
#define FRAC 7            /* history keeps 7 fractional bits */
#define ONE_Q15 32767
#define TONE_SHIFT 3      /* 15-bit history value -> 12-bit LUT index */
#define TONE_SIZE 4096
/* FFmpeg colorbalance "midtones" peak near output level 64, not 128 (measured).
 * 2.0 reproduces that; a smaller value moves the correction to brighter areas. */
#define SKIN_BAND 2.0f
#define STAT_W 64
#define STAT_H 36

typedef struct {
    float alpha_min;      /* weight of the new frame in still areas */
    float black;          /* input level mapped to black, removes haze */
    float target;         /* wanted centre brightness after tone curve, 0..1 */
    float max_lift;       /* limit for tone curve strength */
    float saturation;
    float shift_u, shift_v; /* red correction, 8-bit units */
    int sharpen;          /* Q8 sharpening amount */
    int core;             /* detail smaller than this is treated as noise */
    /* Same constants as the FFmpeg eq filter; used only so reported luma
     * stays comparable with THRESHOLDS in the Python controller. */
    float ref_contrast, ref_gamma;
} look_params;

static const look_params LOOKS[] = {
    [AWC_OFF]    = {1.00f, 0.00f, 0.00f, 0.0f, 1.00f, 0.0f,   0.0f,   0, 0, 1.00f, 1.00f},
    [AWC_BRIGHT] = {0.25f, 0.02f, 0.58f, 1.2f, 0.98f, 5.0f, -11.0f, 110, 2, 1.03f, 1.45f},
    [AWC_DIM]    = {0.12f, 0.03f, 0.54f, 1.6f, 0.95f, 7.5f, -18.0f,  90, 3, 1.08f, 1.55f},
};

struct awc_state {
    int16_t hist_y[AWC_H][AWC_W];
    int16_t hist_u[AWC_H][AWC_CW];
    int16_t hist_v[AWC_H][AWC_CW];
    uint8_t luma[AWC_H][AWC_W];          /* toned luma before sharpening */
    int16_t weight[BH][BW];              /* Q15 temporal weight per block */
    int16_t weight_row[2][AWC_W];        /* horizontally expanded weights */
    float noise[BINS];
    uint8_t tone[TONE_SIZE];
    uint8_t ref[256];
    int16_t skin[256];                   /* Q8 red-correction weight by output luma */
    float rows[STAT_H];
    float lift, built_lift;
    int have_history, have_rows, look_dirty;
    awc_look look;
};

static int clampi(int v, int n) { return v < 0 ? 0 : v >= n ? n - 1 : v; }
static float maxf(float a, float b) { return a > b ? a : b; }
static float clampf(float v, float lo, float hi) { return v < lo ? lo : v > hi ? hi : v; }

float awc_tone(float x, float lift) { return x * (1.0f + lift) / (1.0f + lift * x); }

float awc_lift_for(float mean, float target, float max_lift)
{
    if (mean < 0.02f) mean = 0.02f;
    if (mean >= target) return 0.0f;
    return clampf((target - mean) / (mean * (1.0f - target)), 0.0f, max_lift);
}

awc_state *awc_create(void)
{
    size_t size = (sizeof(awc_state) + 63) & ~(size_t)63;
    awc_state *s = aligned_alloc(64, size);
    if (!s) return NULL;
    memset(s, 0, size);
    awc_set_look(s, AWC_BRIGHT);
    awc_reset(s);
    return s;
}

void awc_destroy(awc_state *s) { free(s); }

void awc_reset(awc_state *s)
{
    s->have_history = s->have_rows = 0;
    s->lift = -1.0f;
    for (int i = 0; i < BINS; i++) s->noise[i] = 2.0f;
}

void awc_set_look(awc_state *s, awc_look look)
{
    const look_params *p = &LOOKS[look];
    s->look = look;
    s->look_dirty = 1;
    for (int i = 0; i < 256; i++) {
        float v = i / 255.0f;
        if (look != AWC_OFF) {
            v = p->ref_contrast * (v - 0.5f) + 0.5f;
            v = v <= 0.0f ? 0.0f : v * 0.15f + powf(v, 1.0f / p->ref_gamma) * 0.85f;
        }
        s->ref[i] = (uint8_t)clampf(v * 255.0f + 0.5f, 0.0f, 255.0f);
        float l = i / 255.0f * SKIN_BAND;
        float w = clampf((l - 0.333f) * 4.0f + 0.5f, 0.0f, 1.0f)
                * clampf((0.667f - l) * 4.0f + 0.5f, 0.0f, 1.0f);
        s->skin[i] = (int16_t)(w * 256.0f + 0.5f);
    }
}

static void build_tone(awc_state *s)
{
    float black = LOOKS[s->look].black;
    for (int i = 0; i < TONE_SIZE; i++) {
        float x = i * (float)(1 << TONE_SHIFT) / (255.0f * (1 << FRAC));
        x = clampf((x - black) / (1.0f - black), 0.0f, 1.0f);
        s->tone[i] = (uint8_t)(16.0f + 219.0f * awc_tone(x, s->lift) + 0.5f);
    }
    s->built_lift = s->lift;
    s->look_dirty = 0;
}

/* ---- motion and noise -------------------------------------------------- */

static float ramp(float v, float lo, float hi) { return clampf((v - lo) / (hi - lo), 0.0f, 1.0f); }

static void measure_blocks(awc_state *s, const awc_image *in)
{
    static _Thread_local float mad[BH][BW], shift[BH][BW];
    static _Thread_local uint8_t bin[BH][BW];
    static _Thread_local int16_t raw[BH][BW];
    unsigned hist[BINS][256] = {{0}};
    unsigned count[BINS] = {0};

    for (int by = 0; by < BH; by++) {
        int32_t sad[BW] = {0}, sum[BW] = {0}, level[BW] = {0};
        for (int r = 0; r < BLOCK; r += 2) { /* every second row is enough */
            const uint8_t *cur = in->y + (size_t)(by * BLOCK + r) * in->y_stride;
            const int16_t *old = s->hist_y[by * BLOCK + r];
            for (int bx = 0; bx < BW; bx++) {
                int a = 0, d = 0, l = 0;
                for (int k = 0; k < BLOCK; k++) {
                    int c = cur[bx * BLOCK + k];
                    int e = c - ((old[bx * BLOCK + k] + (1 << (FRAC - 1))) >> FRAC);
                    a += e < 0 ? -e : e;
                    d += e;
                    l += c;
                }
                sad[bx] += a;
                sum[bx] += d;
                level[bx] += l;
            }
        }
        for (int bx = 0; bx < BW; bx++) {
            mad[by][bx] = sad[bx] / 32.0f;
            shift[by][bx] = abs(sum[bx]) / 32.0f;
            int b = level[bx] / 32 * BINS / 256;
            bin[by][bx] = (uint8_t)b;
            int h = sad[bx] / 4; /* 1/8 grey level per histogram step */
            hist[b][h > 255 ? 255 : h]++;
            count[b]++;
        }
    }

    /* Most of a webcam scene is still, so the lower half is pure noise. */
    for (int b = 0; b < BINS; b++) {
        if (count[b] < 40) continue;
        unsigned want = count[b] * 45 / 100, seen = 0;
        int h = 0;
        while (h < 255 && (seen += hist[b][h]) <= want) h++;
        float n = clampf(h / 8.0f, 0.5f, 10.0f);
        s->noise[b] += (n - s->noise[b]) * 0.1f;
    }

    float lo = LOOKS[s->look].alpha_min;
    for (int by = 0; by < BH; by++)
        for (int bx = 0; bx < BW; bx++) {
            float n = s->noise[bin[by][bx]], near_mad = 0, near_shift = 0;
            for (int j = by - 1; j <= by + 1; j++)
                for (int i = bx - 1; i <= bx + 1; i++) {
                    near_mad += mad[clampi(j, BH)][clampi(i, BW)];
                    near_shift += shift[clampi(j, BH)][clampi(i, BW)];
                }
            /* One block alone must differ a lot; a 3x3 group may differ less. */
            float m = maxf(ramp(mad[by][bx] / n, 3.0f, 5.0f), ramp(near_mad / (9.0f * n), 2.0f, 3.0f));
            float d = maxf(ramp(shift[by][bx] / n, 2.0f, 3.0f), ramp(near_shift / (9.0f * n), 1.2f, 2.0f));
            float w = lo + (1.0f - lo) * maxf(m, d);
            raw[by][bx] = (int16_t)(w * ONE_Q15);
        }

    /* Grow moving areas by one block so object edges do not leave trails. */
    for (int by = 0; by < BH; by++)
        for (int bx = 0; bx < BW; bx++) {
            int16_t w = 0;
            for (int j = by ? by - 1 : 0; j <= by + 1 && j < BH; j++)
                for (int i = bx ? bx - 1 : 0; i <= bx + 1 && i < BW; i++)
                    if (raw[j][i] > w) w = raw[j][i];
            s->weight[by][bx] = w;
        }
}

static void expand_weights(const int16_t *blocks, int16_t *row)
{
    for (int x = 0; x < AWC_W; x++) {
        int p = 2 * x + 1 - BLOCK; /* distance from first block centre, half pixels */
        int b = p < 0 ? 0 : p / (2 * BLOCK);
        int n = b + 1 < BW ? b + 1 : b;
        int f = p < 0 ? 0 : p % (2 * BLOCK);
        row[x] = (int16_t)((blocks[b] * (2 * BLOCK - f) + blocks[n] * f) / (2 * BLOCK));
    }
}

/* ---- row kernels --------------------------------------------------------- */

/* Limited 3x3 blur (stronger where the temporal filter is weak), then
 * recursive temporal blend: hist += (input - hist) * weight. */
static void denoise_row(int16_t *restrict hist, const uint8_t *restrict up,
                        const uint8_t *restrict mid, const uint8_t *restrict down,
                        const int16_t *restrict weight, int n, int step, int limit)
{
    int16_t lim = (int16_t)(limit);
    for (int x = step; x < n - step; x++) {
        int16_t blur = (int16_t)(up[x - step] + 2 * up[x] + up[x + step]
                     + 2 * mid[x - step] + 4 * mid[x] + 2 * mid[x + step]
                     + down[x - step] + 2 * down[x] + down[x + step]);
        int16_t cur = (int16_t)(mid[x] << FRAC);
        int16_t d = (int16_t)((blur << (FRAC - 4)) - cur);
        d = d > lim ? lim : d;
        d = d < -lim ? (int16_t)-lim : d;
        int16_t w = weight[x];
        int16_t in = (int16_t)(cur + ((d * w) >> 15));
        int16_t e = (int16_t)(in - hist[x]);
        hist[x] = (int16_t)(hist[x] + ((e * w + (1 << 14)) >> 15));
    }
    for (int k = 0; k < 2 * step; k++) { /* borders: temporal only */
        int x = k < step ? k : n - 1 - (k - step);
        int e = (mid[x] << FRAC) - hist[x];
        hist[x] = (int16_t)(hist[x] + ((e * weight[x] + (1 << 14)) >> 15));
    }
}

static void load_row(int16_t *restrict hist, const uint8_t *restrict src, int n)
{
    for (int x = 0; x < n; x++) hist[x] = (int16_t)(src[x] << FRAC);
}

/* Sharpen luma, colour-correct chroma, pack YUYV. */
static void finish_row(uint8_t *restrict out, const uint8_t *restrict up,
                       const uint8_t *restrict mid, const uint8_t *restrict down,
                       const int16_t *restrict u, const int16_t *restrict v,
                       const int16_t *restrict skin, const look_params *p)
{
    uint8_t y[AWC_W], cu[AWC_CW], cv[AWC_CW];
    int16_t amount = (int16_t)p->sharpen, core = (int16_t)p->core;
    y[0] = mid[0];
    y[AWC_W - 1] = mid[AWC_W - 1];
    for (int x = 1; x < AWC_W - 1; x++) {
        int16_t blur = (int16_t)(up[x - 1] + 2 * up[x] + up[x + 1]
                     + 2 * mid[x - 1] + 4 * mid[x] + 2 * mid[x + 1]
                     + down[x - 1] + 2 * down[x] + down[x + 1] + 8);
        int16_t d = (int16_t)(mid[x] - (blur >> 4));
        int16_t a = (int16_t)(d < 0 ? -d : d);
        a = (int16_t)(a - core);
        a = a < 0 ? 0 : a;
        a = a > 24 ? 24 : a; /* limits halos */
        a = (int16_t)((a * amount) >> 8);
        int16_t r = (int16_t)(mid[x] + (d < 0 ? -a : a));
        r = r < 16 ? 16 : r;
        y[x] = (uint8_t)(r > 235 ? 235 : r);
    }
    /* 224/255 converts full-range chroma to limited range. */
    int32_t gain = (int32_t)(p->saturation * 224.0f / 255.0f * 4096.0f + 0.5f);
    int32_t su = (int32_t)lrintf(p->shift_u * 16.0f), sv = (int32_t)lrintf(p->shift_v * 16.0f);
    for (int x = 0; x < AWC_CW; x++) {
        int32_t w = skin[x];
        int32_t a = ((u[x] - (128 << FRAC)) * gain >> 12) + (su * w >> 5) + (128 << FRAC) + 64;
        int32_t b = ((v[x] - (128 << FRAC)) * gain >> 12) + (sv * w >> 5) + (128 << FRAC) + 64;
        a >>= FRAC;
        b >>= FRAC;
        a = a < 16 ? 16 : a > 240 ? 240 : a;
        b = b < 16 ? 16 : b > 240 ? 240 : b;
        cu[x] = (uint8_t)a;
        cv[x] = (uint8_t)b;
    }
    for (int x = 0; x < AWC_CW; x++) {
        out[4 * x] = y[2 * x];
        out[4 * x + 1] = cu[x];
        out[4 * x + 2] = y[2 * x + 1];
        out[4 * x + 3] = cv[x];
    }
}

/* ---- statistics ------------------------------------------------------------ */

static float measure_stats(awc_state *s, awc_stats *st)
{
    float rows[STAT_H], centre = 0, linear = 0, res = 0, change = 0;
    int n = 0;
    for (int y = 0; y < STAT_H; y++) {
        const int16_t *h = s->hist_y[y * AWC_H / STAT_H];
        int sum = 0;
        for (int x = 0; x < STAT_W; x++) {
            int v = h[x * AWC_W / STAT_W] >> FRAC;
            sum += s->ref[v];
            if (y >= STAT_H * 19 / 100 && y < STAT_H * 81 / 100
                && x >= STAT_W / 4 && x < STAT_W * 3 / 4) {
                centre += s->ref[v];
                linear += v;
                n++;
            }
        }
        rows[y] = (float)sum / STAT_W;
    }
    for (int y = 2; y < STAT_H - 2; y++) {
        float t = rows[y] - (rows[y - 2] + rows[y - 1] + rows[y] + rows[y + 1] + rows[y + 2]) / 5.0f;
        res += t * t;
    }
    for (int y = 0; y < STAT_H; y++) change += fabsf(rows[y] - s->rows[y]);
    st->luma = centre / n;
    st->banding = sqrtf(res / (STAT_H - 4));
    st->motion = s->have_rows ? change / STAT_H : 0.0f;
    float noise = 0;
    for (int b = 0; b < BINS; b++) noise += s->noise[b];
    st->noise = noise / BINS;
    memcpy(s->rows, rows, sizeof rows);
    s->have_rows = 1;
    return linear / n / 255.0f;
}

/* ---- frame ------------------------------------------------------------------- */

void awc_process(awc_state *s, const awc_image *in, uint8_t *yuyv, awc_stats *stats)
{
    const look_params *p = &LOOKS[s->look];
    int vs = in->chroma_vshift, ch = AWC_H >> vs;
#define YROW(r) (in->y + (size_t)clampi((r), AWC_H) * in->y_stride)
#define CROW(pl, r) (in->pl + (size_t)clampi((r), ch) * in->c_stride)

    if (!s->have_history || s->look == AWC_OFF) {
        for (int y = 0; y < AWC_H; y++) {
            load_row(s->hist_y[y], YROW(y), AWC_W);
            load_row(s->hist_u[y], CROW(u, y >> vs), AWC_CW);
            load_row(s->hist_v[y], CROW(v, y >> vs), AWC_CW);
        }
        s->have_history = 1;
    } else {
        measure_blocks(s, in);
        float noise = 0;
        for (int b = 0; b < BINS; b++) noise = maxf(noise, s->noise[b]);
        int limit_y = (int)(noise * 2.0f * (1 << FRAC));
        int limit_c = (int)(noise * 3.0f * (1 << FRAC));
        int top = -1;
        int16_t wy[AWC_W], wc[AWC_CW];
        for (int y = 0; y < AWC_H; y++) {
            int q = 2 * y + 1 - BLOCK;
            int b = q < 0 ? 0 : q / (2 * BLOCK), f = q < 0 ? 0 : q % (2 * BLOCK);
            if (b != top) {
                expand_weights(s->weight[b], s->weight_row[0]);
                expand_weights(s->weight[b + 1 < BH ? b + 1 : b], s->weight_row[1]);
                top = b;
            }
            const int16_t *w0 = s->weight_row[0], *w1 = s->weight_row[1];
            for (int x = 0; x < AWC_W; x++)
                wy[x] = (int16_t)(w0[x] + (((w1[x] - w0[x]) * f) >> 4));
            for (int x = 0; x < AWC_CW; x++) wc[x] = wy[2 * x];
            denoise_row(s->hist_y[y], YROW(y - 1), YROW(y), YROW(y + 1), wy, AWC_W, 1, limit_y);
            int c = y >> vs;
            denoise_row(s->hist_u[y], CROW(u, c - 2), CROW(u, c), CROW(u, c + 2), wc, AWC_CW, 2, limit_c);
            denoise_row(s->hist_v[y], CROW(v, c - 2), CROW(v, c), CROW(v, c + 2), wc, AWC_CW, 2, limit_c);
        }
    }

    float mean = measure_stats(s, stats);
    float want = awc_lift_for((mean - p->black) / (1.0f - p->black), p->target, p->max_lift);
    /* Slow change prevents visible brightness pumping. */
    s->lift = s->lift < 0.0f ? want : s->lift + (want - s->lift) * 0.05f;
    if (s->look_dirty || fabsf(s->lift - s->built_lift) > 0.004f) build_tone(s);
    stats->lift = s->lift;

    for (int y = 0; y < AWC_H; y++)
        for (int x = 0; x < AWC_W; x++)
            s->luma[y][x] = s->tone[s->hist_y[y][x] >> TONE_SHIFT];
    for (int y = 0; y < AWC_H; y++) {
        int16_t skin[AWC_CW];
        for (int x = 0; x < AWC_CW; x++) skin[x] = s->skin[s->luma[y][2 * x]];
        finish_row(yuyv + (size_t)y * AWC_W * 2, s->luma[clampi(y - 1, AWC_H)], s->luma[y],
                   s->luma[clampi(y + 1, AWC_H)], s->hist_u[y], s->hist_v[y], skin, p);
    }
#undef YROW
#undef CROW
}
```

- [ ] **Step 7: Tulis `native/awc_jpeg.h`**

```c
/* MJPEG frame -> planar YUV using libjpeg-turbo. */
#ifndef AWC_JPEG_H
#define AWC_JPEG_H

#include "awc_dsp.h"

typedef struct awc_jpeg awc_jpeg;

awc_jpeg *awc_jpeg_create(void);
void awc_jpeg_destroy(awc_jpeg *j);
/* Returns 0 and fills *out (valid until the next call), or -1 for a damaged
 * or unsupported frame, which the caller must skip. */
int awc_jpeg_decode(awc_jpeg *j, const uint8_t *data, size_t size, awc_image *out);

#endif
```

- [ ] **Step 8: Tulis `native/awc_jpeg.c`**

```c
#include "awc_jpeg.h"

#include <stdlib.h>
#include <turbojpeg.h>

struct awc_jpeg {
    tjhandle tj;
    uint8_t y[AWC_W * AWC_H], u[AWC_CW * AWC_H], v[AWC_CW * AWC_H];
};

awc_jpeg *awc_jpeg_create(void)
{
    awc_jpeg *j = calloc(1, sizeof *j);
    if (j && !(j->tj = tjInitDecompress())) {
        free(j);
        return NULL;
    }
    return j;
}

void awc_jpeg_destroy(awc_jpeg *j)
{
    if (!j) return;
    tjDestroy(j->tj);
    free(j);
}

/* A frame cut short on the USB bus has no end marker. */
static int is_complete(const uint8_t *d, size_t n)
{
    while (n > 4 && d[n - 1] == 0) n--; /* cameras may pad with zeros */
    return n > 4 && d[0] == 0xFF && d[1] == 0xD8 && d[n - 2] == 0xFF && d[n - 1] == 0xD9;
}

int awc_jpeg_decode(awc_jpeg *j, const uint8_t *data, size_t size, awc_image *out)
{
    int w, h, sub, cs;
    if (!is_complete(data, size)) return -1;
    if (tjDecompressHeader3(j->tj, data, (unsigned long)size, &w, &h, &sub, &cs) != 0) return -1;
    if (w != AWC_W || h != AWC_H || (sub != TJSAMP_422 && sub != TJSAMP_420)) return -1;
    unsigned char *planes[3] = {j->y, j->u, j->v};
    int strides[3] = {AWC_W, AWC_CW, AWC_CW};
    if (tjDecompressToYUVPlanes(j->tj, data, (unsigned long)size, planes, w, strides, h, 0) != 0
        && tjGetErrorCode(j->tj) != TJERR_WARNING)
        return -1;
    *out = (awc_image){j->y, j->u, j->v, AWC_W, AWC_CW, sub == TJSAMP_420};
    return 0;
}
```

- [ ] **Step 9: Buat header V4L2**

Makefile mencantumkan `awc_v4l2.h` sebagai dependensi, jadi file ini dibuat sekarang. Tulis `native/awc_v4l2.h`:

```c
/* V4L2 camera capture and loopback output. */
#ifndef AWC_V4L2_H
#define AWC_V4L2_H

#include <stddef.h>
#include <stdint.h>

#define AWC_BUFFERS 4

typedef struct {
    int fd; /* -1 when closed */
    int count;
    struct { void *data; size_t size; } buf[AWC_BUFFERS];
} awc_camera;

/* All return 0 on success, -1 with errno set on failure. */
int awc_camera_open(awc_camera *c, const char *path);
void awc_camera_close(awc_camera *c);
/* Newest waiting frame. Returns 1 = frame, 0 = none ready, -1 = device error.
 * Give the frame back with awc_camera_release(). */
int awc_camera_frame(awc_camera *c, const uint8_t **data, size_t *size, int *index);
int awc_camera_release(awc_camera *c, int index);

/* Returns fd or -1. A path that is not a device is written as a plain file (tests). */
int awc_output_open(const char *path);
int awc_output_write(int fd, const uint8_t *frame, size_t size);

#endif
```

- [ ] **Step 10: Jalankan test, pastikan lolos**

```bash
make -C native test
```

Hasil yang diharapkan: tidak ada `warning`, dan baris terakhir dari program test adalah `OK`.

- [ ] **Step 11: Jalankan dengan sanitizer**

```bash
make -C native sanitize
```

Hasil yang diharapkan: `OK`, tanpa teks `ERROR: AddressSanitizer` atau `runtime error`. Kalau muncul, berhenti dan laporkan; jangan lanjut ke task berikutnya.

- [ ] **Step 12: Commit**

```bash
git add native
git commit -m "feat(native): add denoise and tone pipeline"
```

---

## Task 2: Proses engine

**Files:**
- Create: `native/awc_v4l2.c`, `native/awc_engine.c`, `native/tests/fake_v4l2.c`
- Modify: `.gitignore`

- [ ] **Step 1: Pastikan engine belum bisa di-build**

```bash
make -C native all
```

Hasil yang diharapkan: GAGAL dengan `No rule to make target 'awc_engine.c'`.

- [ ] **Step 2: Tulis `native/awc_v4l2.c`**

```c
#include "awc_v4l2.h"
#include "awc_dsp.h"

#include <errno.h>
#include <fcntl.h>
#include <linux/videodev2.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

static int xioctl(int fd, unsigned long req, void *arg)
{
    int r;
    do r = ioctl(fd, req, arg); while (r < 0 && errno == EINTR);
    return r;
}

static int queue_buffer(awc_camera *c, int index)
{
    struct v4l2_buffer b = {.type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP,
                            .index = (unsigned)index};
    return xioctl(c->fd, VIDIOC_QBUF, &b);
}

int awc_camera_open(awc_camera *c, const char *path)
{
    memset(c, 0, sizeof *c);
    c->fd = open(path, O_RDWR | O_NONBLOCK | O_CLOEXEC);
    if (c->fd < 0) return -1;

    struct v4l2_format f = {.type = V4L2_BUF_TYPE_VIDEO_CAPTURE};
    f.fmt.pix.width = AWC_W;
    f.fmt.pix.height = AWC_H;
    f.fmt.pix.pixelformat = V4L2_PIX_FMT_MJPEG;
    f.fmt.pix.field = V4L2_FIELD_NONE;
    if (xioctl(c->fd, VIDIOC_S_FMT, &f) < 0) goto fail;
    if (f.fmt.pix.pixelformat != V4L2_PIX_FMT_MJPEG || f.fmt.pix.width != AWC_W
        || f.fmt.pix.height != AWC_H) {
        errno = EINVAL;
        goto fail;
    }
    /* Ask for 30 fps; manual exposure then sets the real 25 or 15 fps. */
    struct v4l2_streamparm p = {.type = V4L2_BUF_TYPE_VIDEO_CAPTURE};
    p.parm.capture.timeperframe.numerator = 1;
    p.parm.capture.timeperframe.denominator = 30;
    if (xioctl(c->fd, VIDIOC_S_PARM, &p) < 0 && errno != ENOTTY) goto fail;

    struct v4l2_requestbuffers r = {.count = AWC_BUFFERS, .type = V4L2_BUF_TYPE_VIDEO_CAPTURE,
                                    .memory = V4L2_MEMORY_MMAP};
    if (xioctl(c->fd, VIDIOC_REQBUFS, &r) < 0) goto fail;
    if (r.count < 2) {
        errno = ENOMEM;
        goto fail;
    }
    int n = r.count < AWC_BUFFERS ? (int)r.count : AWC_BUFFERS;
    for (int i = 0; i < n; i++) {
        struct v4l2_buffer b = {.type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP,
                                .index = (unsigned)i};
        if (xioctl(c->fd, VIDIOC_QUERYBUF, &b) < 0) goto fail;
        void *m = mmap(NULL, b.length, PROT_READ | PROT_WRITE, MAP_SHARED, c->fd, b.m.offset);
        if (m == MAP_FAILED) goto fail;
        c->buf[i].data = m;
        c->buf[i].size = b.length;
        c->count = i + 1;
        if (queue_buffer(c, i) < 0) goto fail;
    }
    int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    if (xioctl(c->fd, VIDIOC_STREAMON, &type) < 0) goto fail;
    return 0;
fail:;
    int saved = errno;
    awc_camera_close(c);
    errno = saved;
    return -1;
}

void awc_camera_close(awc_camera *c)
{
    if (c->fd < 0) return;
    int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    xioctl(c->fd, VIDIOC_STREAMOFF, &type);
    for (int i = 0; i < c->count; i++) munmap(c->buf[i].data, c->buf[i].size);
    close(c->fd);
    c->fd = -1;
    c->count = 0;
}

int awc_camera_frame(awc_camera *c, const uint8_t **data, size_t *size, int *index)
{
    int have = 0;
    for (;;) {
        struct v4l2_buffer b = {.type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP};
        if (xioctl(c->fd, VIDIOC_DQBUF, &b) < 0) {
            if (errno == EAGAIN) return have;
            return -1;
        }
        if (b.index >= (unsigned)c->count) {
            errno = EIO;
            return -1;
        }
        if ((b.flags & V4L2_BUF_FLAG_ERROR) || b.bytesused > c->buf[b.index].size) {
            if (queue_buffer(c, (int)b.index) < 0) return -1;
            continue;
        }
        /* Drop the older frame when we are late, so delay never builds up. */
        if (have && queue_buffer(c, *index) < 0) return -1;
        *data = c->buf[b.index].data;
        *size = b.bytesused;
        *index = (int)b.index;
        have = 1;
    }
}

int awc_camera_release(awc_camera *c, int index) { return queue_buffer(c, index); }

int awc_output_open(const char *path)
{
    int fd = open(path, O_RDWR | O_CLOEXEC);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) == 0 && !S_ISCHR(st.st_mode)) return fd;
    struct v4l2_format f = {.type = V4L2_BUF_TYPE_VIDEO_OUTPUT};
    f.fmt.pix.width = AWC_W;
    f.fmt.pix.height = AWC_H;
    f.fmt.pix.pixelformat = V4L2_PIX_FMT_YUYV;
    f.fmt.pix.field = V4L2_FIELD_NONE;
    f.fmt.pix.bytesperline = AWC_W * 2;
    f.fmt.pix.sizeimage = AWC_FRAME_BYTES;
    f.fmt.pix.colorspace = V4L2_COLORSPACE_SRGB;
    f.fmt.pix.ycbcr_enc = V4L2_YCBCR_ENC_601;
    f.fmt.pix.quantization = V4L2_QUANTIZATION_LIM_RANGE;
    if (xioctl(fd, VIDIOC_S_FMT, &f) < 0 || f.fmt.pix.pixelformat != V4L2_PIX_FMT_YUYV
        || f.fmt.pix.width != AWC_W || f.fmt.pix.height != AWC_H) {
        close(fd);
        errno = EINVAL;
        return -1;
    }
    return fd;
}

int awc_output_write(int fd, const uint8_t *frame, size_t size)
{
    while (size) {
        ssize_t n = write(fd, frame, size);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        frame += n;
        size -= (size_t)n;
    }
    return 0;
}
```

- [ ] **Step 3: Tulis `native/awc_engine.c`**

```c
/* Camera engine process.
 *
 *   awc-engine info                     print build info
 *   awc-engine filter bright|dim|off    MJPEG on stdin -> YUYV on stdout (tests, tuning)
 *   awc-engine serve LOOPBACK SLATE     long-running; controlled by lines on stdin
 *
 * serve commands: "open DEVICE LOOK", "look LOOK", "close", "quit"
 * serve replies : "ready", "opened", "closed", "error TEXT",
 *                 "stat TIME LUMA BANDING MOTION NOISE LIFT" (one per frame)
 * End of stdin means the Python parent is gone: exit. */
#include "awc_dsp.h"
#include "awc_jpeg.h"
#include "awc_v4l2.h"

#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define SLATE_MS 200        /* idle picture at 5 fps */
#define NO_FRAME_SECONDS 5.0

static volatile sig_atomic_t stopping;

static void on_signal(int sig) { (void)sig; stopping = 1; }

static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t); /* same clock as Python time.monotonic() */
    return t.tv_sec + t.tv_nsec / 1e9;
}

static int parse_look(const char *s, awc_look *look)
{
    if (!strcmp(s, "bright")) *look = AWC_BRIGHT;
    else if (!strcmp(s, "dim")) *look = AWC_DIM;
    else if (!strcmp(s, "off")) *look = AWC_OFF;
    else return -1;
    return 0;
}

typedef struct {
    awc_state *dsp;
    awc_jpeg *jpeg;
    awc_camera cam;
    int out;
    uint8_t *slate, *frame;
    double last_frame;
    int quit;
} engine;

static void stop_camera(engine *e, const char *reply)
{
    awc_camera_close(&e->cam);
    printf("%s\n", reply);
}

static void run_command(engine *e, char *line)
{
    char *save = NULL, *cmd = strtok_r(line, " ", &save);
    char *a = strtok_r(NULL, " ", &save), *b = strtok_r(NULL, " ", &save);
    awc_look look;
    if (!cmd) return;
    if (!strcmp(cmd, "open") && a && b && parse_look(b, &look) == 0) {
        awc_camera_close(&e->cam);
        if (awc_camera_open(&e->cam, a) < 0) {
            printf("error buka kamera %s: %s\n", a, strerror(errno));
            return;
        }
        awc_reset(e->dsp);
        awc_set_look(e->dsp, look);
        e->last_frame = now();
        printf("opened\n");
    } else if (!strcmp(cmd, "look") && a && parse_look(a, &look) == 0) {
        awc_set_look(e->dsp, look);
    } else if (!strcmp(cmd, "close")) {
        stop_camera(e, "closed");
    } else if (!strcmp(cmd, "quit")) {
        e->quit = 1;
    } else {
        printf("error perintah tidak dikenal: %s\n", cmd);
    }
}

/* Returns 0, or -1 when the loopback device failed. */
static int handle_frame(engine *e)
{
    const uint8_t *data;
    size_t size;
    int index;
    int r = awc_camera_frame(&e->cam, &data, &size, &index);
    if (r == 0) return 0;
    if (r < 0) {
        char text[128];
        snprintf(text, sizeof text, "error baca kamera: %s", strerror(errno));
        stop_camera(e, text);
        return 0;
    }
    awc_image img;
    int ok = awc_jpeg_decode(e->jpeg, data, size, &img) == 0;
    if (awc_camera_release(&e->cam, index) < 0) {
        stop_camera(e, "error buffer kamera gagal");
        return 0;
    }
    if (!ok) return 0;
    awc_stats st;
    awc_process(e->dsp, &img, e->frame, &st);
    if (awc_output_write(e->out, e->frame, AWC_FRAME_BYTES) < 0) return -1;
    e->last_frame = now();
    printf("stat %.4f %.2f %.3f %.3f %.2f %.3f\n", e->last_frame, st.luma, st.banding,
           st.motion, st.noise, st.lift);
    return 0;
}

static int serve(const char *loopback, const char *slate_path)
{
    engine e = {.cam = {.fd = -1}, .out = -1};
    char line[512];
    size_t used = 0;
    int code = 1;

    e.dsp = awc_create();
    e.jpeg = awc_jpeg_create();
    e.slate = malloc(AWC_FRAME_BYTES);
    e.frame = malloc(AWC_FRAME_BYTES);
    FILE *f = fopen(slate_path, "rb");
    if (!e.dsp || !e.jpeg || !e.slate || !e.frame || !f
        || fread(e.slate, 1, AWC_FRAME_BYTES, f) != AWC_FRAME_BYTES) {
        printf("error slate atau memori tidak tersedia\n");
        goto done;
    }
    e.out = awc_output_open(loopback);
    if (e.out < 0 || awc_output_write(e.out, e.slate, AWC_FRAME_BYTES) < 0) {
        printf("error loopback %s: %s\n", loopback, strerror(errno));
        goto done;
    }
    printf("ready\n");

    double last_output = now();
    while (!stopping && !e.quit) {
        struct pollfd p[2] = {{.fd = STDIN_FILENO, .events = POLLIN},
                              {.fd = e.cam.fd, .events = POLLIN}}; /* fd -1 is ignored */
        if (poll(p, 2, SLATE_MS) < 0 && errno != EINTR) goto done;

        if (p[0].revents) {
            ssize_t n = read(STDIN_FILENO, line + used, sizeof line - 1 - used);
            if (n == 0 || (n < 0 && errno != EINTR && errno != EAGAIN)) break;
            if (n > 0) used += (size_t)n;
            char *start = line, *end;
            line[used] = 0;
            while ((end = strchr(start, '\n'))) {
                *end = 0;
                run_command(&e, start);
                start = end + 1;
            }
            used = strlen(start);
            memmove(line, start, used + 1);
            if (used == sizeof line - 1) used = 0; /* overlong garbage */
            continue; /* camera fd may have changed; poll again */
        }
        double before = e.last_frame;
        if (e.cam.fd >= 0 && p[1].revents && handle_frame(&e) < 0) {
            printf("error tulis loopback: %s\n", strerror(errno));
            goto done;
        }
        double t = now();
        if (e.last_frame != before) last_output = t;
        if (e.cam.fd >= 0 && t - e.last_frame > NO_FRAME_SECONDS)
            stop_camera(&e, "error kamera tidak mengirim frame");
        if (t - last_output >= SLATE_MS / 1000.0 - 0.01
            && (e.cam.fd < 0 || t - e.last_frame > 1.0)) {
            if (awc_output_write(e.out, e.slate, AWC_FRAME_BYTES) < 0) {
                printf("error tulis loopback: %s\n", strerror(errno));
                goto done;
            }
            last_output = t;
        }
    }
    code = 0;
done:
    if (f) fclose(f);
    awc_camera_close(&e.cam);
    if (e.out >= 0) close(e.out);
    awc_jpeg_destroy(e.jpeg);
    awc_destroy(e.dsp);
    free(e.slate);
    free(e.frame);
    return code;
}

static int filter(awc_look look)
{
    size_t cap = 1 << 20, used = 0;
    uint8_t *in = malloc(cap), *out = malloc(AWC_FRAME_BYTES);
    awc_state *dsp = awc_create();
    awc_jpeg *jpeg = awc_jpeg_create();
    double decode = 0, process = 0;
    int frames = 0, bad = 0, c, prev = 0;
    awc_stats st = {0};
    if (!in || !out || !dsp || !jpeg) return 1;
    awc_set_look(dsp, look);
    while ((c = getchar()) != EOF) {
        if (used == cap) {
            uint8_t *bigger = realloc(in, cap *= 2);
            if (!bigger) return 1;
            in = bigger;
        }
        if (used == 0 && c != 0xFF) continue; /* padding between frames */
        in[used++] = (uint8_t)c;
        if (prev == 0xFF && c == 0xD9) { /* end of one JPEG */
            awc_image img;
            double t0 = now();
            int ok = awc_jpeg_decode(jpeg, in, used, &img) == 0;
            double t1 = now();
            used = 0;
            prev = 0;
            if (!ok) { bad++; continue; }
            awc_process(dsp, &img, out, &st);
            decode += t1 - t0;
            process += now() - t1;
            frames++;
            if (fwrite(out, 1, AWC_FRAME_BYTES, stdout) != AWC_FRAME_BYTES) return 1;
            continue;
        }
        prev = c;
    }
    fprintf(stderr, "frames=%d bad=%d decode_ms=%.2f process_ms=%.2f luma=%.1f banding=%.2f "
            "noise=%.2f lift=%.2f\n", frames, bad, frames ? decode * 1e3 / frames : 0.0,
            frames ? process * 1e3 / frames : 0.0, st.luma, st.banding, st.noise, st.lift);
    awc_destroy(dsp);
    awc_jpeg_destroy(jpeg);
    free(in);
    free(out);
    return frames ? 0 : 1;
}

int main(int argc, char **argv)
{
    awc_look look;
    if (argc == 2 && !strcmp(argv[1], "info")) {
#ifdef __AVX2__
        puts("awc-engine simd=avx2");
#else
        puts("awc-engine simd=baseline");
#endif
        return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "filter") && parse_look(argv[2], &look) == 0)
        return filter(look);
    if (argc == 4 && !strcmp(argv[1], "serve")) {
        struct sigaction sa = {.sa_handler = on_signal};
        sigaction(SIGTERM, &sa, NULL);
        sigaction(SIGINT, &sa, NULL);
        setvbuf(stdout, NULL, _IOLBF, 0);
        return serve(argv[2], argv[3]);
    }
    fprintf(stderr, "usage: awc-engine info | filter bright|dim|off | serve LOOPBACK SLATE\n");
    return 2;
}
```

- [ ] **Step 4: Tulis kamera palsu `native/tests/fake_v4l2.c`**

```c
/* LD_PRELOAD stand-in for a camera: open("/dev/fakecam") streams the JPEG named
 * by FAKE_JPEG at 25 fps. After FAKE_FRAMES frames it reports ENODEV (unplugged). */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/videodev2.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/timerfd.h>
#include <unistd.h>

#define SLOT (1u << 20)
static int cam = -1, queued[4], next_slot, sent, limit;
static unsigned char *mem;
static size_t jpeg_size;

int open(const char *path, int flags, ...)
{
    static int (*real)(const char *, int, ...);
    if (!real) real = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open");
    va_list ap;
    va_start(ap, flags);
    int mode = flags & O_CREAT ? va_arg(ap, int) : 0;
    va_end(ap);
    if (strcmp(path, "/dev/fakecam")) return real(path, flags, mode);
    if (!mem) mem = calloc(4, SLOT);
    int f = real(getenv("FAKE_JPEG"), O_RDONLY);
    jpeg_size = (size_t)read(f, mem, SLOT);
    close(f);
    for (int i = 1; i < 4; i++) memcpy(mem + i * SLOT, mem, jpeg_size);
    limit = getenv("FAKE_FRAMES") ? atoi(getenv("FAKE_FRAMES")) : 1 << 30;
    sent = next_slot = 0;
    memset(queued, 0, sizeof queued);
    return cam = timerfd_create(CLOCK_MONOTONIC, TFD_NONBLOCK);
}

#ifdef __GLIBC__
int ioctl(int fd, unsigned long req, ...)
#else
int ioctl(int fd, int req, ...)
#endif
{
    va_list ap;
    va_start(ap, req);
    void *arg = va_arg(ap, void *);
    va_end(ap);
    if (fd != cam) { errno = ENOTTY; return -1; }
    struct v4l2_buffer *b = arg;
    switch ((unsigned)req) {
    case VIDIOC_S_FMT: case VIDIOC_S_PARM: case VIDIOC_STREAMOFF: return 0;
    case VIDIOC_REQBUFS: ((struct v4l2_requestbuffers *)arg)->count = 4; return 0;
    case VIDIOC_QUERYBUF: b->length = SLOT; b->m.offset = b->index * SLOT; return 0;
    case VIDIOC_QBUF: queued[b->index] = 1; return 0;
    case VIDIOC_STREAMON: {
        struct itimerspec t = {{0, 40000000}, {0, 40000000}};
        return timerfd_settime(cam, 0, &t, NULL);
    }
    case VIDIOC_DQBUF: {
        unsigned long long ticks;
        if (sent >= limit) { errno = ENODEV; return -1; }
        if (read(cam, &ticks, 8) != 8) { errno = EAGAIN; return -1; }
        if (!queued[next_slot]) { fprintf(stderr, "buffer leaked\n"); abort(); }
        queued[next_slot] = 0;
        b->index = (unsigned)next_slot;
        b->bytesused = (unsigned)jpeg_size;
        next_slot = (next_slot + 1) % 4;
        sent++;
        return 0;
    }
    }
    errno = ENOTTY;
    return -1;
}

void *mmap(void *a, size_t n, int prot, int flags, int fd, off_t off)
{
    static void *(*real)(void *, size_t, int, int, int, off_t);
    if (fd >= 0 && fd == cam) return mem + off;
    if (!real) real = (void *(*)(void *, size_t, int, int, int, off_t))dlsym(RTLD_NEXT, "mmap");
    return real(a, n, prot, flags, fd, off);
}

int munmap(void *a, size_t n)
{
    static int (*real)(void *, size_t);
    if (mem && (unsigned char *)a >= mem && (unsigned char *)a < mem + 4 * SLOT) return 0;
    if (!real) real = (int (*)(void *, size_t))dlsym(RTLD_NEXT, "munmap");
    return real(a, n);
}
```

- [ ] **Step 5: Ubah `.gitignore`**

**1. CARI:**

```text
*.log
tests/__pycache__/
```

**GANTI dengan:**

```text
*.log
native/awc-engine
native/test-dsp
native/*.so
tests/__pycache__/
```

- [ ] **Step 6: Build dan periksa AVX2**

```bash
make -C native all ./fake_v4l2.so
native/awc-engine info
```

Hasil yang diharapkan: tanpa `warning`, lalu `awc-engine simd=avx2`. Hasil `simd=baseline` di i5-12600H berarti `-march=native` tidak terpakai; berhenti dan laporkan.

- [ ] **Step 7: Uji filter dengan video sintetis**

```bash
ffmpeg -v error -f lavfi -i testsrc2=s=1280x720:r=15:d=3 -pix_fmt yuvj422p -c:v mjpeg -q:v 4 -f mjpeg - | native/awc-engine filter dim > /dev/null
```

Hasil yang diharapkan: satu baris yang diawali `frames=45 bad=0`. Jumlah `decode_ms` dan `process_ms` harus di bawah 20.

- [ ] **Step 8: Commit**

```bash
git add native .gitignore
git status --short
git commit -m "feat(native): add camera engine process"
```

`git status` tidak boleh menampilkan `awc-engine`, `test-dsp`, atau file `.so`.

---

## Task 3: Pembungkus Python

**Files:**
- Create: `native_engine.py`
- Test: `tests/test_native_engine.py`

- [ ] **Step 1: Tulis test `tests/test_native_engine.py`**

```python
#!/usr/bin/env python3
"""End-to-end checks for the native engine using a fake V4L2 camera (no hardware)."""
import os
import queue
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import advan_workplus_backend as backend  # noqa: E402
import native_engine  # noqa: E402

NATIVE = ROOT / "native"
ENGINE = NATIVE / "awc-engine"
FAKE = NATIVE / "fake_v4l2.so"


def wait_for(condition, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


class FindEngineTests(unittest.TestCase):
    def test_environment_can_force_ffmpeg(self):
        with patch.dict(os.environ, {"ADVPW_CAMERA_ENGINE": "ffmpeg"}):
            self.assertIsNone(native_engine.find_engine())

    def test_missing_binary_means_ffmpeg(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(native_engine, "HERE", Path(temp)):
            self.assertIsNone(native_engine.find_engine())

    def test_every_mode_has_a_look(self):
        self.assertEqual(set(native_engine.LOOKS), set(backend.TARGET_FPS))


@unittest.skipUnless(ENGINE.exists() and FAKE.exists(),
                     "jalankan: make -C native all ./fake_v4l2.so")
class EngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        jpeg = self.dir / "frame.jpg"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=0x646464:s=1280x720",
             "-frames:v", "1", "-pix_fmt", "yuvj422p", "-c:v", "mjpeg", str(jpeg)], check=True)
        self.slate = self.dir / "slate"
        self.slate.write_bytes(backend.idle_slate())
        self.sink = self.dir / "sink"
        self.sink.touch()
        self.env = {"LD_PRELOAD": str(FAKE), "FAKE_JPEG": str(jpeg)}

    def start(self, **env):
        with patch.dict(os.environ, {**self.env, **env}):
            engine = native_engine.NativeEngine(ENGINE, str(self.sink), self.slate, queue.Queue())
        self.addCleanup(lambda: engine.proc.poll() is None and engine.stop())
        return engine

    def test_idle_sends_slate_slowly(self):
        engine = self.start()
        time.sleep(1.0)
        engine.stop()
        frames = self.sink.stat().st_size / backend.FRAME_SIZE
        self.assertTrue(4 <= frames <= 7, frames)
        self.assertEqual(engine.proc.returncode, 0)

    def test_open_streams_frames_and_stats_then_close_stops_them(self):
        engine = self.start()
        engine.open("/dev/fakecam", "hd25")
        time.sleep(1.5)
        engine.close()
        time.sleep(0.3)
        count = engine.samples.qsize()
        self.assertTrue(28 <= count <= 40, count)  # 25 fps for 1.5 s
        ts, luma, banding, _motion = engine.samples.get()
        self.assertLess(abs(ts - time.monotonic()), 5)
        self.assertTrue(110 < luma < 140, luma)
        self.assertLess(banding, 0.5)
        time.sleep(0.3)
        self.assertEqual(engine.samples.qsize(), count - 1)
        self.assertIsNone(engine.take_error())

    def test_mode_change_keeps_streaming(self):
        engine = self.start()
        engine.open("/dev/fakecam", "hd25")
        self.assertTrue(wait_for(lambda: engine.samples.qsize() > 5))
        engine.set_mode("hd15")
        before = engine.samples.qsize()
        self.assertTrue(wait_for(lambda: engine.samples.qsize() > before + 5))

    def test_unplugged_camera_reports_error_and_engine_survives(self):
        engine = self.start(FAKE_FRAMES="5")
        engine.open("/dev/fakecam", "hd25")
        self.assertTrue(wait_for(lambda: engine._error))
        self.assertIn("baca kamera", engine.take_error())
        self.assertIsNone(engine.proc.poll())

    def test_missing_camera_reports_error(self):
        engine = self.start()
        engine.open("/dev/does-not-exist", "hd25")
        self.assertTrue(wait_for(lambda: engine._error))
        self.assertIn("buka kamera", engine.take_error())

    def test_bad_loopback_raises(self):
        with self.assertRaises(native_engine.EngineError):
            native_engine.NativeEngine(ENGINE, str(self.dir / "none"), self.slate, queue.Queue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
```

- [ ] **Step 2: Jalankan, pastikan gagal**

```bash
python3 -m unittest tests.test_native_engine
```

Hasil yang diharapkan: GAGAL dengan `ModuleNotFoundError: No module named 'native_engine'`.

- [ ] **Step 3: Tulis `native_engine.py`**

```python
"""Control the native camera engine (native/awc_engine.c) from Python."""
from __future__ import annotations

import os
import queue
import subprocess
import threading
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
START_TIMEOUT = 3.0
LOOKS = {"hd25": "bright", "hd24": "bright", "hd15": "dim", "hd16": "dim", "off": "off"}


class EngineError(RuntimeError):
    """Engine is missing or did not start."""


def find_engine() -> Optional[Path]:
    """Installed binary first, then a checkout build. None = use FFmpeg."""
    if os.environ.get("ADVPW_CAMERA_ENGINE") == "ffmpeg":
        return None
    for path in (HERE / "awc-engine", HERE / "native" / "awc-engine"):
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


class NativeEngine:
    """One long-running engine process that owns the loopback device.

    Per-frame statistics go to `samples` as (time, luma, banding, motion), the
    same tuple the FFmpeg path produces.
    """

    def __init__(self, binary: Path, device: str, slate: Path, samples: "queue.Queue"):
        self.samples = samples
        self.noise: Optional[float] = None
        self._error: Optional[str] = None
        self._started = False
        self._ready = threading.Event()  # set on "ready" and also when the process ends
        self.proc = subprocess.Popen(
            [str(binary), "serve", device, str(slate)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1,
        )
        self._reader = threading.Thread(target=self._read, daemon=True, name="awc-engine")
        self._reader.start()
        self._ready.wait(START_TIMEOUT)
        if not self._started:
            error = self._error or "tidak merespons"
            self.stop()
            raise EngineError(f"Engine native gagal mulai: {error}")

    def _read(self) -> None:
        for line in self.proc.stdout:
            kind, _, rest = line.strip().partition(" ")
            if kind == "stat":
                try:
                    ts, luma, banding, motion, noise, _lift = map(float, rest.split())
                except ValueError:
                    continue
                self.noise = noise
                self.samples.put((ts, luma, banding, motion))
            elif kind == "ready":
                self._started = True
                self._ready.set()
            elif kind == "error":
                self._error = rest
        self._ready.set()

    def _send(self, command: str) -> None:
        try:
            self.proc.stdin.write(command + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise EngineError(f"Engine native berhenti: {exc}") from exc

    def take_error(self) -> Optional[str]:
        """Return the last camera error once."""
        error, self._error = self._error, None
        return error

    def open(self, camera: str, mode: str) -> None:
        self._error = None
        self._send(f"open {camera} {LOOKS[mode]}")

    def set_mode(self, mode: str) -> None:
        self._send(f"look {LOOKS[mode]}")

    def close(self) -> None:
        self._send("close")

    def stop(self) -> None:
        try:
            self.proc.stdin.close()  # end of stdin = quit
        except OSError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self._reader.join(timeout=1)
        self.proc.stdout.close()
```

- [ ] **Step 4: Jalankan, pastikan lolos**

```bash
python3 -m unittest tests.test_native_engine
```

Hasil yang diharapkan: `Ran 9 tests` dan `OK`, **tanpa** `skipped`. Kalau ada yang dilewati, ulangi Task 2 Step 6. `ResourceWarning` boleh diabaikan.

- [ ] **Step 5: Commit**

```bash
git add native_engine.py tests/test_native_engine.py
git commit -m "feat(camera): add native engine wrapper"
```

---

## Task 4: Hubungkan ke backend

**Files:**
- Modify: `advan_workplus_backend.py`
- Test: `tests/test_native_engine.py`

Yang berubah: daemon memakai engine bila ada, slate fallback turun ke 5 fps, dan loop utama bangun 10 kali per detik, bukan sekitar 33. Yang **tidak** berubah: `ModeController`, `THRESHOLDS`, `FILTER`, `LOW_LIGHT_FILTER`, dan `run()` untuk sink uji.

- [ ] **Step 1: Tambah test sesi penuh**

Ubah `tests/test_native_engine.py`:

**1. CARI:**

```python
import tempfile
import time
```

**GANTI dengan:**

```python
import tempfile
import threading
import time
```

**2. CARI:**

```python
            native_engine.NativeEngine(ENGINE, str(self.dir / "none"), self.slate, queue.Queue())


if __name__ == "__main__":
```

**GANTI dengan:**

```python
            native_engine.NativeEngine(ENGINE, str(self.dir / "none"), self.slate, queue.Queue())

    def test_session_activate_deactivate_shutdown(self):
        """Whole daemon loop, with only the camera controls replaced."""
        cache = self.dir / "cache"
        controls = backend.camera_controls
        patches = [
            patch.object(backend, name, cache / Path(getattr(backend, name)).name)
            for name in ("STATE_FILE", "ACTION_FILE", "LOCK_FILE", "SLATE_FILE")
        ] + [
            patch.object(backend, "CACHE_DIR", cache),
            patch.object(controls, "HD_REQUEST_FILE", cache / "request"),
            patch.object(controls, "find_camera", return_value="/dev/fakecam"),
            patch.object(controls, "apply_profile", return_value=[]),
            patch.dict(os.environ, self.env),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        session = backend.HDSession(None, f"v4l2:{self.sink}", "25", None, 1.0)
        result = []
        thread = threading.Thread(target=lambda: result.append(session.run()))
        thread.start()

        def state(key):
            return (backend.read_state() or {}).get(key)

        try:
            self.assertTrue(wait_for(lambda: state("engine") == "native"))
            self.assertFalse(state("camera_active"))
            backend.send_action("activate")
            self.assertTrue(wait_for(lambda: (state("measured_fps") or 0) > 23))
            self.assertTrue(state("camera_active"))
            self.assertEqual(state("profile"), "hd25")
            backend.send_action("deactivate")
            self.assertTrue(wait_for(lambda: state("camera_active") is False))
        finally:
            backend.send_action("shutdown")
            thread.join(timeout=10)
        self.assertEqual(result, [0])
        self.assertIsNotNone(session.engine.proc.poll())


if __name__ == "__main__":
```

- [ ] **Step 2: Jalankan, pastikan gagal**

```bash
python3 -m unittest tests.test_native_engine.EngineTests.test_session_activate_deactivate_shutdown
```

Hasil yang diharapkan: GAGAL dengan `AttributeError` yang menyebut `SLATE_FILE`.

- [ ] **Step 3: Ubah `advan_workplus_backend.py`**

Terapkan semua pasangan berikut, dari atas ke bawah.

**1. CARI:**

```python
import camera_controls  # noqa: E402  (same directory)
```

**GANTI dengan:**

```python
import camera_controls  # noqa: E402  (same directory)
import native_engine  # noqa: E402
```

**2. CARI:**

```python
LOCK_FILE = CACHE_DIR / "hd.lock"
LOG_FILE = CACHE_DIR / "hd.log"
```

**GANTI dengan:**

```python
LOCK_FILE = CACHE_DIR / "hd.lock"
SLATE_FILE = CACHE_DIR / "slate.yuyv"
LOG_FILE = CACHE_DIR / "hd.log"
```

**3. CARI:**

```python
FRAME_SIZE = FRAME_W * FRAME_H * 2
```

**GANTI dengan:**

```python
FRAME_SIZE = FRAME_W * FRAME_H * 2
IDLE_FPS = 5  # still picture; more frames only waste CPU
```

**4. CARI:**

```python
        self.last_action_id = None
```

**GANTI dengan:**

```python
        self.last_action_id = None
        self.engine: Optional[native_engine.NativeEngine] = None
```

**5. CARI:**

```python
        self.mode_since = time.monotonic()
        self.log(f"mode -> {mode} ({MODE_LABELS[mode]}, exposure={profile.exposure_time})")
```

**GANTI dengan:**

```python
        self.mode_since = time.monotonic()
        if self.engine and self.active:
            self.engine.set_mode(mode)
        self.log(f"mode -> {mode} ({MODE_LABELS[mode]}, exposure={profile.exposure_time})")
```

**6. CARI:**

```python
            self.apply_mode(target)
            if filter_for_mode(target) != filter_for_mode(prev):
                self.restart_ffmpeg()
```

**GANTI dengan:**

```python
            self.apply_mode(target)
            if self.engine is None and filter_for_mode(target) != filter_for_mode(prev):
                self.restart_ffmpeg()
```

**7. CARI:**

```python
                "auto": self.policy == "auto",
            }
            _atomic_write_json(STATE_FILE, data)
```

**GANTI dengan:**

```python
                "auto": self.policy == "auto",
                "engine": "native" if self.engine else "ffmpeg",
                "noise": self.engine.noise if self.engine and self.active else None,
            }
            if self.last_error:
                data["error"] = self.last_error
            _atomic_write_json(STATE_FILE, data)
```

**8. CARI:**

```python
    def start_ffmpeg(self) -> None:
        cmd = (build_capture_cmd(self.camera, self.controller.current)
```

**GANTI dengan:**

```python
    def start_ffmpeg(self) -> None:
        if self.engine:
            self.engine.open(self.camera, self.controller.current)
            return
        cmd = (build_capture_cmd(self.camera, self.controller.current)
```

**9. CARI:**

```python
    def stop_ffmpeg(self) -> str:
        if not self.proc:
```

**GANTI dengan:**

```python
    def stop_ffmpeg(self) -> str:
        if self.engine:
            if self.engine.proc.poll() is None:
                self.engine.close()
            return ""
        if not self.proc:
```

**10. CARI:**

```python
                return
            next_idle += 1 / 30
            self.relay_stop.wait(max(0, next_idle - time.monotonic()))
```

**GANTI dengan:**

```python
                return
            next_idle += 1 / IDLE_FPS
            self.relay_stop.wait(max(0, next_idle - time.monotonic()))
```

**11. CARI:**

```python

    def run_persistent(self) -> int:
```

**GANTI dengan:**

```python

    def start_engine(self, device: str) -> bool:
        """Start the native engine; False means the FFmpeg path must be used."""
        binary = native_engine.find_engine()
        if binary is None:
            self.log("engine native tidak tersedia; memakai FFmpeg")
            return False
        try:
            SLATE_FILE.write_bytes(idle_slate())
            self.engine = native_engine.NativeEngine(binary, device, SLATE_FILE, self.q)
        except (OSError, native_engine.EngineError) as exc:
            self.log(f"{exc}; memakai FFmpeg")
            return False
        self.log("engine native aktif")
        return True

    def run_persistent(self) -> int:
```

**12. CARI:**

```python
        device = self.sink.split(":", 1)[1]
        self.writer = subprocess.Popen(
            build_loopback_writer_cmd(device), stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=FRAME_SIZE,
        )
        time.sleep(0.5)
        if self.writer.poll() is not None:
            raise HDError(f"Loopback writer berhenti (kode {self.writer.returncode}).")
        relay = threading.Thread(target=self.relay_frames, daemon=True, name="camera-relay")
        relay.start()
        self.started_at = time.monotonic()
```

**GANTI dengan:**

```python
        device = self.sink.split(":", 1)[1]
        relay = None
        if self.start_engine(device):
            self.writer = self.engine.proc
        else:
            self.writer = subprocess.Popen(
                build_loopback_writer_cmd(device), stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=FRAME_SIZE,
            )
            time.sleep(0.5)
            if self.writer.poll() is not None:
                raise HDError(f"Loopback writer berhenti (kode {self.writer.returncode}).")
            relay = threading.Thread(target=self.relay_frames, daemon=True, name="camera-relay")
            relay.start()
        self.started_at = time.monotonic()
```

**13. CARI:**

```python
                    if action.get("action") == "activate":
                        try:
                            self._activate()
                        except (camera_controls.CameraError, camera_controls.BusyError, HDError, OSError) as exc:
                            self.last_error = str(exc)
```

**GANTI dengan:**

```python
                    if action.get("action") == "activate":
                        self.last_error = None
                        try:
                            self._activate()
                        except (camera_controls.CameraError, camera_controls.BusyError, HDError,
                                native_engine.EngineError, OSError) as exc:
                            self.last_error = str(exc)
```

**14. CARI:**

```python
                        self.controller.reset_window(time.monotonic())
                    if self.proc and self.proc.poll() is not None:
                        self.last_error = "Capture FFmpeg berhenti."
                        self._deactivate()
```

**GANTI dengan:**

```python
                        self.controller.reset_window(time.monotonic())
                    engine_error = self.engine.take_error() if self.engine else None
                    if engine_error or (self.proc and self.proc.poll() is not None):
                        self.last_error = engine_error or "Capture FFmpeg berhenti."
                        self.log(f"Kamera berhenti: {self.last_error}")
                        self._deactivate()
```

**15. CARI:**

```python
                    self.write_state(now, last_fps, last_luma, last_banding)
                    state = read_state() or {}
                    state["camera_active"] = self.active
                    if self.last_error:
                        state["error"] = self.last_error
                    _atomic_write_json(STATE_FILE, state)
                if self.writer.poll() is not None:
                    raise HDError(f"Loopback writer berhenti (kode {self.writer.returncode}).")
                time.sleep(0.03)
            return 0
```

**GANTI dengan:**

```python
                    self.write_state(now, last_fps, last_luma, last_banding)
                if self.writer.poll() is not None:
                    raise HDError(f"Loopback writer berhenti (kode {self.writer.returncode}).")
                self.stop_event.wait(0.1)
            return 0
```

**16. CARI:**

```python
            self.relay_stop.set()
            if self.writer.poll() is None:
```

**GANTI dengan:**

```python
            self.relay_stop.set()
            if self.engine:
                self.engine.stop()
            if self.writer.poll() is None:
```

**17. CARI:**

```python
                pass
            relay.join(timeout=2)
            STATE_FILE.unlink(missing_ok=True)
```

**GANTI dengan:**

```python
                pass
            if relay:
                relay.join(timeout=2)
            STATE_FILE.unlink(missing_ok=True)
```

- [ ] **Step 4: Jalankan semua test**

```bash
python3 -m py_compile advan_workplus_backend.py native_engine.py
python3 -m unittest discover -s tests -p 'test_*.py' 2>&1 | tail -4
```

Hasil yang diharapkan: `OK`. `tests/test_hd_logic.py` harus lolos **tanpa diubah**; itu bukti jalur FFmpeg dan logika mode tidak rusak.

- [ ] **Step 5: Ulangi test engine tiga kali**

```bash
for i in 1 2 3; do python3 -W ignore -m unittest tests.test_native_engine 2>&1 | tail -1; done
```

Hasil yang diharapkan: `OK` tiga kali. Hasil yang kadang gagal berarti ada race; berhenti dan laporkan.

- [ ] **Step 6: Commit**

```bash
git add advan_workplus_backend.py tests/test_native_engine.py
git commit -m "feat(camera): run stream through native engine"
```

---

## Task 5: Installer dan dokumentasi

**Files:**
- Modify: `install.sh`, `README.md`, `AGENT.md`, `CONTRIBUTING.md`, `THIRD_PARTY_LICENSES.md`

- [ ] **Step 1: Ubah `install.sh`**

**1. CARI:**

```bash
install -m 755 "$SOURCE_DIR/advan-workplus-camera" "$INSTALL_DIR/advan-workplus-camera"
install -m 644 "$SOURCE_DIR/advan_workplus_backend.py" "$INSTALL_DIR/advan_workplus_backend.py"
```

**GANTI dengan:**

```bash
install -m 755 "$SOURCE_DIR/advan-workplus-camera" "$INSTALL_DIR/advan-workplus-camera"
install -m 644 "$SOURCE_DIR/native_engine.py" "$INSTALL_DIR/native_engine.py"
install -m 644 "$SOURCE_DIR/advan_workplus_backend.py" "$INSTALL_DIR/advan_workplus_backend.py"
```

**2. CARI:**

```bash
install -m 644 "$SOURCE_DIR/loopback/99-advan-workplus-camera.rules" "$INSTALL_DIR/loopback/99-advan-workplus-camera.rules"
```

**GANTI dengan:**

```bash
install -m 644 "$SOURCE_DIR/loopback/99-advan-workplus-camera.rules" "$INSTALL_DIR/loopback/99-advan-workplus-camera.rules"

# Build the native engine for this CPU. Any failure keeps the FFmpeg path.
build_engine() {
  local out
  rm -f "$INSTALL_DIR/awc-engine"
  if ! command -v cc >/dev/null 2>&1 || ! command -v make >/dev/null 2>&1 \
      || ! pkg-config --exists libturbojpeg 2>/dev/null; then
    echo "Catatan: compiler atau libjpeg-turbo tidak ada; memakai FFmpeg (lebih berat)." >&2
    echo "  Arch/CachyOS : sudo pacman -S --needed base-devel libjpeg-turbo" >&2
    echo "  Debian/Ubuntu: sudo apt install build-essential pkg-config libturbojpeg0-dev" >&2
    echo "  Fedora       : sudo dnf install gcc make pkgconf turbojpeg-devel" >&2
    return 0
  fi
  out="$(mktemp -d)"
  if make -C "$SOURCE_DIR/native" OUT="$out" all test >"$out/build.log" 2>&1; then
    install -m 755 "$out/awc-engine" "$INSTALL_DIR/awc-engine"
    echo "Engine native terpasang: $("$INSTALL_DIR/awc-engine" info)"
  else
    echo "Build engine native gagal; memakai FFmpeg. Log:" >&2
    tail -n 20 "$out/build.log" >&2
  fi
  rm -rf "$out"
}
build_engine
```

- [ ] **Step 2: Ubah `README.md`**

**1. CARI:**

```markdown

- Captures the physical camera with FFmpeg and sends processed frames to a
  `v4l2loopback` virtual camera.
- Offers automatic light detection, Good light, Low light, and factory-control
```

**GANTI dengan:**

```markdown

- Captures the physical camera with a small C engine (AVX2 when available) and
  sends processed frames to a `v4l2loopback` virtual camera. Without a compiler
  the app falls back to a heavier FFmpeg pipeline.
- Reduces noise by combining still areas over several frames, so brightness
  rises without a longer exposure.
- Offers automatic light detection, Good light, Low light, and factory-control
```

**2. CARI:**

```markdown
`v4l2loopback` kernel module. PySide6 is required for the tray and preview.
Use distro packages where available so Qt and kernel-module integration match
```

**GANTI dengan:**

```markdown
`v4l2loopback` kernel module. PySide6 is required for the tray and preview.
Recommended: a C compiler, `make`, `pkg-config`, and libjpeg-turbo headers, used
once by `install.sh` to build the light engine for your CPU.
Use distro packages where available so Qt and kernel-module integration match
```

**3. CARI:**

```markdown

The application is Python; **there is no compile step**. FFmpeg performs the
video filtering at runtime. Tests use Python's `unittest` and require PySide6
for tray tests.
```

**GANTI dengan:**

```markdown

The tray and mode control are Python. The image pipeline is C in `native/`;
build it with `make -C native all ./fake_v4l2.so`. Set
`ADVPW_CAMERA_ENGINE=ffmpeg` to force the FFmpeg pipeline. Tests use Python's `unittest` and require PySide6
for tray tests.
```

**4. CARI:**

```markdown
. .venv/bin/activate
python -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py
python -m unittest discover -s tests -p 'test_*.py' -v
```

**GANTI dengan:**

```markdown
. .venv/bin/activate
python -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py native_engine.py
python -m unittest discover -s tests -p 'test_*.py' -v
```

- [ ] **Step 3: Ubah `AGENT.md`**

**1. CARI:**

````markdown
```bash
python3 -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py
python3 -m unittest discover -s tests -p 'test_*.py' -v
````

**GANTI dengan:**

````markdown
```bash
python3 -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py native_engine.py
make -C native clean all ./fake_v4l2.so test
python3 -m unittest discover -s tests -p 'test_*.py' -v
````

- [ ] **Step 4: Ubah `CONTRIBUTING.md`**

**1. CARI:**

````markdown
```bash
python3 -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py
python3 -m unittest discover -s tests -p 'test_*.py' -v
````

**GANTI dengan:**

````markdown
```bash
python3 -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py native_engine.py
make -C native clean all ./fake_v4l2.so test
python3 -m unittest discover -s tests -p 'test_*.py' -v
````

- [ ] **Step 5: Ubah `THIRD_PARTY_LICENSES.md`**

**1. CARI:**

```markdown
| FFmpeg | Camera capture and video filters | Build-dependent; consult `ffmpeg -L` and the distributor's package notice. |
| PySide6 / Qt | Optional tray and preview UI | Qt for Python licensing and notices: <https://www.qt.io/licensing/> |
```

**GANTI dengan:**

```markdown
| FFmpeg | Camera capture and video filters | Build-dependent; consult `ffmpeg -L` and the distributor's package notice. |
| libjpeg-turbo | MJPEG decoding in the native engine (linked dynamically) | IJG, BSD-3-Clause, and zlib; consult the installed package's license files. |
| PySide6 / Qt | Optional tray and preview UI | Qt for Python licensing and notices: <https://www.qt.io/licensing/> |
```

- [ ] **Step 6: Periksa**

```bash
bash -n install.sh uninstall.sh setup-loopback.sh && git diff --check && echo BERSIH
```

Hasil yang diharapkan: `BERSIH`.

- [ ] **Step 7: Commit**

```bash
git add install.sh README.md AGENT.md CONTRIBUTING.md THIRD_PARTY_LICENSES.md
git commit -m "feat(install): build native engine with FFmpeg fallback"
```

---

## Task 6: Alat ukur

**Files:**
- Create: `tools/measure.py`

- [ ] **Step 1: Buat folder dengan `mkdir -p tools`, lalu tulis `tools/measure.py`**

```python
#!/usr/bin/env python3
"""Developer measurements. Nothing here runs during normal use.

  measure.py quality FILE.yuyv ...   raw 1280x720 YUYV of a STILL scene
  measure.py cpu [SECONDS]           CPU use of the running camera daemon
"""
import os
import sys
import time
from pathlib import Path

W, H = 1280, 720
FRAME = W * H * 2
SKIP = 25  # let the temporal filter and tone curve settle


def quality(path: str) -> None:
    # Odd steps, so samples do not always hit the same spot of an 8x8 JPEG block.
    offsets = [(y * W + x) * 2 for y in range(5, H - 8, 13) for x in range(5, W - 8, 17)]
    total = [0] * len(offsets)
    square = [0] * len(offsets)
    edge = [0] * len(offsets)
    frames = 0
    with open(path, "rb") as stream:
        stream.seek(SKIP * FRAME)
        while len(data := stream.read(FRAME)) == FRAME:
            frames += 1
            for i, o in enumerate(offsets):
                v = data[o]
                total[i] += v
                square[i] += v * v
                edge[i] += data[o + 4] - v
    if frames < 10:
        sys.exit(f"{path}: butuh minimal {SKIP + 10} frame")
    n = len(offsets)
    mean = [t / frames for t in total]
    # Median, so a small moving object does not dominate the result.
    noise = sorted(max(0.0, q / frames - m * m) for q, m in zip(square, mean))[n // 2] ** 0.5
    average = sum(mean) / n
    contrast = (sum((m - average) ** 2 for m in mean) / n) ** 0.5
    detail = sum(abs(e) / frames for e in edge) / n
    dark = 100 * sum(m <= 17 for m in mean) / n
    white = 100 * sum(m >= 234 for m in mean) / n
    print(f"{path}: frames={frames} brightness={average:.1f} contrast={contrast:.1f} "
          f"noise={noise:.2f} noise_pct={100 * noise / max(contrast, 0.1):.2f} "
          f"detail={detail:.2f} black%={dark:.1f} white%={white:.1f}")


def daemon_ticks() -> int:
    """User + system CPU ticks of the daemon and its children."""
    stats = {}
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            fields = (entry / "stat").read_text().rpartition(")")[2].split()
        except OSError:
            continue
        stats[int(entry.name)] = (int(fields[1]), int(fields[11]) + int(fields[12]), command)
    roots = {pid for pid, (_, _, cmd) in stats.items() if "advan-workplus-camera run" in cmd}
    if not roots:
        sys.exit("daemon kamera tidak berjalan")
    return sum(ticks for pid, (parent, ticks, _) in stats.items() if pid in roots or parent in roots)


def cpu(seconds: float) -> None:
    start, before = time.monotonic(), daemon_ticks()
    time.sleep(seconds)
    used = (daemon_ticks() - before) / os.sysconf("SC_CLK_TCK")
    print(f"cpu={100 * used / (time.monotonic() - start):.1f}% dari satu core")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "quality":
        for name in sys.argv[2:]:
            quality(name)
    elif len(sys.argv) in (2, 3) and sys.argv[1] == "cpu":
        cpu(float(sys.argv[2]) if len(sys.argv) == 3 else 20.0)
    else:
        sys.exit(__doc__)
```

- [ ] **Step 2: Uji dengan video sintetis**

```bash
ffmpeg -v error -f lavfi -i "testsrc2=s=1280x720:r=15:d=3,noise=alls=12:allf=t" -pix_fmt yuyv422 -f rawvideo /tmp/awc-check.yuyv
python3 tools/measure.py quality /tmp/awc-check.yuyv
rm /tmp/awc-check.yuyv
```

Hasil yang diharapkan: satu baris berisi `frames=20` dan `noise_pct=` lebih besar dari 0.

- [ ] **Step 3: Commit**

```bash
git add tools/measure.py
git commit -m "chore(tools): add image quality and CPU measurements"
```

---

## Task 7: Verifikasi di laptop Advan

**Files:** tidak ada, kecuali hasilnya perlu penyetelan (Step 7).

**Butuh pengguna.** Minta izin dengan kalimat ini, lalu tunggu jawabannya: "Boleh saya merekam webcam beberapa kali, masing-masing 5 detik, ke `~/awc-baseline`? Rekaman tidak masuk repo dan bisa Anda hapus kapan saja."

Tutup semua aplikasi yang memakai kamera. Untuk rekaman, laptop dan objek harus **diam**; arahkan ke objek bertekstur, misalnya rak buku.

- [ ] **Step 1: Rekam cahaya terang dan redup**

Ruangan terang:

```bash
mkdir -p ~/awc-baseline
advan-workplus-camera stop
python3 -c "import camera_controls as c; print(c.apply_profile(c.find_camera(), c.HD_PROFILES['hd25']))"
CAM=$(python3 -c "import camera_controls as c; print(c.find_camera())")
ffmpeg -y -v error -f v4l2 -input_format mjpeg -video_size 1280x720 -framerate 30 -i "$CAM" -t 5 -c copy -f mjpeg ~/awc-baseline/hd25.mjpeg
```

Redupkan ruangan, lalu:

```bash
python3 -c "import camera_controls as c; print(c.apply_profile(c.find_camera(), c.HD_PROFILES['hd15']))"
CAM=$(python3 -c "import camera_controls as c; print(c.find_camera())")
ffmpeg -y -v error -f v4l2 -input_format mjpeg -video_size 1280x720 -framerate 30 -i "$CAM" -t 5 -c copy -f mjpeg ~/awc-baseline/hd15.mjpeg
```

Hasil yang diharapkan: `apply_profile` mencetak `[]` di kedua kondisi.

- [ ] **Step 2: Bandingkan kualitas pada rekaman yang sama**

```bash
cd ~/awc-baseline && REPO="$OLDPWD"
for m in hd25 hd15; do
  look=bright; [ $m = hd15 ] && look=dim
  f=$(cd "$REPO" && python3 -c "import advan_workplus_backend as b; print(b.filter_for_mode('$m'))")
  ffmpeg -y -v error -f mjpeg -i $m.mjpeg -vf "$f" -fps_mode passthrough -pix_fmt yuyv422 -f rawvideo $m.old.yuyv
  "$REPO/native/awc-engine" filter $look < $m.mjpeg > $m.new.yuyv
  python3 "$REPO/tools/measure.py" quality $m.old.yuyv $m.new.yuyv
done
cd "$REPO"
```

Hasil yang diharapkan: `bad=0` atau hanya beberapa frame; untuk tiap mode, `noise_pct` file `.new` lebih kecil daripada `.old`, dan `detail` tidak lebih kecil. Catat semua angkanya.

- [ ] **Step 3: Buat gambar berdampingan untuk pengguna**

FFmpeg 8 tidak mengubah rentang warna output lama, jadi kedua sisi ditampilkan sebagai limited range, seperti yang dilihat aplikasi video.

```bash
for m in hd25 hd15; do
  ffmpeg -y -v error -f rawvideo -pix_fmt yuyv422 -s 1280x720 -i ~/awc-baseline/$m.old.yuyv \
    -f rawvideo -pix_fmt yuyv422 -s 1280x720 -i ~/awc-baseline/$m.new.yuyv \
    -filter_complex "[0]setparams=range=tv,select='eq(n,40)'[a];[1]setparams=range=tv,select='eq(n,40)'[b];[a][b]hstack" \
    -frames:v 1 ~/awc-baseline/$m.png
done
```

Minta pengguna membuka `~/awc-baseline/hd25.png` dan `~/awc-baseline/hd15.png`. Kiri = lama, kanan = baru.

- [ ] **Step 4: Pasang dan ukur FPS serta CPU**

```bash
./install.sh --no-start
advan-workplus-camera check
advan-workplus-camera start --mode 25
python3 tools/measure.py cpu 20
advan-workplus-camera activate
sleep 8
advan-workplus-camera status
python3 tools/measure.py cpu 20
advan-workplus-camera mode 15
sleep 8
advan-workplus-camera status
python3 tools/measure.py cpu 20
grep "engine native" ~/.cache/advan-workplus-camera/hd.log | tail -1
```

Hasil yang diharapkan: `check` menampilkan loopback OK; CPU idle <= 3%; CPU aktif 25 fps <= 25%; FPS >= 24.5 lalu >= 14.5; log menampilkan `engine native aktif`. Kalau loopback belum ada, minta pengguna menjalankan `sudo ~/.local/share/advan-workplus-camera/setup-loopback.sh`.

- [ ] **Step 5: Ukur FFmpeg sebagai pembanding**

```bash
advan-workplus-camera stop
ADVPW_CAMERA_ENGINE=ffmpeg advan-workplus-camera start --mode 25
advan-workplus-camera activate
sleep 8
python3 tools/measure.py cpu 20
advan-workplus-camera stop
```

Hasil yang diharapkan: CPU lebih tinggi daripada Step 4.

- [ ] **Step 6: Uji pemakaian nyata bersama pengguna**

Jalankan `advan-workplus-camera`, aktifkan kamera dari tray, lalu periksa satu per satu:

- [ ] Preview tray menampilkan gambar.
- [ ] Browser atau aplikasi video menampilkan "Advan WorkPlus Camera" dengan warna wajar.
- [ ] Tangan yang digerakkan cepat tidak meninggalkan jejak.
- [ ] Mode auto: tutup lampu, mode pindah ke 15 fps; nyalakan lagi, kembali ke 25 fps. Gambar tidak putus.
- [ ] Nonaktifkan kamera: aplikasi menampilkan slate, dan lampu webcam mati.
- [ ] Panggilan video 10 menit berjalan tanpa macet.

- [ ] **Step 7: Setel bila perlu**

Ubah hanya konstanta di tabel `LOOKS`, atau `SKIN_BAND`, pada `native/awc_dsp.c`, satu nilai setiap kali. Setelah tiap perubahan, jalankan `make -C native all test` lalu ulangi Step 2 dan 3; tidak perlu merekam ulang.

| Gejala | Kolom | Perubahan per langkah | Batas aman |
|---|---|---|---|
| Masih berbintik saat diam | `alpha_min` | turunkan 0.03 | 0.08 - 0.40 |
| Gerakan halus tampak tertinggal | `alpha_min` | naikkan 0.05 | 0.08 - 0.40 |
| Terlalu gelap | `target` | naikkan 0.03 | 0.45 - 0.65 |
| Terlalu terang | `target` | turunkan 0.03 | 0.45 - 0.65 |
| Gelap, padahal `lift` sudah sama dengan `max_lift` | `max_lift` | naikkan 0.3 | 0.8 - 2.5 |
| Bayangan berkabut | `black` | naikkan 0.01 | 0.00 - 0.06 |
| Bayangan terlalu pekat | `black` | turunkan 0.01 | 0.00 - 0.06 |
| Bayangan terlalu merah | `shift_v` | turunkan 3 | -25 - 0 |
| Bayangan kehijauan | `shift_v` | naikkan 3 | -25 - 0 |
| Bayangan sudah netral, tapi wajah terang masih merah | konstanta `SKIN_BAND` | turunkan 0.2 | 1.0 - 2.0 |
| Warna kurang hidup | `saturation` | naikkan 0.05 | 0.80 - 1.20 |
| Terlalu lembut | `sharpen` | naikkan 20 | 0 - 200 |
| Tepi berhalo | `sharpen` | turunkan 20 | 0 - 200 |
| Bintik ikut tajam | `core` | naikkan 1 | 1 - 6 |

`ref_contrast` dan `ref_gamma` **tidak boleh diubah**: keduanya menjaga skala `THRESHOLDS`.

Kalau ada perubahan:

```bash
git add native/awc_dsp.c
git commit -m "fix(native): tune look from device recordings"
```

---

## Task 8: Cari kontrol kamera yang lebih baik

**Files:**
- Modify (hanya bila ada kandidat menang): `camera_controls.py`, `tests/test_camera_controls.py`

**Butuh pengguna** dan izin rekam yang sama dengan Task 7. Ini eksperimen: hasil "tidak ada yang lebih baik" adalah hasil yang sah.

Hipotesis yang diuji:
- `brightness` kamera menggeser area gelap sebelum kompresi, sehingga hanya menambah kabut. Tone curve engine lebih cocok untuk tugas itu.
- `gain` sensor lebih tinggi mungkin lebih bersih daripada mengangkat gambar gelap setelah MJPEG.
- `sharpness` kamera menajamkan noise sebelum denoise.
- Exposure 60 ms pas dengan kedipan lampu 50 Hz (kelipatan 10 ms), sedangkan 66.7 ms tidak. Efek sampingnya, FPS bisa naik ke sekitar 16-17.

- [ ] **Step 1: Buat skrip sementara di luar repo**

Simpan sebagai `~/awc-baseline/sweep.py`:

```python
"""Record 5 s per camera setting. Usage: sweep.py hd15|hd25 (run from the repo root)."""
import dataclasses
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.getcwd())
import camera_controls as c

mode = sys.argv[1]
base = c.HD_PROFILES[mode]
camera = c.find_camera()
listing = c._run(["v4l2-ctl", "--device", camera, "--list-ctrls"])
gain_max = int(re.search(r"^\s*gain .*max=(\d+)", listing, re.M).group(1))
candidates = {
    "A_now": {},
    "B_no_offset": {"brightness": 0},
    "C_gain_quarter": {"brightness": 0, "gain": max(base.gain, gain_max // 4)},
    "D_gain_half": {"brightness": 0, "gain": max(base.gain, gain_max // 2)},
    "E_soft": {"brightness": 0, "sharpness": 0},
}
if mode == "hd15":
    candidates["F_60ms"] = {"exposure_time": 600}
out = Path.home() / "awc-baseline"
out.mkdir(exist_ok=True)
try:
    for name, change in candidates.items():
        problems = c.apply_profile(camera, dataclasses.replace(base, **change))
        print(name, change, "| ditolak kamera:" if problems else "| ok", "; ".join(problems))
        time.sleep(0.5)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin", "-f", "v4l2", "-input_format", "mjpeg",
            "-video_size", c.CAPTURE_SIZE, "-framerate", "30", "-i", camera, "-t", "5",
            "-c", "copy", "-f", "mjpeg", str(out / f"{mode}_{name}.mjpeg")], check=True)
finally:
    c.apply_profile(camera, c.PROFILE_BY_NAME[c.load_profile()])
```

- [ ] **Step 2: Rekam semua kandidat low light**

Ruangan redup, laptop dan objek diam, cahaya tidak berubah selama perekaman:

```bash
advan-workplus-camera stop
python3 ~/awc-baseline/sweep.py hd15
```

Hasil yang diharapkan: enam baris kandidat, A sampai F. Kandidat bertanda `ditolak kamera` tidak dinilai.

- [ ] **Step 3: Ukur**

```bash
for f in ~/awc-baseline/hd15_*.mjpeg; do
  echo "== $(basename "$f")"
  native/awc-engine filter dim < "$f" > "${f%.mjpeg}.yuyv"
  python3 tools/measure.py quality "${f%.mjpeg}.yuyv"
done
```

Perkiraan FPS = `frames` pada baris engine dibagi 5.

- [ ] **Step 4: Pilih dengan aturan ini**

Kandidat menang hanya bila **semua** benar:
1. FPS >= 14.5.
2. `noise_pct` minimal 10% lebih rendah daripada `A_now`.
3. `detail` minimal 95% dari `A_now`.
4. `white%` tidak naik lebih dari 1.0.
5. `banding` tidak lebih tinggi daripada `A_now`.
6. Pengguna lebih suka gambarnya.

Untuk poin 6, buat satu gambar per kandidat:

```bash
for f in ~/awc-baseline/hd15_*.yuyv; do
  ffmpeg -y -v error -f rawvideo -pix_fmt yuyv422 -s 1280x720 -i "$f" -vf "setparams=range=tv,select='eq(n,40)'" -frames:v 1 "${f%.yuyv}.png"
done
```

Kalau lebih dari satu lolos, ambil `noise_pct` terkecil. Kalau tidak ada yang lolos, lewati Step 5 dan laporkan angkanya.

- [ ] **Step 5: Terapkan pemenang**

Di `camera_controls.py`, ubah baris `"hd15"` dan `"hd16"` pada `HD_PROFILES`. Urutan argumennya `(nama, exposure_time, gain, brightness, contrast, gamma)`; `sharpness` ditulis sebagai `sharpness=0`. Khusus `F_60ms`, ubah exposure `hd15` saja dan biarkan `hd16` tetap 625. Sesuaikan juga angka `hd15`/`hd16` di `test_linux_virtual_modes_have_expected_camera_intervals` pada `tests/test_camera_controls.py`.

Contoh bila `B_no_offset` menang:

```python
    "hd15": CameraProfile("hd15", 667, 6, 0, 40, 120, saturation=112),
    "hd16": CameraProfile("hd16", 625, 6, 0, 40, 120, saturation=112),
```

dan pada test:

```python
        self.assertEqual(controls.HD_PROFILES["hd15"].brightness, 0)
        self.assertEqual(controls.HD_PROFILES["hd16"].brightness, 0)
```

- [ ] **Step 6: Periksa batas pindah mode**

Perubahan `gain` atau `brightness` mengubah `luma` yang dilaporkan, sehingga mode auto bisa bolak-balik. Pasang ulang, lalu uji:

```bash
./install.sh --no-start
advan-workplus-camera start --mode auto
advan-workplus-camera activate
for i in $(seq 12); do sleep 5; advan-workplus-camera status | head -1; done
advan-workplus-camera stop
```

Hasil yang diharapkan: dengan cahaya tetap, mode berubah paling banyak satu kali. Kalau bolak-balik, batalkan perubahan Step 5 dengan `git restore camera_controls.py tests/test_camera_controls.py`, lalu laporkan.

- [ ] **Step 7: Ulangi untuk good light**

Ulangi Step 2 sampai 6 di ruangan terang, dengan `hd15` diganti `hd25`, `hd16` diganti `hd24`, look `dim` diganti `bright`, dan batas FPS 24.5. Kandidat F tidak ada untuk mode ini.

- [ ] **Step 8: Verifikasi akhir**

```bash
python3 -m py_compile advan-workplus-camera advan_workplus_backend.py advan_workplus_tray.py camera_controls.py native_engine.py
make -C native clean all ./fake_v4l2.so test
python3 -m unittest discover -s tests -p 'test_*.py' 2>&1 | tail -4
bash -n install.sh uninstall.sh setup-loopback.sh
git diff --check
```

Hasil yang diharapkan: test C `OK`, test Python `OK` tanpa `skipped`, dan tidak ada output lain dari dua perintah terakhir.

- [ ] **Step 9: Commit bila profil berubah**

```bash
git add camera_controls.py tests/test_camera_controls.py
git commit -m "fix(camera): tune controls from device recordings"
```

- [ ] **Step 10: Laporkan ke pengguna**

Laporkan tabel angka lama vs baru (FPS, CPU aktif, CPU idle, `noise_pct`, `detail`), target yang tidak tercapai, dan lokasi rekaman. Tanyakan apakah `~/awc-baseline` boleh dihapus. Jangan push atau merge tanpa diminta.

---

# Bagian B: Peningkatan kualitas dan mode auto (Task 9-15)

> **Status kode di Bagian B: REFERENSI, belum di-compile dan belum diuji.** Berbeda dengan Task 0-8, potongan kode di sini boleh disesuaikan saat diterapkan. Yang tidak boleh berubah adalah **perilaku** dan **batasan** yang tertulis di tiap task.

**Syarat mulai:** Task 0-8 selesai. Kalibrasi di Task 15 bergantung pada kontrol kamera final dari Task 8.

**Cara kerja tiap task:** tulis test dulu dan lihat gagal, terapkan kode, jalankan pemeriksaan ini, lalu commit.

```bash
make -C native clean all ./fake_v4l2.so test
python3 -W ignore -m unittest discover -s tests -p 'test_*.py' 2>&1 | tail -4
```

Hasil yang diharapkan: tanpa `warning`, dan `OK` di kedua test. Kalau sebuah potongan tidak cocok dengan kode yang ada, sesuaikan seperlunya dan catat perubahannya di pesan commit.

### Enam poin dan lokasinya

| Poin | Task | Python | C |
|---|---|---|---|
| Fallback low light 10 fps, pengganti 16 fps | 9 | `camera_controls.py`, `advan_workplus_backend.py`, `advan_workplus_tray.py`, `native_engine.py` | - |
| Indeks cahaya pengganti luma mentah | 10 | `advan_workplus_backend.py` | - |
| Noise sebagai penentu kedua | 11 | `native_engine.py`, `advan_workplus_backend.py` | `awc_dsp.*`, `awc_engine.c` |
| Pengukuran berbobot wajah | 12 | - | `awc_dsp.c` |
| Denoise adaptif dan transisi mulus | 13 | - | `awc_dsp.c` |
| Local tone mapping | 14 | - | `awc_dsp.c` |

Pembagian tugas tetap: **C mengukur dan mengolah gambar, Python memutuskan mode.**

### Perilaku tiga profile setelah Bagian B

| Profile | FPS | Fallback (otomatis saat tidak stabil, atau manual dari tray) | FPS mengikuti cahaya? |
|---|---|---|---|
| Auto | 25 atau 15 | 24 atau 10 | Ya, lewat indeks cahaya dan noise |
| Good light | 25 | 24 | Tidak, FPS terkunci |
| Low light | 15 | 10 | Tidak, FPS terkunci |

Pengukuran wajah, denoise adaptif, dan local tone mapping berlaku di semua profile. Mode `off` tetap tanpa filter.

---

## Task 9: Fallback low light 10 fps

**Files:**
- Modify: `camera_controls.py`, `advan_workplus_backend.py`, `advan_workplus_tray.py`, `native_engine.py`
- Test: `tests/test_camera_controls.py`, `tests/test_hd_logic.py`

**Kenapa 10 fps masuk akal:** exposure 100 ms adalah kelipatan 10 ms, jadi bebas kedip lampu 50 Hz. Cahaya yang masuk juga 1,5x lebih banyak daripada 15 fps.

| Mode | Exposure | Sisa kedip lampu (teoretis) |
|---|---|---|
| 25 fps | 40 ms | 0% |
| 24 fps | 41.7 ms | 3.9% |
| 16 fps (dihapus) | 62.5 ms | 3.6% |
| 15 fps | 66.7 ms | 4.1% |
| **10 fps** | **100 ms** | **0%** |

**Keputusan pengguna: perilaku fallback tidak berubah, hanya 16 fps diganti 10 fps.**

- Mode auto memilih antara 25 dan 15 fps berdasarkan cahaya dan noise.
- 24 dan 10 fps bisa dipilih manual dari menu tray, seperti sebelumnya.
- 24 dan 10 fps juga tetap aktif otomatis dengan pemicu lama: kontrol kamera gagal diterapkan, FPS turun, jitter tinggi, atau luma tidak stabil. Seperti sebelumnya, perpindahan ini berlaku sampai sesi selesai.
- Ruangan sangat gelap **bukan** pemicu 10 fps.

Jangan mengubah `fallback_reason`, `fallback_candidate`, `mark_fallback`, atau `ALTERNATE` selain nama modenya. Risiko yang diterima: gerakan terlihat patah di 10 fps.

- [ ] **Step 1: Ganti nama mode**

```bash
sed -i 's/hd16/hd10/g' camera_controls.py advan_workplus_backend.py native_engine.py tests/test_camera_controls.py tests/test_hd_logic.py
sed -i 's/test_16/test_10/g' advan_workplus_tray.py
```

- [ ] **Step 2: Ubah nilainya di `camera_controls.py`**

```python
HD_POLICIES = ("auto", "25", "24", "15", "10", "off")
```

```python
    "hd10": CameraProfile("hd10", 1000, 6, 48, 40, 120, saturation=112),
```

Kalau Task 8 mengubah `gain`, `brightness`, atau `sharpness` untuk `hd15`, pakai nilai yang sama di `hd10`. Policy `16` yang tersimpan dari versi lama otomatis dibaca sebagai `auto` oleh `load_hd_policy()`, jadi tidak perlu migrasi.

- [ ] **Step 3: Ubah nilainya di `advan_workplus_backend.py`**

```python
    "hd10": "10 fps",                                   # MODE_LABELS
TARGET_FPS = {"hd25": 25, "hd24": 24, "hd15": 15, "hd10": 10, "off": 0}
    "10": "hd10",                                       # INITIAL_MODE, ganti baris "16"
        if policy == "10":                              # ModeController.set_policy
            return "hd10"
```

Perbarui juga teks "16 fps" di docstring atas file, komentar, dan bantuan `--mode`.

- [ ] **Step 4: Perpanjang jendela luma**

Pada 10 fps, jendela 0.5 detik hanya berisi sekitar 5 frame, tepat di batas minimum `evaluate()`. Di `ModeController.add`:

```python
        cutoff = now - 0.8
```

- [ ] **Step 5: Ubah `advan_workplus_tray.py`**

```python
    "10": "Fallback redup (uji)",
        self.test_10 = QAction("Paksa fallback redup — 10 fps", self.menu)
        self.test_10.triggered.connect(lambda: self.select_policy("10"))
        self.test_10.setChecked(selected == "10")
```

- [ ] **Step 6: Sesuaikan test**

`tests/test_camera_controls.py`: exposure `hd10` = 1000. `tests/test_hd_logic.py`: ganti policy `"16"` menjadi `"10"`, `("hd10", 15.95)` menjadi `("hd10", 9.95)`, dan batas `15.49` menjadi `9.49`. Biarkan `min_fps=16`, karena itu menguji mode 15 fps. Lalu tambahkan:

```python
    def test_low_light_falls_back_to_ten_fps(self):
        c = kjhd.ModeController("auto", "hd15", self.TH)
        self.assertEqual(c.fallback_candidate(14.0, 6.0)[0], "hd10")
        self.assertIsNone(c.fallback_candidate(15.0, 6.0))
        self.assertEqual(kjhd.TARGET_FPS["hd10"], 10)
        self.assertEqual(c.set_policy("10"), "hd10")
```

- [ ] **Step 7: Pastikan tidak ada sisa, periksa, commit**

```bash
grep -rnE 'hd16|"16"|16 fps|test_16' --include='*.py' .
git commit -am "feat(camera): use 10 fps as low-light fallback"
```

Hasil yang diharapkan dari `grep`: kosong.

---

## Task 10: Indeks cahaya

**Files:**
- Modify: `advan_workplus_backend.py`
- Test: `tests/test_hd_logic.py`

**Masalahnya:** Good light dan Low light memakai exposure dan kurva berbeda, jadi luma keduanya tidak bisa dibandingkan langsung. Dengan data ukur di `test_measured_luma_separates_dark_and_lit_lanes`:

| Ruangan | Luma Good light | Luma Low light | Indeks Good light | Indeks Low light |
|---|---|---|---|---|
| Gelap | 125.3 | 147.4 | 12.0 | 11.7 |
| Terang | 129.0 | 154.8 | 13.1 | 13.5 |

Batas lama 127 dan 151 ternyata jatuh di **titik yang sama** (indeks 12.5). Jarak amannya nol, sehingga mode bisa bolak-balik. Tabel ini mengasumsikan kedua baris adalah pasangan ruangan yang sama; Task 15 memastikannya.

**Rumus:** luma laporan -> level asli kamera (membalik kurva `eq`) -> cahaya linear (gamma 2.2) -> dibagi exposure dan respons profile.

**Kenapa jarak amannya kecil:** kedua ruangan itu hanya berbeda sekitar 12%. Jarak lebar akan mengunci mode di 15 fps walau lampu sudah menyala. Solusinya, jarak awal kecil dan **melebar otomatis** hanya kalau mode mulai bolak-balik.

Perhitungan ini di Python karena berlaku juga untuk jalur FFmpeg, dan protokol engine tidak berubah.

- [ ] **Step 1: Tambah fungsi indeks**

Letakkan setelah definisi `LANE`. Tambahkan `from functools import lru_cache` di bagian import.

```python
# Must match ref_contrast/ref_gamma in native/awc_dsp.c and the eq filters above.
REF_CURVE = {"bright": (1.03, 1.45), "dim": (1.08, 1.55)}
# Reported level (0..1) with the lens covered. Measured in plan Task 15.
BLACK_LEVEL = {"bright": 0.0, "dim": 0.0}
# Sensor response relative to the bright lane after exposure is removed
# (gain, brightness and saturation differ). Derived from the two measured rooms.
RESPONSE = {"bright": 1.0, "dim": 0.917}


@lru_cache(maxsize=4096)
def _camera_level(luma: float, lane: str) -> float:
    """Undo the reference curve: reported luma 0..255 -> camera level 0..1."""
    contrast, gamma = REF_CURVE[lane]
    target, low, high = luma / 255.0, 0.0, 1.0
    for _ in range(20):
        middle = (low + high) / 2
        v = max(0.0, contrast * (middle - 0.5) + 0.5)
        if v * 0.15 + v ** (1 / gamma) * 0.85 < target:
            low = middle
        else:
            high = middle
    return low


def light_index(luma: float, mode: str) -> float:
    """Scene brightness on one scale for every mode (about 12.5 = limit of 25 fps)."""
    lane = LANE[mode]
    black = BLACK_LEVEL[lane]
    level = max(0.0, (_camera_level(round(luma, 1), lane) - black) / (1 - black))
    exposure = camera_controls.HD_PROFILES[mode].exposure_time / 400
    return 100 * level ** 2.2 / (exposure * RESPONSE[lane])
```

- [ ] **Step 2: Ganti batas**

Nama variabel lingkungan ikut berganti karena satuannya bukan luma lagi.

```python
THRESHOLDS = {
    "dark": float(os.environ.get("ADVPW_CAMERA_LIGHT_DARK", "10.5")),       # always 15 fps
    "dim_enter": float(os.environ.get("ADVPW_CAMERA_LIGHT_ENTER", "12.2")),
    "dim_exit": float(os.environ.get("ADVPW_CAMERA_LIGHT_EXIT", "13.0")),
}
```

`dark` baru dipakai di Task 11.

- [ ] **Step 3: Kirim indeks ke controller**

Di `run_persistent()` **dan** `run()`, ganti `self.controller.add(ts, luma * self.luma_scale)`:

```python
                    if self.controller.current != "off":
                        self.controller.add(
                            ts, light_index(luma, self.controller.current) * self.luma_scale)
```

Di `run_persistent()`, syarat `if self.active` tetap dipertahankan. Tambahkan ke `write_state()` supaya mudah didiagnosis:

```python
                "light_index": (round(light_index(luma, self.controller.current), 1)
                                if luma is not None and self.controller.current != "off" else None),
```

- [ ] **Step 4: Jarak aman yang melebar sendiri**

Di `ModeController`:

```python
    FLIP_WINDOW = 180.0

    # in __init__
        self.flips: deque[float] = deque()

    def exit_level(self, now: float) -> float:
        """dim_exit, raised step by step while the mode keeps flipping."""
        while self.flips and self.flips[0] < now - self.FLIP_WINDOW:
            self.flips.popleft()
        extra = max(0, len(self.flips) - 2)  # one lamp off/on cycle is normal
        return self.th["dim_exit"] * min(1.25, 1.08 ** extra)
```

Ubah `_candidate(self, luma)` menjadi `_candidate(self, light, now)`, pakai `light > self.exit_level(now)` untuk cabang `DIM_MODES`, dan sesuaikan pemanggilnya di `evaluate()`. Tepat sebelum `return cand` di `evaluate()`:

```python
        self.flips.append(now)
```

- [ ] **Step 5: Tulis test**

Ganti `test_measured_luma_separates_dark_and_lit_lanes`:

```python
    def test_light_index_is_the_same_in_both_lanes(self):
        for bright, dim in ((125.3, 147.4), (129.0, 154.8)):
            a = kjhd.light_index(bright, "hd25")
            b = kjhd.light_index(dim, "hd15")
            self.assertLess(abs(a - b) / a, 0.05, (bright, dim, a, b))

    def test_measured_rooms_pick_the_right_lane(self):
        cases = (("hd25", 125.3, ["hd15"]), ("hd15", 147.4, []),
                 ("hd25", 129.0, []), ("hd15", 154.8, ["hd25"]))
        for mode, luma, expected in cases:
            c = kjhd.ModeController("auto", mode)
            switches, _ = feed(c, 0.0, 8.0, kjhd.light_index(luma, mode))
            self.assertEqual([m for _, m in switches], expected, (mode, luma))

    def test_flipping_widens_the_gap_then_recovers(self):
        c = kjhd.ModeController("auto", "hd15")
        normal = c.exit_level(0.0)
        c.flips.extend((1.0, 5.0))
        self.assertEqual(c.exit_level(6.0), normal)
        c.flips.extend((9.0, 13.0))
        self.assertGreater(c.exit_level(14.0), normal * 1.1)
        self.assertEqual(c.exit_level(500.0), normal)
```

Test lain di kelas itu memakai `TH` sendiri dan angka bebas, jadi tetap berlaku tanpa diubah.

- [ ] **Step 6: Periksa dan commit**

```bash
git commit -am "feat(auto): compare scene light on one scale"
```

---

## Task 11: Noise sebagai penentu kedua

**Files:**
- Modify: `native/awc_dsp.h`, `native/awc_dsp.c`, `native/awc_engine.c`, `native_engine.py`, `advan_workplus_backend.py`
- Test: `native/tests/test_dsp.c`, `tests/test_hd_logic.py`

**Idenya:** 25 fps dipertahankan selama gambarnya masih bersih. Yang dinilai adalah **noise terlihat**: noise di tingkat kecerahan subjek, dikali penguatan tone curve di titik itu.

| Indeks cahaya, dari mode 25 fps | Keputusan |
|---|---|
| di bawah `dark` (10.5) | Selalu ke 15 fps |
| `dark` sampai `dim_exit` (13.0) | Ke 15 fps hanya bila noise terlihat > batas |
| di atas `dim_exit` | Tetap 25 fps |

Kembali ke 25 fps **hanya** ditentukan indeks cahaya, supaya tidak terjadi bolak-balik. Jalur FFmpeg tidak punya data noise, jadi memakai batas `dim_enter` saja.

- [ ] **Step 1: Hitung di `native/awc_dsp.c`**

Tambah `float visible;` ke `awc_stats` di header dan ke `struct awc_state`. Isi 0 di `awc_reset()`. Setelah `s->lift` dihitung di `awc_process()`:

```c
/* Noise at the subject's brightness, as the viewer sees it after the tone curve. */
static float visible_noise(const awc_state *s, float mean, float black)
{
    float x = clampf((mean - black) / (1.0f - black), 0.0f, 1.0f);
    float d = 1.0f + s->lift * x;
    float slope = (1.0f + s->lift) / (d * d) / (1.0f - black);
    int bin = clampi((int)(mean * BINS), BINS);
    return s->noise[bin] * slope * 219.0f / 255.0f;
}
```

```c
    s->visible += (visible_noise(s, mean, p->black) - s->visible) * 0.1f;
    stats->visible = s->visible;
```

- [ ] **Step 2: Kirim lewat protokol**

Di `awc_engine.c`, tambahkan **satu kolom di akhir** baris `stat`, dan perbarui komentar protokol di atas file:

```c
    printf("stat %.4f %.2f %.3f %.3f %.2f %.3f %.2f\n", e->last_frame, st.luma, st.banding,
           st.motion, st.noise, st.lift, st.visible);
```

Tambahkan juga `visible=%.2f` ke ringkasan `filter`; Task 15 membutuhkannya. Di `native_engine.py`:

```python
                    ts, luma, banding, motion, noise, _lift, visible = map(float, rest.split())
                self.noise = noise
                self.visible = visible
```

Inisialisasi `self.visible: Optional[float] = None`, dan kosongkan lagi di `open()`. Tuple `samples` tetap 4 nilai.

- [ ] **Step 3: Pakai di `ModeController`**

```python
NOISE_LIMIT = float(os.environ.get("ADVPW_CAMERA_NOISE_LIMIT", "5.0"))

    # in __init__
        self.noise: Optional[float] = None  # None = FFmpeg path, light only

    def _wants_dim(self, light: float) -> bool:
        if self.noise is None:
            return light < self.th["dim_enter"]
        if light < self.th["dark"]:
            return True
        return light < self.th["dim_exit"] and self.noise > NOISE_LIMIT
```

`_candidate()` memakai `_wants_dim(light)` untuk cabang `BRIGHT_MODES`. Di `run_persistent()`, sebelum `evaluate()`:

```python
                    self.controller.noise = self.engine.visible if self.engine else None
```

Tulis `visible` dan `NOISE_LIMIT` ke `write_state()` agar bisa dilihat lewat `status --json`. Nilai 5.0 hanya titik awal; Task 15 menentukannya.

- [ ] **Step 4: Tulis test**

```python
    def test_noise_decides_only_in_the_grey_zone(self):
        cases = ((9.0, 0.0, True), (11.5, 1.0, False), (11.5, 9.0, True),
                 (12.8, 9.0, True), (14.0, 99.0, False))
        for light, noise, dim in cases:
            c = kjhd.ModeController("auto", "hd25")
            c.noise = noise
            switches, _ = feed(c, 0.0, 6.0, light)
            self.assertEqual(bool(switches), dim, (light, noise))

    def test_low_noise_never_returns_to_25_by_itself(self):
        c = kjhd.ModeController("auto", "hd15")
        c.noise = 0.0
        switches, _ = feed(c, 0.0, 6.0, 12.5)
        self.assertEqual(switches, [])
```

Di `test_dsp.c`, tambahkan pemeriksaan: 40 frame `fill(60, 6)` menghasilkan `st.visible` lebih besar daripada `fill(60, 1)`.

- [ ] **Step 5: Periksa dan commit**

```bash
git commit -am "feat(auto): keep 25 fps while the image is clean"
```

---

## Task 12: Pengukuran berbobot wajah

**Files:**
- Modify: `native/awc_dsp.c` (`struct awc_state`, `awc_reset`, `measure_stats`)
- Test: `native/tests/test_dsp.c`

**Idenya:** kecerahan diukur dari piksel berwarna mirip kulit di area subjek, dicampur dengan area tengah. Hasilnya dipakai untuk tone curve **dan** untuk `luma` yang masuk ke mode auto.

Ini bukan deteksi wajah. Kayu, karton, atau dinding krem bisa ikut terhitung. Pembatasnya:

- Bobot kulit maksimum 50%; sisanya tetap area tengah.
- Diabaikan kalau piksel kulit kurang dari 3% atau lebih dari 60% area cari. Lebih dari 60% biasanya berarti gambar bernuansa merah.
- Bobot berubah perlahan supaya kecerahan tidak melonjak saat wajah masuk atau keluar.
- Rentang warna dipakai longgar dan **tidak** memakai kecerahan sebagai syarat selain batas ekstrem, supaya warna kulit gelap tetap terhitung.

- [ ] **Step 1: Tambah state**

Tambah `float face;` ke `struct awc_state`, dan set 0 di `awc_reset()`.

- [ ] **Step 2: Ganti bagian pengukuran di `measure_stats()`**

```c
#define FACE_MAX 0.5f

/* Broad Cb/Cr range that covers light and dark skin. */
static int is_skin(int y, int u, int v)
{
    return y > 30 && y < 245 && u >= 77 && u <= 127 && v >= 133 && v <= 173;
}
```

```c
    float rows[STAT_H], res = 0, change = 0;
    float centre = 0, linear = 0, skin_ref = 0, skin_linear = 0;
    int n = 0, skin = 0, searched = 0;
    for (int y = 0; y < STAT_H; y++) {
        int row = y * AWC_H / STAT_H, sum = 0;
        int in_y = y >= STAT_H * 19 / 100 && y < STAT_H * 81 / 100;
        int near_y = y >= STAT_H * 5 / 100 && y < STAT_H * 90 / 100;
        for (int x = 0; x < STAT_W; x++) {
            int col = x * AWC_W / STAT_W;
            int v = s->hist_y[row][col] >> FRAC;
            sum += s->ref[v];
            if (in_y && x >= STAT_W / 4 && x < STAT_W * 3 / 4) {
                centre += s->ref[v];
                linear += v;
                n++;
            }
            if (near_y && x >= STAT_W / 10 && x < STAT_W * 9 / 10) {
                searched++;
                if (is_skin(v, s->hist_u[row][col / 2] >> FRAC, s->hist_v[row][col / 2] >> FRAC)) {
                    skin_ref += s->ref[v];
                    skin_linear += v;
                    skin++;
                }
            }
        }
        rows[y] = (float)sum / STAT_W;
    }
    centre /= n;
    linear /= n;
    float share = (float)skin / searched;
    /* Fade in from 3% to 8% so one stray object does not take over. */
    float want = share > 0.60f ? 0.0f : FACE_MAX * ramp(share, 0.03f, 0.08f);
    s->face += (want - s->face) * 0.05f;
    if (skin) {
        centre += (skin_ref / skin - centre) * s->face;
        linear += (skin_linear / skin - linear) * s->face;
    }
    st->luma = centre;
```

Akhir fungsi menjadi `return linear / 255.0f;`. Perhitungan `banding`, `motion`, dan `noise` tidak berubah. `ramp()` harus sudah dideklarasikan sebelum fungsi ini.

- [ ] **Step 3: Tulis test**

Di `test_dsp.c`, dengan look `AWC_BRIGHT` dan 80 frame per kasus:

| Adegan | Harapan |
|---|---|
| Latar 200 netral, kotak tengah 25% lebar berisi Y=70, U=110, V=150 | `st.lift` lebih besar daripada adegan sama dengan kotak netral (U=V=128) |
| Seluruh gambar berwarna kulit | `st.luma` sama dengan versi netral, toleransi 1 |
| Tanpa warna kulit | `st.luma` sama dengan sebelum task ini |

- [ ] **Step 4: Periksa dan commit**

```bash
git commit -am "feat(native): weight metering towards skin"
```

---

## Task 13: Denoise adaptif dan transisi mulus

**Files:**
- Modify: `native/awc_dsp.c`
- Test: `native/tests/test_dsp.c`

**Idenya:** `LOOKS` menjadi titik awal, lalu kekuatan denoise dan sharpening mengikuti `s->visible` dari frame sebelumnya. Cahaya menengah mendapat setelan menengah.

| Noise terlihat | Denoise temporal | Sharpening |
|---|---|---|
| rendah (<= 1.5) | lebih ringan, gerakan lebih responsif | sedikit lebih kuat |
| tinggi (>= 6) | paling kuat | dikurangi, ambang noise dinaikkan |

- [ ] **Step 1: Parameter adaptif**

Tambah `float alpha;` dan `int settle;` ke `struct awc_state`.

```c
/* Move the look's constants with the measured noise. */
static look_params adapt(awc_state *s)
{
    look_params q = LOOKS[s->look];
    if (s->look == AWC_OFF) {
        s->alpha = 1.0f;
        return q;
    }
    float n = ramp(s->visible, 1.5f, 6.0f);
    s->alpha = clampf(q.alpha_min * (1.5f - n), 0.08f, 0.40f);
    q.sharpen = (int)(q.sharpen * (1.2f - 0.8f * n));
    q.core = (int)lrintf(q.core * (0.7f + 1.3f * n));
    return q;
}
```

Di awal `awc_process()`, ganti `const look_params *p = &LOOKS[s->look];`:

```c
    const look_params q = adapt(s), *p = &q;
```

Di `measure_blocks()`, ganti `LOOKS[s->look].alpha_min` dengan `s->alpha`.

- [ ] **Step 2: Transisi saat ganti profile**

Ganti exposure mengubah kecerahan seluruh gambar sekaligus. Tanpa penanganan, semua blok dianggap bergerak (noise muncul sesaat) dan tone curve butuh beberapa detik untuk menyusul. Di akhir `awc_set_look()`:

```c
    s->settle = 20; /* frames in which the exposure change can arrive */
```

Fungsi baru, dipanggil tepat sebelum `measure_blocks()`:

```c
/* After an exposure change, scale history to the new brightness so the
 * temporal filter keeps working instead of starting again. */
static void match_history(awc_state *s, const awc_image *in)
{
    int64_t cur = 0, old = 0;
    for (int y = 4; y < AWC_H; y += 8)
        for (int x = 4; x < AWC_W; x += 8) {
            cur += in->y[(size_t)y * in->y_stride + x];
            old += s->hist_y[y][x];
        }
    float ratio = old ? (float)(cur << FRAC) / old : 1.0f;
    if (fabsf(ratio - 1.0f) < 0.04f) return;
    int32_t r = (int32_t)(clampf(ratio, 0.5f, 2.0f) * 4096.0f);
    for (int y = 0; y < AWC_H; y++)
        for (int x = 0; x < AWC_W; x++) {
            int32_t v = (s->hist_y[y][x] * r) >> 12;
            s->hist_y[y][x] = (int16_t)(v > (255 << FRAC) ? 255 << FRAC : v);
        }
}
```

```c
        if (s->settle > 0) match_history(s, in);
        measure_blocks(s, in);
```

Tone curve menyusul lebih cepat hanya selama masa transisi:

```c
    float rate = s->settle > 0 ? 0.35f : 0.05f;
    s->lift = s->lift < 0.0f ? want : s->lift + (want - s->lift) * rate;
    if (s->settle > 0) s->settle--;
```

- [ ] **Step 3: Tulis test**

| Kasus | Harapan |
|---|---|
| 40 frame `fill(60, 1)` vs `fill(60, 8)`, look sama | Noise output kasus kedua turun minimal 60% dari frame pertamanya |
| 40 frame level 70, `awc_set_look(DIM)`, lalu level 90, noise 5 | Pada frame ke-3 setelah perubahan, `luma_std()` < 1.5x nilai sebelum perubahan |
| Kasus yang sama | Rata-rata output frame ke-15 berbeda < 10 level dari frame ke-60 |

- [ ] **Step 4: Periksa dan commit**

```bash
git commit -am "feat(native): adapt denoise to noise and smooth mode changes"
```

---

## Task 14: Local tone mapping

**Files:**
- Modify: `native/awc_dsp.c`
- Test: `native/tests/test_dsp.c`

**Idenya:** tone curve global membuat subjek terang; langkah ini menerangkan area yang lebih gelap dari subjek dan menahan area yang lebih terang, misalnya jendela.

**Soal halo:** halo berasal dari algoritmanya, bukan dari ukuran sensor, jadi sensor kecil tidak mencegahnya. Yang membuatnya aman di sini adalah peta yang sangat halus (radius sekitar 100 piksel) dan batas penguatan yang kecil. Karena itu radius dan batas di bawah **jangan** diperbesar sekaligus.

- [ ] **Step 1: Buat peta per blok**

Tambah `float local[BH][BW];` dan `int have_local;` ke `struct awc_state`; set `have_local = 0` di `awc_reset()`.

```c
#define LOCAL_STRENGTH 0.6f
#define LOCAL_UP 0.35f    /* most extra brightening */
#define LOCAL_DOWN 0.30f  /* most darkening of bright areas */
#define LOCAL_RADIUS 6    /* blocks; two passes reach about 100 pixels */

static void blur_line(const float *in, float *out, int n, int step)
{
    float sum = 0;
    for (int i = -LOCAL_RADIUS; i <= LOCAL_RADIUS; i++) sum += in[clampi(i, n) * step];
    for (int i = 0; i < n; i++) {
        out[i * step] = sum / (2 * LOCAL_RADIUS + 1);
        sum += in[clampi(i + LOCAL_RADIUS + 1, n) * step] - in[clampi(i - LOCAL_RADIUS, n) * step];
    }
}

/* Per-block gain change: positive = brighten, negative = hold back. */
static void build_local(awc_state *s, float mean)
{
    static _Thread_local float a[BH][BW], b[BH][BW];
    for (int y = 0; y < BH; y++)
        for (int x = 0; x < BW; x++) {
            const int16_t *r0 = &s->hist_y[y * BLOCK + 2][x * BLOCK];
            const int16_t *r1 = &s->hist_y[y * BLOCK + 6][x * BLOCK];
            a[y][x] = (r0[2] + r0[6] + r1[2] + r1[6]) / (4.0f * 255.0f * (1 << FRAC));
        }
    for (int pass = 0; pass < 2; pass++) {
        for (int y = 0; y < BH; y++) blur_line(a[y], b[y], BW, 1);
        for (int x = 0; x < BW; x++) blur_line(&b[0][x], &a[0][x], BH, BW);
    }
    /* Do not brighten shadows that would only show noise. */
    float up = LOCAL_UP * (1.0f - ramp(s->visible, 4.0f, 9.0f));
    float rate = s->have_local ? 0.2f : 1.0f;
    for (int y = 0; y < BH; y++)
        for (int x = 0; x < BW; x++) {
            float e = LOCAL_STRENGTH * (mean - a[y][x]) / (mean + a[y][x] + 0.02f);
            s->local[y][x] += (clampf(e, -LOCAL_DOWN, up) - s->local[y][x]) * rate;
        }
    s->have_local = 1;
}
```

- [ ] **Step 2: Terapkan ke luma**

Kurvanya `y' = y + g * y * (1 - y)`: hitam dan putih tidak bergerak, dan urutan terang-gelap tetap terjaga selama `|g| < 1`.

```c
/* luma: limited range 16..235. gain: Q8, already interpolated to pixels. */
static void local_row(uint8_t *restrict luma, const int16_t *restrict gain)
{
    for (int x = 0; x < AWC_W; x++) {
        int32_t y = luma[x] - 16;
        y = y < 0 ? 0 : y > 219 ? 219 : y;
        int32_t d = y * (219 - y) * gain[x];       /* at most about 1.1 million */
        luma[x] = (uint8_t)(16 + y + ((d * 1197 + (1 << 25)) >> 26)); /* / (219 * 256) */
    }
}
```

Di `awc_process()`, setelah loop yang mengisi `s->luma` dan **sebelum** loop `finish_row`:

```c
    if (s->look != AWC_OFF) {
        int16_t blocks[2][BW], rows[2][AWC_W], gain[AWC_W];
        int top = -1;
        build_local(s, mean);
        for (int y = 0; y < AWC_H; y++) {
            int q8 = 2 * y + 1 - BLOCK;
            int b = q8 < 0 ? 0 : q8 / (2 * BLOCK), f = q8 < 0 ? 0 : q8 % (2 * BLOCK);
            if (b != top) {
                int next = b + 1 < BH ? b + 1 : b;
                for (int x = 0; x < BW; x++) {
                    blocks[0][x] = (int16_t)lrintf(s->local[b][x] * 256.0f);
                    blocks[1][x] = (int16_t)lrintf(s->local[next][x] * 256.0f);
                }
                expand_weights(blocks[0], rows[0]);
                expand_weights(blocks[1], rows[1]);
                top = b;
            }
            for (int x = 0; x < AWC_W; x++)
                gain[x] = (int16_t)(rows[0][x] + (((rows[1][x] - rows[0][x]) * f) >> 4));
            local_row(s->luma[y], gain);
        }
    }
```

Urutannya wajib: tone global -> lokal -> koreksi merah -> sharpening. Koreksi merah membaca `s->luma`, jadi otomatis memakai hasil lokal.

- [ ] **Step 3: Tulis test**

| Adegan | Harapan |
|---|---|
| Separuh kiri 40, separuh kanan 200 | Selisih rata-rata kiri-kanan lebih kecil daripada dengan `LOCAL_STRENGTH` 0 |
| Gradasi horizontal 0-255 | Output tidak pernah turun lebih dari 2 level dari kiri ke kanan |
| Gambar rata level 100 | Selisih output antarpiksel <= 1 |
| `AWC_OFF` | `test_off_only_converts_range` tetap lolos |

Untuk membandingkan dengan strength 0 tanpa menambah API, simpan rata-rata yang diharapkan dari `awc_tone()` sebagai pembanding.

- [ ] **Step 4: Periksa kecepatan dan commit**

```bash
ffmpeg -v error -f lavfi -i testsrc2=s=1280x720:r=25:d=4 -pix_fmt yuvj422p -c:v mjpeg -q:v 4 -f mjpeg - | native/awc-engine filter dim > /dev/null
git commit -am "feat(native): add local tone mapping"
```

Hasil yang diharapkan di laptop Advan: `decode_ms` + `process_ms` di bawah 10. Kalau lebih, laporkan sebelum lanjut.

---

## Task 15: Kalibrasi dan verifikasi Bagian B

**Files:**
- Modify: `advan_workplus_backend.py` (konstanta saja), bila perlu `native/awc_dsp.c`

**Butuh pengguna** dan izin rekam yang sama dengan Task 7.

- [ ] **Step 1: Rekam pasangan cahaya**

Di tiga kondisi cahaya (redup, menengah, terang), rekam `hd25` **dan** `hd15` berurutan dengan perintah Task 7 Step 1. Laptop, objek, dan cahaya tidak boleh berubah di antara dua rekaman. Beri nama `light1_hd25.mjpeg`, `light1_hd15.mjpeg`, dan seterusnya. Terakhir, tutup lensa rapat dan rekam `black_hd25.mjpeg` dan `black_hd15.mjpeg`.

- [ ] **Step 2: Ambil angka**

```bash
for f in ~/awc-baseline/{light?,black}_hd??.mjpeg; do
  look=bright; case "$f" in *hd15*) look=dim ;; esac
  echo "$(basename "$f") $(native/awc-engine filter $look < "$f" 2>&1 >/dev/null)"
done
```

- [ ] **Step 3: Isi konstanta**

1. `BLACK_LEVEL[lane]` = `_camera_level(luma rekaman black, lane)`.
2. Dengan `RESPONSE["dim"]` sementara 1.0, hitung `light_index(luma hd15, "hd15") / light_index(luma hd25, "hd25")` untuk ketiga pasangan. Rata-ratanya menjadi `RESPONSE["dim"]`.
3. Kalau ketiga rasio berbeda lebih dari 10%, asumsi gamma 2.2 tidak cocok. Coba pangkat 1.8 dan 2.6 di `light_index`, lalu pilih yang rasionya paling seragam.
4. `dim_enter` dan `dim_exit` diletakkan di antara ruangan yang menurut pengguna harus 15 fps dan yang harus 25 fps; `dark` sekitar 15% di bawah `dim_enter`.
5. `NOISE_LIMIT` = nilai `visible` pada cahaya paling redup yang gambarnya masih bisa diterima pengguna di 25 fps.

Setelah itu perbarui angka di test Task 10 dan 11, lalu jalankan semua test.

- [ ] **Step 4: Uji mode auto**

Pasang ulang, pakai `--mode auto`, lalu pantau:

```bash
watch -n 1 "advan-workplus-camera status --json | python3 -c \"import json,sys; d=json.load(sys.stdin); print(d.get('label'), d.get('light_index'), d.get('visible'), d.get('measured_fps'))\""
```

- [ ] Cahaya tetap selama 5 menit di tiap kondisi: mode berubah paling banyak satu kali.
- [ ] Lampu dimatikan lalu dinyalakan: 25 -> 15 -> 25 fps, masing-masing dalam 5 detik.
- [ ] Ganti baju atau latar gelap ke terang dengan lampu tetap: mode tidak berubah.
- [ ] Wajah masuk dan keluar dari gambar: kecerahan berubah halus.
- [ ] Mode berpindah: tidak ada kilatan atau lonjakan kecerahan yang mengganggu.

- [ ] **Step 5: Uji 10 fps**

```bash
advan-workplus-camera mode 10
sleep 8
advan-workplus-camera status
```

Hasil yang diharapkan: FPS terukur 9.5-10.5. Kalau kamera menolak exposure 1000 atau FPS tidak sesuai, berhenti dan laporkan; jangan mengganti angkanya sendiri. Kembalikan dengan `advan-workplus-camera mode auto`.

- [ ] **Step 6: Uji backlight**

Duduk membelakangi jendela atau lampu. Bandingkan rekaman yang sama dengan `LOCAL_STRENGTH` 0 dan 0.6, lalu minta pengguna memilih.

| Gejala | Konstanta | Perubahan |
|---|---|---|
| Ada lingkaran terang atau gelap di sekitar kepala | `LOCAL_UP`, `LOCAL_DOWN` | turunkan 0.10 |
| Wajah masih gelap saat backlight | `FACE_MAX` | naikkan 0.10, maksimum 0.7 |
| Gambar tampak datar | `LOCAL_STRENGTH` | turunkan 0.15 |
| Bayangan berbintik | `LOCAL_UP` | turunkan 0.10 |
| Kecerahan berubah saat benda krem masuk gambar | `FACE_MAX` | turunkan 0.15 |

- [ ] **Step 7: Verifikasi akhir**

Ulangi Task 7 Step 2, 4, dan 6 serta Task 8 Step 8. Semua target penerimaan di Bagian 0 tetap berlaku. Kalau CPU melewati target, matikan satu per satu mulai dari Task 14, lalu laporkan penyebabnya.

- [ ] **Step 8: Commit dan laporkan**

```bash
git commit -am "fix(auto): calibrate light and noise limits on device"
```

Laporkan konstanta hasil kalibrasi, angka CPU dan FPS, serta poin yang tidak lolos. Jangan push tanpa diminta.

---

## Kembali ke pipeline lama

Tanpa mengubah kode:

```bash
advan-workplus-camera stop
ADVPW_CAMERA_ENGINE=ffmpeg advan-workplus-camera start
```

Permanen: hapus `~/.local/share/advan-workplus-camera/awc-engine`, lalu jalankan ulang aplikasi. Installer akan membuatnya lagi pada pemasangan berikutnya.

## Risiko yang diketahui

| Risiko | Penanganan |
|---|---|
| Noise webcam asli berbeda dari video sintetis | Task 7 Step 2 mengukur ulang; Step 7 menyetel. |
| Kamera mengirim MJPEG selain 4:2:2 atau 4:2:0 | Semua frame ditolak; setelah 5 detik muncul `error kamera tidak mengirim frame`. Pakai FFmpeg dan laporkan. |
| Area bergerak tetap lebih berbintik daripada area diam | Batas fisik metode ini. Blur 3x3 terbatas menguranginya. |
| Warna cahaya berubah cepat dengan kecerahan sama | Warna menyusul bertahap, sekitar 1 detik di low light. |
| Benda berwarna mirip kulit mengubah kecerahan | Bobot dibatasi 50% dan berubah perlahan (Task 12). |
| Halo di sekitar kepala | Peta halus dan batas penguatan kecil; disetel di Task 15 Step 6. |
| Gerakan patah di 10 fps, dan menetap sampai sesi selesai bila aktif otomatis | Diterima pengguna. Pilih ulang profile tidak membatalkannya; hentikan lalu mulai lagi kamera virtual (`stop`, lalu `start`). |
| Ruangan "gelap" dan "terang" hanya berbeda sekitar 12% | Jarak aman melebar otomatis saat mode bolak-balik (Task 10). |
| Binary dipindah ke CPU lain | Bisa crash karena `-march=native`. Jalankan ulang `install.sh` di mesin itu. |
