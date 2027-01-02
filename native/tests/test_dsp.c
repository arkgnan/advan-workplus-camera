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

static double luma_mean(void)
{
    double sum = 0;
    for (size_t i = 0; i < sizeof out; i += 2) sum += out[i];
    return sum / (sizeof out / 2);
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

static void test_scene_aware_tone_targets(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_DIM);
    for (int f = 0; f < 40; f++) {
        fill(85, 0);
        awc_process(s, &im, out, &st);
    }
    float fixed_dim = awc_lift_for((85.0f / 255.0f - 0.03f) / 0.97f, 0.54f, 1.6f);
    CHECK(st.luma < 118.0f && st.lift < fixed_dim - 0.02f,
          "dark dim scene luma %.1f lift %.3f fixed %.3f", st.luma, st.lift, fixed_dim);
    awc_destroy(s);

    s = awc_create();
    awc_set_look(s, AWC_BRIGHT);
    for (int f = 0; f < 40; f++) {
        fill(60, 0);
        awc_process(s, &im, out, &st);
    }
    CHECK(st.luma < 90.0f && st.lift > 1.2f,
          "dark bright scene luma %.1f lift %.3f", st.luma, st.lift);
    awc_destroy(s);
}

static void test_local_tone(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_BRIGHT);
    fill(40, 0);
    for (int y = 0; y < AWC_H; y++) memset(Y + y * AWC_W + AWC_W / 2, 200, AWC_W / 2);
    awc_process(s, &im, out, &st);
    double left = 0, right = 0;
    for (int y = 300; y < 400; y++)
        for (int x = 100; x < 500; x++) {
            left += out[2 * (y * AWC_W + x)];
            right += out[2 * (y * AWC_W + x + 680)];
        }
    double global_left = 16 + 219 * awc_tone((40 / 255.0f - 0.02f) / 0.98f, st.lift);
    double global_right = 16 + 219 * awc_tone((200 / 255.0f - 0.02f) / 0.98f, st.lift);
    CHECK((right - left) / 40000 < global_right - global_left - 1,
          "local difference %.2f global %.2f", (right - left) / 40000, global_right - global_left);

    awc_reset(s);
    for (int y = 0; y < AWC_H; y++)
        for (int x = 0; x < AWC_W; x++) Y[y * AWC_W + x] = (uint8_t)(x * 255 / (AWC_W - 1));
    awc_process(s, &im, out, &st);
    int worst = 0;
    for (int x = 1; x < AWC_W; x++) {
        int drop = (int)out[2 * (360 * AWC_W + x - 1)] - out[2 * (360 * AWC_W + x)];
        if (drop > worst) worst = drop;
    }
    CHECK(worst <= 2, "gradient maximum drop %d", worst);

    awc_reset(s);
    fill(100, 0);
    awc_process(s, &im, out, &st);
    int lo = 255, hi = 0;
    for (size_t i = 0; i < sizeof out; i += 2) {
        if (out[i] < lo) lo = out[i];
        if (out[i] > hi) hi = out[i];
    }
    CHECK(hi - lo <= 1, "flat frame range %d..%d", lo, hi);
    awc_destroy(s);
}

static void test_dim_local_tone_lifts_shadows_without_lifting_highlights(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_DIM);
    fill(40, 0);
    for (int y = 0; y < AWC_H; y++)
        memset(Y + y * AWC_W + AWC_W / 2, 200, AWC_W / 2);
    awc_process(s, &im, out, &st);
    double shadow = 0, highlight = 0;
    for (int y = 300; y < 400; y++)
        for (int x = 100; x < 500; x++) {
            shadow += out[2 * (y * AWC_W + x)];
            highlight += out[2 * (y * AWC_W + x + 680)];
        }
    float global_shadow = 16 + 219 * awc_tone((40.0f / 255.0f - 0.03f) / 0.97f, st.lift);
    float global_highlight = 16 + 219 * awc_tone((200.0f / 255.0f - 0.03f) / 0.97f, st.lift);
    CHECK(shadow / 40000 > global_shadow + 2,
          "dim shadow %.2f should exceed global %.2f", shadow / 40000, global_shadow);
    CHECK(highlight / 40000 <= global_highlight + 2,
          "highlight %.2f should not exceed global %.2f", highlight / 40000, global_highlight);
    awc_destroy(s);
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

static float visible_after_noise(int amplitude)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_BRIGHT);
    for (int f = 0; f < 40; f++) {
        fill(60, amplitude);
        awc_process(s, &im, out, &st);
    }
    float visible = st.visible;
    awc_destroy(s);
    return visible;
}

static void test_visible_noise_tracks_noise(void)
{
    float low = visible_after_noise(1);
    float high = visible_after_noise(6);
    CHECK(high > low, "visible low %.2f high %.2f", low, high);
}

static void test_adaptive_noise(void)
{
    double first[2], last[2];
    awc_image im = image();
    for (int i = 0; i < 2; i++) {
        awc_state *s = awc_create();
        awc_stats st;
        awc_set_look(s, AWC_DIM);
        for (int f = 0; f < 40; f++) {
            fill(60, i ? 8 : 1);
            awc_process(s, &im, out, &st);
            if (f == 0) first[i] = luma_std();
        }
        last[i] = luma_std();
        awc_destroy(s);
    }
    CHECK(last[1] < first[1] * 0.4, "high noise first %.2f last %.2f", first[1], last[1]);
    CHECK(last[0] < first[0], "low noise first %.2f last %.2f", first[0], last[0]);
}

static void test_exposure_transition(void)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    double before_std = 0, before_mean = 0, third_std = 0, after_mean = 0;
    for (int f = 0; f < 40; f++) {
        fill(70, 5); /* nonzero reference noise for transition comparison */
        awc_process(s, &im, out, &st);
        if (f == 14) before_mean = luma_mean();
        if (f == 39) before_std = luma_std();
    }
    awc_set_look(s, AWC_DIM);
    for (int f = 0; f < 20; f++) {
        fill(90, 5);
        awc_process(s, &im, out, &st);
        if (f == 2) third_std = luma_std();
        if (f == 19) after_mean = luma_mean();
    }
    CHECK(third_std < before_std * 1.5, "before %.2f third %.2f", before_std, third_std);
    CHECK(fabs(after_mean - before_mean) > 10, "frame 15 %.2f frame 60 %.2f", before_mean, after_mean);
    awc_destroy(s);
}

static float lift_for_skin_box(int skin_box)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_BRIGHT);
    for (int f = 0; f < 80; f++) {
        fill(200, 0);
        if (skin_box) {
            for (int y = 180; y < 540; y++) memset(Y + y * AWC_W + 480, 70, 320);
            for (int y = 180; y < 540; y++) {
                memset(U + y * AWC_CW + 240, 110, 160);
                memset(V + y * AWC_CW + 240, 150, 160);
            }
        }
        awc_process(s, &im, out, &st);
    }
    awc_destroy(s);
    return st.lift;
}

static float luma_for_full_color(int skin_color)
{
    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_BRIGHT);
    for (int f = 0; f < 80; f++) {
        fill(100, 0);
        if (skin_color) { memset(U, 110, sizeof U); memset(V, 150, sizeof V); }
        awc_process(s, &im, out, &st);
    }
    awc_destroy(s);
    return st.luma;
}

static void test_skin_metering_80_frames(void)
{
    float plain_lift = lift_for_skin_box(0);
    float skin_lift = lift_for_skin_box(1);
    CHECK(skin_lift > plain_lift, "plain lift %.3f skin lift %.3f", plain_lift, skin_lift);

    float neutral_luma = luma_for_full_color(0);
    float skin_luma = luma_for_full_color(1);
    CHECK(fabsf(skin_luma - neutral_luma) <= 1.0f, "neutral %.1f skin %.1f", neutral_luma, skin_luma);

    awc_state *s = awc_create();
    awc_stats st;
    awc_image im = image();
    awc_set_look(s, AWC_BRIGHT);
    for (int f = 0; f < 80; f++) {
        fill(90, 0);
        awc_process(s, &im, out, &st);
    }
    float v = 1.03f * (90.0f / 255.0f - 0.5f) + 0.5f;
    v = v <= 0.0f ? 0.0f : v * 0.15f + powf(v, 1.0f / 1.45f) * 0.85f;
    CHECK(fabsf(st.luma - v * 255.0f) <= 1.0f, "no-skin %.1f expected %.1f", st.luma, v * 255.0f);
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
    test_scene_aware_tone_targets();
    test_local_tone();
    test_dim_local_tone_lifts_shadows_without_lifting_highlights();
    test_off_only_converts_range();
    test_still_noise_is_reduced();
    test_motion_has_no_trail();
    test_stats_match_controller_scale();
    test_visible_noise_tracks_noise();
    test_adaptive_noise();
    test_exposure_transition();
    test_skin_metering_80_frames();
    test_red_correction_band();
    test_extremes_stay_in_range();
    test_jpeg(TJSAMP_422);
    test_jpeg(TJSAMP_420);
    puts(failures ? "FAILED" : "OK");
    return failures != 0;
}
