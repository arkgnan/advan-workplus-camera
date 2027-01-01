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
