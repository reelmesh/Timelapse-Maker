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

// Spatial resampling (renderer SpatialMap); kernels in timelapse-spatial.ptx.
namespace {
struct Spatial {
    PtmSpatial s{};  // warp pointers hold device addresses
    CUdevice device{};
    CUcontext context = nullptr;
    CUmodule module = nullptr;
    CUfunction vignette = nullptr, sample = nullptr;
    CUdeviceptr input = 0, output = 0, decode = 0, start = 0, anchors = 0, offsets = 0, indices = 0, error = 0;
    bool lut_valid = false;
    int lut = 0;
    int stabilized = 0;  // set by the first ptm_gpu_spatial_shift (SpatialMap::stabilized)
    double shift[2]{};
    ~Spatial() {
        if (context) {
            cuCtxPushCurrent(context);
            for (auto pointer : {input, output, decode, start, anchors, offsets, indices, error})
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
// Same texts as the CPU exceptions, indexed by spatial.cu's error codes.
const char *spatial_error(int code) {
    switch (code) {
    case 1: return "Lens correction is unstable at the requested sample";
    case 2: return "Warp inverse Jacobian is invalid";
    case 3: return "Warp inverse did not converge within its pixel tolerance";
    case 4: return "Straighten minification exceeds the supported 256-tap Lanczos footprint; use a larger output or milder correction";
    case 5: return "Invalid geometry resampling footprint";
    case 6: return "Invalid geometry resampling weights";
    case 7: return "Lens vignetting model is not positive at the requested pixel";
    default: return "GPU spatial resampling failed";
    }
}
} // namespace
extern "C" void *ptm_gpu_spatial_create(const PtmSpatial *spatial, uint64_t budget, const char *directory,
                                        char *message, int length) {
    try {
        if (!spatial || !directory)
            throw std::runtime_error("missing GPU spatial argument");
        const auto &s = *spatial;
        validate_geometry({s.width, s.height, s.crop_x, s.crop_y, s.crop_width, s.crop_height, s.dw, s.dh});
        // SpatialMap::reduced_of: the full raster or a JPEG reduced decode ceil(full / 2^k), k <= 3.
        bool reduced = false;
        for (int k = 0; k <= 3; ++k)
            reduced |= s.input_width == (s.width + (1 << k) - 1) >> k && s.input_height == (s.height + (1 << k) - 1) >> k;
        if (!reduced)
            throw std::runtime_error("GPU spatial input is not a reduced decode of the source");
        if (s.lens_stages < 0 || s.lens_stages > 2)
            throw std::runtime_error("unsupported GPU lens stage count");
        const bool warp = s.warp_anchor_count > 0;
        if (warp && (s.warp_columns < 1 || s.warp_rows < 1 || s.warp_columns > 16 || s.warp_rows > 16 ||
                     !s.warp_anchors || !s.warp_bin_offsets || !s.warp_bin_indices))
            throw std::runtime_error("invalid GPU warp field");
        const size_t bins = warp ? size_t(s.warp_columns) * s.warp_rows : 0;
        const size_t anchor_bytes = warp ? size_t(s.warp_anchor_count) * 8 * sizeof(double) : 0;
        const size_t offset_bytes = warp ? (bins + 1) * sizeof(int) : 0;
        const size_t index_count = warp ? size_t(s.warp_bin_offsets[bins]) : 0;
        if (warp)
            for (size_t i = 0; i < bins; ++i)
                if (s.warp_bin_offsets[i] < 0 || s.warp_bin_offsets[i] > s.warp_bin_offsets[i + 1])
                    throw std::runtime_error("invalid GPU warp bins");
        for (size_t i = 0; i < index_count; ++i)
            if (s.warp_bin_indices[i] < 0 || s.warp_bin_indices[i] >= s.warp_anchor_count)
                throw std::runtime_error("invalid GPU warp bins");
        const uint64_t frame = uint64_t(s.input_width) * s.input_height * 6, out = uint64_t(s.dw) * s.dh * 6;
        const uint64_t tables = s.vignetting ? 65536 * sizeof(double) + 65537 * sizeof(uint32_t) : 0;
        const uint64_t bytes = frame + out + tables + anchor_bytes + offset_bytes + index_count * sizeof(int) + sizeof(int);
        if (bytes + 128 * 1024 * 1024 > budget)
            throw std::runtime_error("GPU spatial buffers exceed VRAM budget");
        auto d = std::make_unique<Spatial>();
        d->s = s;
        check(cuInit(0));
        check(cuDeviceGet(&d->device, 0));
        check(cuDevicePrimaryCtxRetain(&d->context, d->device));
        check(cuCtxPushCurrent(d->context));
        try {
            size_t free = 0, total = 0;
            check(cuMemGetInfo(&free, &total));
            if (bytes + 128 * 1024 * 1024 > free)
                throw std::runtime_error("insufficient free VRAM");
            check(cuModuleLoad(&d->module, (std::string(directory) + "/timelapse-spatial.ptx").c_str()));
            check(cuModuleGetFunction(&d->vignette, d->module, "vignette"));
            check(cuModuleGetFunction(&d->sample, d->module, "sample"));
            check(cuMemAlloc(&d->input, frame));
            check(cuMemAlloc(&d->output, out));
            check(cuMemAlloc(&d->error, sizeof(int)));
            if (s.vignetting) {
                check(cuMemAlloc(&d->decode, 65536 * sizeof(double)));
                check(cuMemAlloc(&d->start, 65537 * sizeof(uint32_t)));
            }
            if (warp) {
                upload(d->anchors, s.warp_anchors, anchor_bytes);
                upload(d->offsets, s.warp_bin_offsets, offset_bytes);
                // An empty index list still needs a valid device address.
                upload(d->indices, s.warp_bin_indices, std::max<size_t>(index_count, 1) * sizeof(int));
            }
        } catch (...) {
            CUcontext old = nullptr;
            cuCtxPopCurrent(&old);
            throw;
        }
        d->s.warp_anchors = reinterpret_cast<const double *>(d->anchors);
        d->s.warp_bin_offsets = reinterpret_cast<const int *>(d->offsets);
        d->s.warp_bin_indices = reinterpret_cast<const int *>(d->indices);
        CUcontext old = nullptr;
        check(cuCtxPopCurrent(&old));
        return d.release();
    } catch (const std::exception &e) {
        error(message, length, e);
        return nullptr;
    }
}
extern "C" int ptm_gpu_spatial_process(void *handle, const uint16_t *const *source, const int *source_stride,
                                       const int *box, const double *decode, const uint32_t *start, int lut_id,
                                       uint16_t *const *destination, const int *destination_stride, char *message,
                                       int length) {
    bool pushed = false;
    try {
        if (!handle || !source || !source_stride || !box || !destination || !destination_stride)
            throw std::runtime_error("missing GPU spatial argument");
        auto &d = *static_cast<Spatial *>(handle);
        auto s = d.s;
        if (s.vignetting && (!decode || !start))
            throw std::runtime_error("missing GPU lens vignetting tables");
        if (box[2] < 1 || box[3] < 1)
            throw std::runtime_error("invalid GPU Pan & Zoom rectangle");
        for (int c = 0; c < 3; ++c)
            if (source_stride[c] < s.input_width * 2 || destination_stride[c] < s.dw * 2)
                throw std::runtime_error("invalid GPU frame stride");
        check(cuCtxPushCurrent(d.context));
        pushed = true;
        for (int c = 0; c < 3; ++c) {
            CUDA_MEMCPY2D copy{};
            copy.srcMemoryType = CU_MEMORYTYPE_HOST;
            copy.srcHost = source[c];
            copy.srcPitch = source_stride[c];
            copy.dstMemoryType = CU_MEMORYTYPE_DEVICE;
            copy.dstDevice = d.input + uint64_t(c) * s.input_width * s.input_height * 2;
            copy.dstPitch = s.input_width * 2;
            copy.WidthInBytes = s.input_width * 2;
            copy.Height = s.input_height;
            check(cuMemcpy2D(&copy));
        }
        check(cuMemsetD32(d.error, 0, 1));
        if (s.vignetting) {
            if (!d.lut_valid || d.lut != lut_id) {
                d.lut_valid = false;
                check(cuMemcpyHtoD(d.decode, decode, 65536 * sizeof(double)));
                check(cuMemcpyHtoD(d.start, start, 65537 * sizeof(uint32_t)));
                d.lut_valid = true;
                d.lut = lut_id;
            }
            void *args[] = {&d.input, &s, &d.decode, &d.start, &d.error};
            check(cuLaunchKernel(d.vignette, (s.input_width + 15) / 16, (s.input_height + 15) / 16, 1, 16, 16, 1, 0, nullptr,
                                 args, nullptr));
        }
        int bx = box[0], by = box[1], bw = box[2], bh = box[3];
        double shift_x = d.shift[0], shift_y = d.shift[1];
        void *args[] = {&d.input, &d.output, &s, &bx, &by, &bw, &bh, &shift_x, &shift_y, &d.stabilized, &d.error};
        check(cuLaunchKernel(d.sample, (s.dw + 15) / 16, (s.dh + 15) / 16, 1, 16, 16, 1, 0, nullptr, args, nullptr));
        check(cuCtxSynchronize());
        int code = 0;
        check(cuMemcpyDtoH(&code, d.error, sizeof(int)));
        if (code)
            throw std::runtime_error(spatial_error(code));
        for (int c = 0; c < 3; ++c) {
            CUDA_MEMCPY2D copy{};
            copy.srcMemoryType = CU_MEMORYTYPE_DEVICE;
            copy.srcDevice = d.output + uint64_t(c) * s.dw * s.dh * 2;
            copy.srcPitch = s.dw * 2;
            copy.dstMemoryType = CU_MEMORYTYPE_HOST;
            copy.dstHost = destination[c];
            copy.dstPitch = destination_stride[c];
            copy.WidthInBytes = s.dw * 2;
            copy.Height = s.dh;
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
extern "C" int ptm_gpu_spatial_inverse(void *handle, const double *inverse, char *message, int length) {
    try {
        if (!handle || !inverse)
            throw std::runtime_error("missing GPU spatial argument");
        for (int i = 0; i < 9; ++i)
            if (!std::isfinite(inverse[i]))
                throw std::runtime_error("Geometry matrix must contain bounded finite coefficients");
        std::copy(inverse, inverse + 9, static_cast<Spatial *>(handle)->s.inverse);
        return 0;
    } catch (const std::exception &e) {
        error(message, length, e);
        return 1;
    }
}
// Stabilize: later process calls sample S(p + shift), and crop taps may use the whole source.
extern "C" int ptm_gpu_spatial_shift(void *handle, const double *shift, char *message, int length) {
    try {
        if (!handle || !shift)
            throw std::runtime_error("missing GPU spatial argument");
        if (!std::isfinite(shift[0]) || !std::isfinite(shift[1]))
            throw std::runtime_error("Stabilize offset must be finite");
        auto &d = *static_cast<Spatial *>(handle);
        d.shift[0] = shift[0]; d.shift[1] = shift[1];
        d.stabilized = 1;
        return 0;
    } catch (const std::exception &e) {
        error(message, length, e);
        return 1;
    }
}
extern "C" void ptm_gpu_spatial_destroy(void *handle) { delete static_cast<Spatial *>(handle); }
