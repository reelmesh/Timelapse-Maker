#pragma once
// Translation between consecutive frames by phase correlation on downscaled, windowed luma.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <vector>
extern "C" {
#include <libavutil/frame.h>
#include <libavutil/pixfmt.h>
#include <libavutil/tx.h>
}

namespace motion {
constexpr int max_grid = 1024;

// Integer cell size (so every cell covers the same pixels) and the largest av_tx-friendly cell count
// m * 2^k (m in 1,3,5,7,9,15) that fits; the analysed span is centred in the region.
struct Grid { int cells, step, offset; };
inline Grid grid(int side) {
    const int step = (side + max_grid - 1) / max_grid, limit = side / step;
    int cells = 0;
    for (int m : {1, 3, 5, 7, 9, 15})
        for (int n = m; n <= limit; n *= 2) cells = std::max(cells, n);
    return {cells, step, (side - cells * step) / 2};
}

// Bytes held by an Analyzer for a region, for admission against the working-memory budget.
inline uint64_t bytes(int width, int height) {
    return uint64_t(grid(width).cells) * grid(height).cells * sizeof(AVComplexDouble) * 3 + uint64_t(max_grid) * sizeof(AVComplexDouble) * 2;
}

class Analyzer {
    struct Tx {
        AVTXContext *context = nullptr;
        av_tx_fn function = nullptr;
        ~Tx() { av_tx_uninit(&context); }
        void init(int length, bool inverse) {
            double scale = inverse ? 1. / length : 1.;
            if (av_tx_init(&context, &function, AV_TX_DOUBLE_FFT, inverse, length, &scale, AV_TX_UNALIGNED) < 0)
                throw std::runtime_error("cannot initialize motion analysis transform");
        }
    };
    Grid gx_, gy_;
    int nx_, ny_;
    Tx row_, column_, row_inverse_, column_inverse_;
    std::vector<AVComplexDouble> current_, previous_, work_, line_, line_out_;
    std::vector<double> window_x_, window_y_;
    bool primed_ = false;

    void transform(std::vector<AVComplexDouble> &data, Tx &rows, Tx &columns) {
        const ptrdiff_t stride = sizeof(AVComplexDouble);
        for (int y = 0; y < ny_; ++y) {
            std::copy_n(data.begin() + size_t(y) * nx_, nx_, line_.begin());
            rows.function(rows.context, data.data() + size_t(y) * nx_, line_.data(), stride);
        }
        for (int x = 0; x < nx_; ++x) {
            for (int y = 0; y < ny_; ++y) line_[y] = data[size_t(y) * nx_ + x];
            columns.function(columns.context, line_out_.data(), line_.data(), stride);
            for (int y = 0; y < ny_; ++y) data[size_t(y) * nx_ + x] = line_out_[y];
        }
    }

  public:
    Analyzer(int width, int height) : gx_(grid(width)), gy_(grid(height)), nx_(gx_.cells), ny_(gy_.cells) {
        if (width < 16 || height < 16) throw std::runtime_error("motion analysis region must be at least 16x16 pixels");
        row_.init(nx_, false); column_.init(ny_, false);
        row_inverse_.init(nx_, true); column_inverse_.init(ny_, true);
        current_.resize(size_t(nx_) * ny_); previous_.resize(current_.size()); work_.resize(current_.size());
        line_.resize(std::max(nx_, ny_)); line_out_.resize(line_.size());
        constexpr double pi = 3.14159265358979323846;
        for (int i = 0; i < nx_; ++i) window_x_.push_back(.5 - .5 * std::cos(2 * pi * (i + .5) / nx_));
        for (int i = 0; i < ny_; ++i) window_y_.push_back(.5 - .5 * std::cos(2 * pi * (i + .5) / ny_));
    }

    // dx, dy in source pixels of this frame relative to the previous one, and the correlation peak (0–1).
    std::array<double, 3> add(const AVFrame *frame, int x, int y, int width, int height) {
        if (frame->format != AV_PIX_FMT_RGB48BE || x < 0 || y < 0 || x + width > frame->width || y + height > frame->height)
            throw std::runtime_error("invalid motion analysis region");
        double mean = 0;
        for (int gy = 0; gy < ny_; ++gy) {
            int top = y + gy_.offset + gy * gy_.step, bottom = top + gy_.step;
            for (int gx = 0; gx < nx_; ++gx) {
                int left = x + gx_.offset + gx * gx_.step, right = left + gx_.step;
                double total = 0;
                for (int sy = top; sy < bottom; ++sy) {
                    auto p = frame->data[0] + size_t(sy) * frame->linesize[0] + size_t(left) * 6;
                    for (int sx = left; sx < right; ++sx, p += 6)
                        total += .2126 * ((p[0] << 8) | p[1]) + .7152 * ((p[2] << 8) | p[3]) + .0722 * ((p[4] << 8) | p[5]);
                }
                double value = total / (double(bottom - top) * (right - left) * 65535);
                current_[size_t(gy) * nx_ + gx] = {value, 0};
                mean += value;
            }
        }
        mean /= double(nx_) * ny_;
        for (int gy = 0; gy < ny_; ++gy)
            for (int gx = 0; gx < nx_; ++gx) {
                auto &v = current_[size_t(gy) * nx_ + gx];
                v.re = (v.re - mean) * window_x_[gx] * window_y_[gy];
            }
        transform(current_, row_, column_);
        std::array<double, 3> result{0, 0, 1};
        if (primed_) {
            for (size_t i = 0; i < work_.size(); ++i) {
                const auto &a = current_[i], &b = previous_[i];
                double re = a.re * b.re + a.im * b.im, im = a.im * b.re - a.re * b.im, magnitude = std::hypot(re, im);
                work_[i] = magnitude > 1e-30 ? AVComplexDouble{re / magnitude, im / magnitude} : AVComplexDouble{0, 0};
            }
            transform(work_, row_inverse_, column_inverse_);
            size_t peak = 0;
            for (size_t i = 1; i < work_.size(); ++i) if (work_[i].re > work_[peak].re) peak = i;
            int px = int(peak % nx_), py = int(peak / nx_);
            auto value = [&](int gx, int gy) { return work_[size_t((gy + ny_) % ny_) * nx_ + (gx + nx_) % nx_].re; };
            auto refine = [](double left, double centre, double right) {
                double denominator = left - 2 * centre + right;
                return denominator < 0 ? std::clamp((left - right) / (2 * denominator), -.5, .5) : 0.;
            };
            double c = value(px, py);
            double fx = px + refine(value(px - 1, py), c, value(px + 1, py));
            double fy = py + refine(value(px, py - 1), c, value(px, py + 1));
            if (fx > nx_ / 2.) fx -= nx_;
            if (fy > ny_ / 2.) fy -= ny_;
            result = {fx * gx_.step, fy * gy_.step, std::clamp(c, 0., 1.)};
        }
        std::swap(current_, previous_);
        primed_ = true;
        return result;
    }
};
} // namespace motion
