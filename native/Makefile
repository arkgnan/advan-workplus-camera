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
