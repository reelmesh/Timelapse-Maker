#include "resample.hpp"
#include <hip/hip_runtime.h>
#include <cstdio>
#include <memory>
#include "kernels.cu"
namespace {
void check(hipError_t code) {
    if (code != hipSuccess)
        throw std::runtime_error(hipGetErrorString(code));
}
struct Device {
    PtmGeometry g{};
    uint16_t *input = nullptr, *output = nullptr, *exposure = nullptr;
    float *temp = nullptr;
    int *xoffsets = nullptr, *yoffsets = nullptr;
    Weight *xweights = nullptr, *yweights = nullptr;
    ~Device() {
        for (void *p : {static_cast<void *>(input), static_cast<void *>(output), static_cast<void *>(temp),
                        static_cast<void *>(xoffsets), static_cast<void *>(yoffsets),
                        static_cast<void *>(xweights), static_cast<void *>(yweights), static_cast<void *>(exposure)})
            if (p)
                (void)hipFree(p);
    }
};
void upload(void **pointer, const void *source, size_t bytes) {
    check(hipMalloc(pointer, bytes));
    check(hipMemcpy(*pointer, source, bytes, hipMemcpyHostToDevice));
}
void error(char *out, int size, const std::exception &e) {
    if (size > 0)
        std::snprintf(out, size, "%s", e.what());
}
} // namespace
extern "C" void *ptm_gpu_create(const PtmGeometry *geometry, uint64_t budget, const char *, char *message,
                                int length) {
    try {
        validate_geometry(*geometry);
        auto g = *geometry;
        Axis x(g.cw, g.dw, g.x), y(g.ch, g.dh);
        uint64_t bytes = uint64_t(g.sw) * g.sh * 6 + uint64_t(g.dw) * g.ch * 12 + uint64_t(g.dw) * g.dh * 6 +
                         (x.weights.size() + y.weights.size()) * sizeof(Weight) +
                         (x.offsets.size() + y.offsets.size()) * sizeof(int) + 65536 * sizeof(uint16_t);
        if (bytes + 128 * 1024 * 1024 > budget)
            throw std::runtime_error("GPU buffers and context reserve exceed VRAM budget");
        check(hipSetDevice(0));
        size_t free = 0, total = 0;
        check(hipMemGetInfo(&free, &total));
        if (bytes + 128 * 1024 * 1024 > free)
            throw std::runtime_error("insufficient free VRAM");
        auto d = std::make_unique<Device>();
        d->g = g;
        check(hipMalloc(&d->input, uint64_t(g.sw) * g.sh * 6));
        check(hipMalloc(&d->temp, uint64_t(g.dw) * g.ch * 12));
        check(hipMalloc(&d->output, uint64_t(g.dw) * g.dh * 6));
        upload(reinterpret_cast<void **>(&d->xoffsets), x.offsets.data(), x.offsets.size() * sizeof(int));
        upload(reinterpret_cast<void **>(&d->xweights), x.weights.data(), x.weights.size() * sizeof(Weight));
        upload(reinterpret_cast<void **>(&d->yoffsets), y.offsets.data(), y.offsets.size() * sizeof(int));
        upload(reinterpret_cast<void **>(&d->yweights), y.weights.data(), y.weights.size() * sizeof(Weight));
        return d.release();
    } catch (const std::exception &e) {
        error(message, length, e);
        return nullptr;
    }
}
static int process(void *handle, const uint16_t *const *source, const int *source_stride,
                   const uint8_t *packed, int packed_stride, const uint16_t *lookup,
                               uint16_t *const *destination, const int *destination_stride, char *message,
                               int length) {
    try {
        auto &d = *static_cast<Device *>(handle);
        auto g = d.g;
        check(hipSetDevice(0));
        for (int c = 0; c < 3; ++c)
            if (destination_stride[c] < g.dw * 2)
                throw std::runtime_error("invalid GPU destination stride");
        if (packed) {
            if (!lookup || packed_stride < g.sw * 6)
                throw std::runtime_error("invalid GPU exposure input");
            if (!d.exposure) check(hipMalloc(&d.exposure, 65536 * sizeof(uint16_t)));
            check(hipMemcpy(d.exposure, lookup, 65536 * sizeof(uint16_t), hipMemcpyHostToDevice));
            check(hipMemcpy2D(d.input, g.sw * 6, packed, packed_stride, g.sw * 6, g.sh, hipMemcpyHostToDevice));
        } else for (int c = 0; c < 3; ++c) {
            if (source_stride[c] < g.sw * 2 || destination_stride[c] < g.dw * 2)
                throw std::runtime_error("invalid GPU stride");
            check(hipMemcpy2D(d.input + uint64_t(c) * g.sw * g.sh, g.sw * 2, source[c], source_stride[c],
                              g.sw * 2, g.sh, hipMemcpyHostToDevice));
        }
        if (packed)
            horizontal_exposure<<<dim3((g.dw + 15) / 16, (g.ch + 15) / 16, 3), dim3(16, 16)>>>(
                reinterpret_cast<const uint8_t *>(d.input), d.temp, g.sw, g.sh, g.dw, g.ch, g.y,
                d.xoffsets, d.xweights, d.exposure);
        else
            horizontal<<<dim3((g.dw + 15) / 16, (g.ch + 15) / 16, 3), dim3(16, 16)>>>(
                d.input, d.temp, g.sw, g.sh, g.dw, g.ch, g.y, d.xoffsets, d.xweights);
        check(hipGetLastError());
        vertical<<<dim3((g.dw + 15) / 16, (g.dh + 15) / 16, 3), dim3(16, 16)>>>(d.temp, d.output, g.dw, g.ch,
                                                                                g.dh, d.yoffsets, d.yweights);
        check(hipGetLastError());
        check(hipDeviceSynchronize());
        for (int c = 0; c < 3; ++c)
            check(hipMemcpy2D(destination[c], destination_stride[c], d.output + uint64_t(c) * g.dw * g.dh,
                              g.dw * 2, g.dw * 2, g.dh, hipMemcpyDeviceToHost));
        return 0;
    } catch (const std::exception &e) {
        error(message, length, e);
        return 1;
    }
}
extern "C" int ptm_gpu_process(void *handle, const uint16_t *const *source, const int *source_stride,
                               uint16_t *const *destination, const int *destination_stride, char *message,
                               int length) {
    return process(handle, source, source_stride, nullptr, 0, nullptr, destination, destination_stride, message, length);
}
// Packed RGB48BE input, canonical 16-bit lookup; planar native-endian G/B/R output.
extern "C" int ptm_gpu_process_exposure(void *handle, const uint8_t *source, int source_stride,
                                        const uint16_t *lookup, uint16_t *const *destination,
                                        const int *destination_stride, char *message, int length) {
    if (!handle || !source || !lookup || !destination || !destination_stride) {
        if (length > 0) std::snprintf(message, length, "missing GPU exposure argument");
        return 1;
    }
    return process(handle, nullptr, nullptr, source, source_stride, lookup, destination, destination_stride, message, length);
}
extern "C" void ptm_gpu_destroy(void *handle) { delete static_cast<Device *>(handle); }
