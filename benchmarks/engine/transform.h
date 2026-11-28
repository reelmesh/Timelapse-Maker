#pragma once
#include <cmath>
#include <cstddef>
#include <cstdint>

#ifdef __CUDACC__
#define PIXEL_HD __host__ __device__
#elif defined(__HIPCC__)
#define PIXEL_HD __host__ __device__
#else
#define PIXEL_HD
#endif

// Assessment kernel: inverse radial mapping, center crop, bilinear RGB8 sampling.
// Color management and production resampling quality are outside this kernel.
PIXEL_HD inline void pixel(const uint8_t* input, uint8_t* output, int sw, int sh,
                           int dw, int dh, int x, int y) {
    const float nx = (float(x) + 0.5f) / float(dw) * 2.0f - 1.0f;
    const float ny = (float(y) + 0.5f) / float(dh) * 2.0f - 1.0f;
    const float radial = 1.0f + 0.025f * (nx * nx + ny * ny);
    const float fx = fminf(float(sw - 2), fmaxf(0.0f, (nx * radial * 0.45f + 0.5f) * float(sw) - 0.5f));
    const float fy = fminf(float(sh - 2), fmaxf(0.0f, (ny * radial * 0.45f + 0.5f) * float(sh) - 0.5f));
    const int ix = int(fx), iy = int(fy);
    const float ax = fx - float(ix), ay = fy - float(iy);
    const size_t a = (size_t(iy) * sw + ix) * 3;
    const size_t b = a + size_t(sw) * 3;
    const size_t dest = (size_t(y) * dw + x) * 3;
    for (int c = 0; c < 3; ++c) {
        const float upper = float(input[a+c]) * (1.0f-ax) + float(input[a+3+c]) * ax;
        const float lower = float(input[b+c]) * (1.0f-ax) + float(input[b+3+c]) * ax;
        output[dest+c] = uint8_t(upper * (1.0f-ay) + lower * ay + 0.5f);
    }
}
