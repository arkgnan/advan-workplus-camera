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
#define FACE_MAX 0.5f
#define LOCAL_STRENGTH 0.68f
#define LOCAL_UP 0.42f    /* most extra brightening */
#define LOCAL_DOWN 0.38f  /* most darkening of bright areas */
#define LOCAL_RADIUS 6    /* blocks; two passes reach about 100 pixels */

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
    [AWC_DIM]    = {0.12f, 0.03f, 0.54f, 1.6f, 0.95f, 7.5f, -18.0f, 230, 0, 1.08f, 1.55f},
};

struct awc_state {
    int16_t hist_y[AWC_H][AWC_W];
    int16_t hist_u[AWC_H][AWC_CW];
    int16_t hist_v[AWC_H][AWC_CW];
    uint8_t luma[AWC_H][AWC_W];          /* toned luma before sharpening */
    int16_t weight[BH][BW];              /* Q15 temporal weight per block */
    int16_t weight_row[2][AWC_W];        /* horizontally expanded weights */
    float local[BH][BW];
    float noise[BINS];
    float visible;
    float alpha;
    float face;
    uint8_t tone[TONE_SIZE];
    uint8_t ref[256];
    int16_t skin[256];                   /* Q8 red-correction weight by output luma */
    float rows[STAT_H];
    float lift, built_lift;
    int have_history, have_rows, have_local, look_dirty, settle;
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
    s->have_history = s->have_rows = s->have_local = 0;
    s->lift = -1.0f;
    s->visible = 0.0f;
    s->face = 0.0f;
    for (int i = 0; i < BINS; i++) s->noise[i] = 2.0f;
}

static void build_skin_curve(awc_state *s, float band)
{
    for (int i = 0; i < 256; i++) {
        float l = i / 255.0f * band;
        float w = clampf((l - 0.333f) * 4.0f + 0.5f, 0.0f, 1.0f)
                * clampf((0.667f - l) * 4.0f + 0.5f, 0.0f, 1.0f);
        s->skin[i] = (int16_t)(w * 256.0f + 0.5f);
    }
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
    }
    build_skin_curve(s, SKIN_BAND);
    s->settle = 20; /* frames in which the exposure change can arrive */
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
    float strength = s->look == AWC_DIM ? 1.6f : LOCAL_STRENGTH;
    float max_up = s->look == AWC_DIM ? 0.80f : LOCAL_UP;
    float up = max_up * (1.0f - ramp(s->visible, 4.0f, 9.0f));
    float rate = s->have_local ? 0.2f : 1.0f;
    /* Refresh old gain after large motion so a vanished object leaves no tone ghost. */
    int moving = 0;
    for (int y = 0; y < BH; y++)
        for (int x = 0; x < BW; x++) moving += s->weight[y][x] > ONE_Q15 * 9 / 10;
    if (moving > 16) rate = 1.0f;
    for (int y = 0; y < BH; y++)
        for (int x = 0; x < BW; x++) {
            float e = strength * (mean - a[y][x]) / (mean + a[y][x] + 0.02f);
            s->local[y][x] += (clampf(e, -LOCAL_DOWN, up) - s->local[y][x]) * rate;
        }
    s->have_local = 1;
}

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

static int is_skin(int y, int u, int v)
{
    return y > 30 && y < 245 && u >= 77 && u <= 127 && v >= 133 && v <= 173;
}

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

    float lo = s->alpha;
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

/* luma: limited range 16..235. gain: Q8, already interpolated to pixels. */
static void local_row(uint8_t *restrict luma, const int16_t *restrict gain)
{
    for (int x = 0; x < AWC_W; x++) {
        int32_t y = luma[x] - 16;
        y = y < 0 ? 0 : y > 219 ? 219 : y;
        int32_t d = y * (219 - y) * gain[x];
        luma[x] = (uint8_t)(16 + y + ((d * 1197 + (1 << 25)) >> 26));
    }
}

static int is_skin(int y, int u, int v);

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
    for (int y = 2; y < STAT_H - 2; y++) {
        float t = rows[y] - (rows[y - 2] + rows[y - 1] + rows[y] + rows[y + 1] + rows[y + 2]) / 5.0f;
        res += t * t;
    }
    for (int y = 0; y < STAT_H; y++) change += fabsf(rows[y] - s->rows[y]);
    centre /= n;
    linear /= n;
    float share = (float)skin / searched;
    float want = share > 0.60f ? 0.0f : FACE_MAX * ramp(share, 0.03f, 0.08f);
    s->face += (want - s->face) * 0.05f;
    if (skin) {
        centre += (skin_ref / skin - centre) * s->face;
        linear += (skin_linear / skin - linear) * s->face;
    }
    st->luma = centre;
    st->banding = sqrtf(res / (STAT_H - 4));
    st->motion = s->have_rows ? change / STAT_H : 0.0f;
    float noise = 0;
    for (int b = 0; b < BINS; b++) noise += s->noise[b];
    st->noise = noise / BINS;
    memcpy(s->rows, rows, sizeof rows);
    s->have_rows = 1;
    return linear / 255.0f;
}

/* Noise at the subject's brightness, as the viewer sees it after the tone curve. */
static float visible_noise(const awc_state *s, float mean, float black)
{
    float x = clampf((mean - black) / (1.0f - black), 0.0f, 1.0f);
    float d = 1.0f + s->lift * x;
    float slope = (1.0f + s->lift) / (d * d) / (1.0f - black);
    int bin = clampi((int)(mean * 255.0f * BINS / 256.0f), BINS);
    return s->noise[bin] * slope * 219.0f / 255.0f;
}

/* ---- frame ------------------------------------------------------------------- */

void awc_process(awc_state *s, const awc_image *in, uint8_t *yuyv, awc_stats *stats)
{
    look_params q = adapt(s), *p = &q;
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
        if (s->settle > 0) match_history(s, in);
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
    if (s->look == AWC_DIM) {
        /* In a dark, backlit scene, soften the lift and move red correction
         * onto face midtones; keep the lit low-light look nearly unchanged. */
        float dark = 1.0f - ramp(stats->luma, 118.0f, 130.0f);
        p->target -= 0.045f * dark;
        p->shift_v += 18.0f * dark;
        build_skin_curve(s, SKIN_BAND - 0.70f * dark);
    } else if (s->look == AWC_BRIGHT) {
        /* Lift dark backlit scenes without changing the well-lit endpoint. */
        float dark = 1.0f - ramp(stats->luma, 80.0f, 90.0f);
        p->max_lift += 0.45f * dark;
    }
    float want = awc_lift_for((mean - p->black) / (1.0f - p->black), p->target, p->max_lift);
    /* Follow exposure promptly during transitions; avoid pumping afterward. */
    float rate = s->settle > 0 ? 0.35f : 0.05f;
    s->lift = s->lift < 0.0f ? want : s->lift + (want - s->lift) * rate;
    if (s->settle > 0) s->settle--;
    s->visible += (visible_noise(s, mean, p->black) - s->visible) * 0.1f;
    stats->visible = s->visible;
    if (s->look_dirty || fabsf(s->lift - s->built_lift) > 0.004f) build_tone(s);
    stats->lift = s->lift;

    for (int y = 0; y < AWC_H; y++)
        for (int x = 0; x < AWC_W; x++)
            s->luma[y][x] = s->tone[s->hist_y[y][x] >> TONE_SHIFT];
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
    for (int y = 0; y < AWC_H; y++) {
        int16_t skin[AWC_CW];
        for (int x = 0; x < AWC_CW; x++) skin[x] = s->skin[s->luma[y][2 * x]];
        finish_row(yuyv + (size_t)y * AWC_W * 2, s->luma[clampi(y - 1, AWC_H)], s->luma[y],
                   s->luma[clampi(y + 1, AWC_H)], s->hist_u[y], s->hist_v[y], skin, p);
    }
#undef YROW
#undef CROW
}
