#include <stdint.h>
#ifndef PTM_WEIGHT_DEFINED
struct Weight {
    int index;
    float value;
};
#endif
// Correct before spatial filtering; keep the same float accumulation and 16-bit output.
extern "C" __global__ void horizontal_exposure(const uint8_t *input, float *temp, int sw, int sh,
                                               int dw, int ch, int y0, const int *offsets,
                                               const Weight *weights, const uint16_t *lookup) {
    int x = blockIdx.x * blockDim.x + threadIdx.x, y = blockIdx.y * blockDim.y + threadIdx.y, c = blockIdx.z;
    if (x >= dw || y >= ch)
        return;
    float value = 0;
    for (int i = offsets[x]; i < offsets[x + 1]; ++i) {
        auto pixel = input + (size_t(y + y0) * sw + weights[i].index) * 6 + ((c + 1) % 3) * 2;
        unsigned component = (unsigned(pixel[0]) << 8) | pixel[1];
        value += lookup[component] * weights[i].value;
    }
    temp[(size_t(c) * ch + y) * dw + x] = value;
}
extern "C" __global__ void horizontal(const uint16_t *input, float *temp, int sw, int sh, int dw, int ch,
                                      int y0, const int *offsets, const Weight *weights) {
    int x = blockIdx.x * blockDim.x + threadIdx.x, y = blockIdx.y * blockDim.y + threadIdx.y, c = blockIdx.z;
    if (x >= dw || y >= ch)
        return;
    float value = 0;
    for (int i = offsets[x]; i < offsets[x + 1]; ++i)
        value += input[(size_t(c) * sh + y + y0) * sw + weights[i].index] * weights[i].value;
    temp[(size_t(c) * ch + y) * dw + x] = value;
}
extern "C" __global__ void vertical(const float *temp, uint16_t *output, int dw, int ch, int dh,
                                    const int *offsets, const Weight *weights) {
    int x = blockIdx.x * blockDim.x + threadIdx.x, y = blockIdx.y * blockDim.y + threadIdx.y, c = blockIdx.z;
    if (x >= dw || y >= dh)
        return;
    float value = 0;
    for (int i = offsets[y]; i < offsets[y + 1]; ++i)
        value += temp[(size_t(c) * ch + weights[i].index) * dw + x] * weights[i].value;
    output[(size_t(c) * dh + y) * dw + x] = uint16_t(fminf(65535.f, fmaxf(0.f, value)) + .5f);
}
