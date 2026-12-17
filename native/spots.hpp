#pragma once
// Spot healing on the RGB48BE source raster, before exposure gains.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>
extern "C" {
#include <libavutil/frame.h>
#include <libavutil/pixfmt.h>
}

namespace spots {
struct Spot { double x, y, r; };

// "x,y,r;x,y,r;..." in full-source pixels (pixel centres at +.5), radius 0.5–200, at most 512 spots.
inline std::vector<Spot> parse(const std::string &text) {
    if (text.empty() || text.size() > 65536) throw std::runtime_error("Spots require a bounded nonempty list");
    std::vector<Spot> result;
    size_t offset = 0;
    for (;;) {
        auto separator = text.find(';', offset);
        auto item = text.substr(offset, separator == std::string::npos ? separator : separator - offset);
        double v[3]; size_t start = 0;
        for (int i = 0; i < 3; ++i) {
            auto comma = item.find(',', start);
            if ((i < 2) != (comma != std::string::npos)) throw std::runtime_error("Each spot requires x,y,radius");
            auto number = item.substr(start, comma == std::string::npos ? comma : comma - start);
            size_t end = 0;
            try { v[i] = std::stod(number, &end); } catch (const std::exception &) { end = 0; }
            if (number.empty() || end != number.size() || !std::isfinite(v[i]))
                throw std::runtime_error("Spots require finite numbers");
            start = comma + 1;
        }
        if (v[0] < 0 || v[0] > 32768 || v[1] < 0 || v[1] > 32768 || v[2] < .5 || v[2] > 200 || result.size() >= 512)
            throw std::runtime_error("Spots must lie in the source with radius 0.5–200, at most 512");
        result.push_back({v[0], v[1], v[2]});
        if (separator == std::string::npos) break;
        offset = separator + 1;
        if (offset == text.size()) throw std::runtime_error("Incomplete spot list");
    }
    return result;
}

// Each pixel inside the disk is rebuilt from the ring just outside it (radius r+1): linear
// interpolation along its row and along its column, weighted toward the shorter span. Both
// interpolations reproduce a uniform or linearly varying surround exactly.
inline void heal(AVFrame *frame, const std::vector<Spot> &list, double scale_x, double scale_y) {
    if (frame->format != AV_PIX_FMT_RGB48BE) throw std::runtime_error("Spots require RGB48 input");
    if (av_frame_make_writable(frame) < 0) throw std::bad_alloc();
    const int width = frame->width, height = frame->height;
    auto at = [&](int x, int y, int c) {
        auto p = frame->data[0] + size_t(y) * frame->linesize[0] + size_t(x) * 6 + 2 * c;
        return double((unsigned(p[0]) << 8) | p[1]);
    };
    // Linear sample between pixel centres at edge coordinate (x, y), clamped to the raster.
    auto sample = [&](double x, double y, int c, bool horizontal) {
        double u = std::clamp(horizontal ? x - .5 : y - .5, 0., double((horizontal ? width : height) - 1));
        int i = std::min(int(u), (horizontal ? width : height) - 2);
        double t = u - i;
        int row = std::clamp(int(std::floor(y)), 0, height - 1), column = std::clamp(int(std::floor(x)), 0, width - 1);
        return horizontal ? at(i, row, c) * (1 - t) + at(i + 1, row, c) * t
                          : at(column, i, c) * (1 - t) + at(column, i + 1, c) * t;
    };
    std::vector<std::array<uint16_t, 5>> healed;  // x, y, r, g, b
    for (const auto &spot : list) {
        const double cx = spot.x * scale_x, cy = spot.y * scale_y, r = spot.r * std::min(scale_x, scale_y), ring = r + 1;
        if (cx > width || cy > height) throw std::runtime_error("Spot lies outside the source image");
        healed.clear();
        int y0 = std::max(0, int(std::floor(cy - r))), y1 = std::min(height - 1, int(std::ceil(cy + r)));
        int x0 = std::max(0, int(std::floor(cx - r))), x1 = std::min(width - 1, int(std::ceil(cx + r)));
        for (int y = y0; y <= y1; ++y)
            for (int x = x0; x <= x1; ++x) {
                double px = x + .5, py = y + .5, dx = px - cx, dy = py - cy;
                if (dx * dx + dy * dy >= r * r) continue;
                double h = std::sqrt(ring * ring - dy * dy), v = std::sqrt(ring * ring - dx * dx);
                double th = (px - (cx - h)) / (2 * h), tv = (py - (cy - v)) / (2 * v);
                double wh = 1 / h, wv = 1 / v;
                std::array<uint16_t, 5> value{uint16_t(x), uint16_t(y)};
                for (int c = 0; c < 3; ++c) {
                    double across = sample(cx - h, py, c, true) * (1 - th) + sample(cx + h, py, c, true) * th;
                    double down = sample(px, cy - v, c, false) * (1 - tv) + sample(px, cy + v, c, false) * tv;
                    value[2 + c] = uint16_t(std::clamp((across * wh + down * wv) / (wh + wv), 0., 65535.) + .5);
                }
                healed.push_back(value);
            }
        // Write after reading so one spot never samples its own healed pixels; later spots see earlier ones.
        for (const auto &value : healed) {
            auto p = frame->data[0] + size_t(value[1]) * frame->linesize[0] + size_t(value[0]) * 6;
            for (int c = 0; c < 3; ++c) { p[2 * c] = uint8_t(value[2 + c] >> 8); p[2 * c + 1] = uint8_t(value[2 + c]); }
        }
    }
}
} // namespace spots
