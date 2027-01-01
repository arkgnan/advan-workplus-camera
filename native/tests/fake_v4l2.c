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
