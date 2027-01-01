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
