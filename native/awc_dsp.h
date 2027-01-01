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
    float visible; /* noise at subject brightness, after tone-curve gain */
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
