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
