/* Camera engine process.
 *
 *   awc-engine info                     print build info
 *   awc-engine filter bright|dim|off    MJPEG on stdin -> YUYV on stdout (tests, tuning)
 *   awc-engine serve LOOPBACK SLATE     long-running; controlled by lines on stdin
 *
 * serve commands: "open DEVICE LOOK", "look LOOK", "close", "quit"
 * serve replies : "ready", "opened", "closed", "error TEXT",
 *                 "stat TIME LUMA BANDING MOTION NOISE LIFT VISIBLE" (one per frame)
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
    printf("stat %.4f %.2f %.3f %.3f %.2f %.3f %.2f\n", e->last_frame, st.luma, st.banding,
           st.motion, st.noise, st.lift, st.visible);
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
            "noise=%.2f lift=%.2f visible=%.2f\n", frames, bad, frames ? decode * 1e3 / frames : 0.0,
            frames ? process * 1e3 / frames : 0.0, st.luma, st.banding, st.noise, st.lift, st.visible);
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
