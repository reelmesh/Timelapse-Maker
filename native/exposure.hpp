#pragma once
#include <algorithm>
#include <limits>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <filesystem>
#include <stdexcept>
extern "C" {
#include <libavutil/frame.h>
#include <libavutil/pixdesc.h>
}

namespace exposure {
constexpr uint32_t max_frames = 10000000;
constexpr double max_stops = 4;
inline void put32(uint8_t *out, uint32_t value) {
    for (int b = 0; b < 4; ++b) out[b] = uint8_t(value >> (8 * b));
}
inline uint32_t get32(const uint8_t *in) {
    uint32_t value = 0;
    for (int b = 0; b < 4; ++b) value |= uint32_t(in[b]) << (8 * b);
    return value;
}
inline void put_double(uint8_t *out, double value) {
    static_assert(sizeof(double) == 8 && std::numeric_limits<double>::is_iec559);
    uint64_t bits; std::memcpy(&bits, &value, 8);
    for (int b = 0; b < 8; ++b) out[b] = uint8_t(bits >> (8 * b));
}
inline double get_double(const uint8_t *in) {
    uint64_t bits = 0;
    for (int b = 0; b < 8; ++b) bits |= uint64_t(in[b]) << (8 * b);
    double value; std::memcpy(&value, &bits, 8); return value;
}
inline void validate_color(const AVFrame *frame) {
    auto desc = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(frame->format));
    if (!desc || desc->flags & AV_PIX_FMT_FLAG_ALPHA)
        throw std::runtime_error("deflicker does not yet support alpha images");
    if ((frame->color_primaries != AVCOL_PRI_UNSPECIFIED && frame->color_primaries != AVCOL_PRI_BT709) ||
        (frame->color_trc != AVCOL_TRC_UNSPECIFIED && frame->color_trc != AVCOL_TRC_IEC61966_2_1 &&
         frame->color_trc != AVCOL_TRC_LINEAR))
        throw std::runtime_error("deflicker requires sRGB/linear-sRGB or ICC-managed input");
}

// Optional diagnostics for each weighted reference. A 4x4 grid of relative stops
// identifies spatial changes independently of a uniform change in exposure.
struct Reference {
    std::array<double, 16> sums{};
    std::array<int, 16> counts{};
    int clipped = 0, sampled = 0;
    double peak = 0;
    static constexpr uint32_t stride = 7 * 8 + 16;
    std::array<uint8_t, stride> record(const std::array<double, 5> &measurement) const {
        std::array<uint8_t, stride> result{};
        for (int i = 0; i < 5; ++i) put_double(result.data() + 8*i, measurement[i]);
        put_double(result.data() + 40, double(clipped) / sampled);
        put_double(result.data() + 48, peak);
        for (int i = 0; i < 16; ++i) {
            double delta = counts[i] ? sums[i] / counts[i] - measurement[0] : 0.;
            // 1/32 stop per code, 0 means the cell contained no usable pixels.
            result[56 + i] = counts[i] ? uint8_t(128 + std::clamp(std::lround(32 * delta), -127L, 127L)) : 0;
        }
        return result;
    }
};

// Fixed-size tables; untagged SDR is interpreted as sRGB, like ordinary photo viewers.
class Pixels {
    std::array<double, 65536> linear_{};
    std::array<std::array<uint16_t, 65536>, 3> lut_{};
    uint16_t corrected(size_t i, double gain, bool linear) const {
        double v = std::min(1.0, gain * (linear ? double(i) / 65535 : linear_[i]));
        if (!linear) v = v <= .0031308 ? v * 12.92 : 1.055 * std::pow(v, 1 / 2.4) - .055;
        return uint16_t(std::lround(std::clamp(v, 0.0, 1.0) * 65535));
    }
  public:
    void lookup(std::array<uint16_t, 65536> &values, double stops, bool linear) const {
        if (!std::isfinite(stops) || std::abs(stops) > max_stops)
            throw std::runtime_error("invalid deflicker exposure");
        double gain = std::exp2(stops);
        for (size_t i = 0; i < values.size(); ++i)
            values[i] = stops == 0 ? uint16_t(i) : corrected(i, gain, linear);
    }
    Pixels() {
        for (size_t i = 0; i < linear_.size(); ++i) {
            double v = double(i) / 65535;
            linear_[i] = v <= .04045 ? v / 12.92 : std::pow((v + .055) / 1.055, 2.4);
        }
    }
    // log2 mean luminance, confidence, then log2 of the linear R, G, B means over the same samples.
    std::array<double, 5> measure(const AVFrame *frame, int x, int y, int width, int height,
                                  Reference *detail = nullptr) const {
        if (frame->format != AV_PIX_FMT_RGB48BE || x < 0 || y < 0 || width < 2 || height < 2 ||
            x + width > frame->width || y + height > frame->height)
            throw std::runtime_error("invalid deflicker reference area");
        int nx = std::min(width, 256), ny = std::min(height, 256), usable = 0;
        double total = 0, channels[3]{};
        for (int iy = 0; iy < ny; ++iy) {
            auto row = frame->data[0] + size_t(y + (2 * iy + 1) * height / (2 * ny)) * frame->linesize[0];
            for (int ix = 0; ix < nx; ++ix) {
                auto p = row + 6 * (x + (2 * ix + 1) * width / (2 * nx));
                double rgb[3]; bool clipped = false;
                for (int c = 0; c < 3; ++c) {
                    unsigned v = (unsigned(p[2*c]) << 8) | p[2*c+1];
                    // Swscale can expand 8-bit white to 65280 rather than 65535.
                    clipped |= v >= 65000;
                    rgb[c] = frame->color_trc == AVCOL_TRC_LINEAR ? double(v) / 65535 : linear_[v];
                }
                double luminance = .2126 * rgb[0] + .7152 * rgb[1] + .0722 * rgb[2];
                if (detail) {
                    ++detail->sampled;
                    detail->clipped += clipped;
                    detail->peak = std::max({detail->peak, rgb[0], rgb[1], rgb[2]});
                }
                if (!clipped && luminance >= .00001) {
                    const double stops = std::log2(luminance);
                    total += stops; ++usable;
                    if (detail) {
                        int cell = (iy * 4 / ny) * 4 + ix * 4 / nx;
                        detail->sums[cell] += stops;
                        ++detail->counts[cell];
                    }
                    for (int c = 0; c < 3; ++c) channels[c] += rgb[c];
                }
            }
        }
        auto mean = [&](int c) { return usable ? std::log2(std::max(channels[c] / usable, 1e-6)) : 0.; };
        return {usable ? total / usable : 0, double(usable) / (nx * ny), mean(0), mean(1), mean(2)};
    }
    // Per-channel stops for R, G, B; equal stops give the former single-curve result exactly.
    void apply(AVFrame *frame, const std::array<double, 3> &stops) {
        if (frame->format != AV_PIX_FMT_RGB48BE) throw std::runtime_error("invalid deflicker exposure");
        for (double s : stops)
            if (!std::isfinite(s) || std::abs(s) > max_stops) throw std::runtime_error("invalid deflicker exposure");
        if (stops[0] == 0 && stops[1] == 0 && stops[2] == 0) return;
        if (av_frame_make_writable(frame) < 0) throw std::bad_alloc();
        bool linear = frame->color_trc == AVCOL_TRC_LINEAR;
        for (int c = 0; c < 3; ++c) {
            if (c && stops[c] == stops[c - 1]) { lut_[c] = lut_[c - 1]; continue; }
            double gain = std::exp2(stops[c]);
            // Pre-encode the byte order once, rather than swapping every image component.
            for (size_t i = 0; i < lut_[c].size(); ++i) {
                uint16_t value = stops[c] == 0 ? uint16_t(i) : corrected(i, gain, linear);
                uint8_t input[2]{uint8_t(i >> 8), uint8_t(i)}, output[2]{uint8_t(value >> 8), uint8_t(value)};
                uint16_t index, encoded;
                std::memcpy(&index, input, 2); std::memcpy(&encoded, output, 2);
                lut_[c][index] = encoded;
            }
        }
        const int height = frame->height, width = frame->width;
        for (int y = 0; y < height; ++y) {
            auto p = frame->data[0] + size_t(y) * frame->linesize[0];
            for (int x = 0; x < width; ++x)
                for (int c = 0; c < 3; ++c, p += 2) {
                    uint16_t index;
                    std::memcpy(&index, p, 2);
                    auto value = lut_[c][index];
                    std::memcpy(p, &value, 2);
                }
        }
    }
};

// PTMEXPO1 (stride 8: one value) or PTMEXPO3 (stride 24: R, G, B) stops per decode index.
// Also reads PTMSTAB1 (stride 16: dx, dy source pixels) through the same bounded file layout.
class Curve {
    std::ifstream file_;
    uint32_t start_ = 0, stride_ = 8;
    double limit_ = max_stops;
    std::array<double, 3> decode(const uint8_t *bytes) const {
        std::array<double, 3> values{};
        for (uint32_t c = 0; c < stride_ / 8; ++c) {
            values[c] = get_double(bytes + 8 * c);
            if (!std::isfinite(values[c]) || std::abs(values[c]) > limit_) throw std::runtime_error("invalid exposure value");
        }
        if (stride_ == 8) values[1] = values[2] = values[0];
        return values;
    }
  public:
    int channels() const { return stride_ == 24 ? 3 : 1; }
    void open(const std::filesystem::path &path, uint32_t start, uint32_t frames, bool shifts = false) {
        if (!std::filesystem::is_regular_file(path)) throw std::runtime_error("exposure file must be regular");
        file_.open(path, std::ios::binary);
        std::array<uint8_t, 16> header{};
        if (!file_.read(reinterpret_cast<char *>(header.data()), header.size()))
            throw std::runtime_error("invalid exposure header");
        stride_ = get32(header.data()+12);
        bool valid = shifts ? !std::memcmp(header.data(), "PTMSTAB1", 8) && stride_ == 16
                            : (!std::memcmp(header.data(), "PTMEXPO1", 8) && stride_ == 8) ||
                              (!std::memcmp(header.data(), "PTMEXPO3", 8) && stride_ == 24);
        if (!valid) throw std::runtime_error(shifts ? "invalid stabilize header" : "invalid exposure header");
        if (shifts) limit_ = 32768;
        uint32_t count = get32(header.data()+8);
        if (!count || count > max_frames || uint64_t(start) + frames > count ||
            std::filesystem::file_size(path) != 16 + uint64_t(count) * stride_)
            throw std::runtime_error("invalid exposure count or file size");
        start_ = start;
        // Validate the whole used range before any output exists.
        file_.seekg(16 + uint64_t(start_) * stride_);
        uint8_t bytes[24];
        for (uint32_t i = 0; i < frames; ++i) {
            if (!file_.read(reinterpret_cast<char *>(bytes), stride_)) throw std::runtime_error("incomplete exposure file");
            decode(bytes);
        }
    }
    std::array<double, 3> read(uint32_t index) {
        file_.clear();
        file_.seekg(16 + (uint64_t(start_) + index) * stride_);
        uint8_t bytes[24];
        if (!file_.read(reinterpret_cast<char *>(bytes), stride_)) throw std::runtime_error("incomplete exposure file");
        return decode(bytes);
    }
};
} // namespace exposure
