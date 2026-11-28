#include "resample.hpp"
#include <cuda.h>
#include <cstdio>
#include <memory>
#include <string>

namespace {
void check(CUresult code) {
    if (code != CUDA_SUCCESS) {
        const char *text = nullptr;
        cuGetErrorString(code, &text);
        throw std::runtime_error(text ? text : "CUDA error");
    }
}
struct Device {
    PtmGeometry g{};
    CUdevice device{};
    CUcontext context = nullptr;
    CUmodule module = nullptr;
    CUfunction horizontal = nullptr, corrected_horizontal = nullptr, vertical = nullptr;
    CUdeviceptr exposure = 0, input = 0, temp = 0, output = 0, xoffsets = 0, xweights = 0, yoffsets = 0, yweights = 0;
    ~Device() {
        if (context) {
            cuCtxPushCurrent(context);
            for (auto pointer : {input, temp, output, xoffsets, xweights, yoffsets, yweights, exposure})
                if (pointer)
                    cuMemFree(pointer);
            if (module)
                cuModuleUnload(module);
            CUcontext previous = nullptr;
            cuCtxPopCurrent(&previous);
            cuDevicePrimaryCtxRelease(device);
        }
    }
};
void upload(CUdeviceptr &destination, const void *data, size_t bytes) {
    check(cuMemAlloc(&destination, bytes));
    check(cuMemcpyHtoD(destination, data, bytes));
}
void error(char *out, int length, const std::exception &e) {
    if (length > 0)
        std::snprintf(out, length, "%s", e.what());
}
} // namespace
extern "C" void *ptm_gpu_create(const PtmGeometry *geometry, uint64_t budget, const char *directory,
                                char *message, int length) {
    try {
        validate_geometry(*geometry);
        const auto g = *geometry;
        Axis x(g.cw, g.dw, g.x), y(g.ch, g.dh);
        uint64_t bytes = uint64_t(g.sw) * g.sh * 6 + uint64_t(g.dw) * g.ch * 12 + uint64_t(g.dw) * g.dh * 6 +
                         (x.weights.size() + y.weights.size()) * sizeof(Weight) +
                         (x.offsets.size() + y.offsets.size()) * sizeof(int) + 65536 * sizeof(uint16_t);
        if (bytes + 128 * 1024 * 1024 > budget)
            throw std::runtime_error("GPU frame buffers exceed VRAM budget");
        auto d = std::make_unique<Device>();
        d->g = g;
        check(cuInit(0));
        check(cuDeviceGet(&d->device, 0));
        check(cuDevicePrimaryCtxRetain(&d->context, d->device));
        check(cuCtxPushCurrent(d->context));
        try {
            size_t free = 0, total = 0;
            check(cuMemGetInfo(&free, &total));
            if (bytes + 128 * 1024 * 1024 > free)
                throw std::runtime_error("insufficient free VRAM");
            check(cuModuleLoad(&d->module, (std::string(directory) + "/timelapse-kernels.ptx").c_str()));
            check(cuModuleGetFunction(&d->horizontal, d->module, "horizontal"));
            check(cuModuleGetFunction(&d->corrected_horizontal, d->module, "horizontal_exposure"));
            check(cuModuleGetFunction(&d->vertical, d->module, "vertical"));
            check(cuMemAlloc(&d->input, uint64_t(g.sw) * g.sh * 6));
            check(cuMemAlloc(&d->temp, uint64_t(g.dw) * g.ch * 12));
            check(cuMemAlloc(&d->output, uint64_t(g.dw) * g.dh * 6));
            upload(d->xoffsets, x.offsets.data(), x.offsets.size() * sizeof(int));
            upload(d->xweights, x.weights.data(), x.weights.size() * sizeof(Weight));
            upload(d->yoffsets, y.offsets.data(), y.offsets.size() * sizeof(int));
            upload(d->yweights, y.weights.data(), y.weights.size() * sizeof(Weight));
        } catch (...) {
            CUcontext old = nullptr;
            cuCtxPopCurrent(&old);
            throw;
        }
        CUcontext old = nullptr;
        check(cuCtxPopCurrent(&old));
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
    auto &d = *static_cast<Device *>(handle);
    auto g = d.g;
    bool pushed = false;
    try {
        check(cuCtxPushCurrent(d.context));
        pushed = true;
        for (int c = 0; c < 3; ++c)
            if (destination_stride[c] < g.dw * 2)
                throw std::runtime_error("invalid GPU destination stride");
        if (packed) {
            if (!lookup || packed_stride < g.sw * 6)
                throw std::runtime_error("invalid GPU exposure input");
            if (!d.exposure) check(cuMemAlloc(&d.exposure, 65536 * sizeof(uint16_t)));
            check(cuMemcpyHtoD(d.exposure, lookup, 65536 * sizeof(uint16_t)));
            CUDA_MEMCPY2D copy{};
            copy.srcMemoryType = CU_MEMORYTYPE_HOST;
            copy.srcHost = packed; copy.srcPitch = packed_stride;
            copy.dstMemoryType = CU_MEMORYTYPE_DEVICE;
            copy.dstDevice = d.input; copy.dstPitch = g.sw * 6;
            copy.WidthInBytes = g.sw * 6; copy.Height = g.sh;
            check(cuMemcpy2D(&copy));
        } else for (int c = 0; c < 3; ++c) {
            if (source_stride[c] < g.sw * 2 || destination_stride[c] < g.dw * 2)
                throw std::runtime_error("invalid GPU frame stride");
            CUDA_MEMCPY2D copy{};
            copy.srcMemoryType = CU_MEMORYTYPE_HOST;
            copy.srcHost = source[c];
            copy.srcPitch = source_stride[c];
            copy.dstMemoryType = CU_MEMORYTYPE_DEVICE;
            copy.dstDevice = d.input + uint64_t(c) * g.sw * g.sh * 2;
            copy.dstPitch = g.sw * 2;
            copy.WidthInBytes = g.sw * 2;
            copy.Height = g.sh;
            check(cuMemcpy2D(&copy));
        }
        void *horizontal[] = {&d.input, &d.temp, &g.sw, &g.sh, &g.dw, &g.ch, &g.y, &d.xoffsets, &d.xweights, &d.exposure};
        check(cuLaunchKernel(packed ? d.corrected_horizontal : d.horizontal,
                             (g.dw + 15) / 16, (g.ch + 15) / 16, 3, 16, 16, 1, 0, nullptr, horizontal, nullptr));
        void *vertical[] = {&d.temp, &d.output, &g.dw, &g.ch, &g.dh, &d.yoffsets, &d.yweights};
        check(cuLaunchKernel(d.vertical, (g.dw + 15) / 16, (g.dh + 15) / 16, 3, 16, 16, 1, 0, nullptr,
                             vertical, nullptr));
        check(cuCtxSynchronize());
        for (int c = 0; c < 3; ++c) {
            CUDA_MEMCPY2D copy{};
            copy.srcMemoryType = CU_MEMORYTYPE_DEVICE;
            copy.srcDevice = d.output + uint64_t(c) * g.dw * g.dh * 2;
            copy.srcPitch = g.dw * 2;
            copy.dstMemoryType = CU_MEMORYTYPE_HOST;
            copy.dstHost = destination[c];
            copy.dstPitch = destination_stride[c];
            copy.WidthInBytes = g.dw * 2;
            copy.Height = g.dh;
            check(cuMemcpy2D(&copy));
        }
        CUcontext old = nullptr;
        check(cuCtxPopCurrent(&old));
        return 0;
    } catch (const std::exception &e) {
        if (pushed) {
            CUcontext old = nullptr;
            cuCtxPopCurrent(&old);
        }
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
