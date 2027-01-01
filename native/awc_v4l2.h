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
