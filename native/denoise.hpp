#pragma once
// Temporal denoise of RGB48BE frames after exposure gains, before geometry.
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>
extern "C" {
#include <libavutil/frame.h>
#include <libavutil/pixfmt.h>
}

namespace denoise {
inline unsigned get(const uint8_t *p) { return (unsigned(p[0]) << 8) | p[1]; }

// Rows [first, last) of output = per-pixel weighted mean of the window. Each neighbour's weight is a
// biweight of its largest channel difference from the centre pixel, so moving detail keeps its own value.
// Strength 1 averages differences up to 4096/65535 (~6 %); strength 0 returns the centre unchanged.
inline void rows(const std::vector<const AVFrame *> &window, size_t centre, double strength, AVFrame *output,
                 int first, int last) {
    const double sigma = strength * 4096;
    const int width = output->width;
    std::vector<const uint8_t *> line(window.size());
    for (int y = first; y < last; ++y) {
        for (size_t k = 0; k < window.size(); ++k) line[k] = window[k]->data[0] + size_t(y) * window[k]->linesize[0];
        uint8_t *destination = output->data[0] + size_t(y) * output->linesize[0];
        for (int x = 0; x < width; ++x) {
            const uint8_t *c = line[centre] + size_t(x) * 6;
            double sum[3]{double(get(c)), double(get(c + 2)), double(get(c + 4))}, total = 1;
            for (size_t k = 0; k < window.size() && sigma > 0; ++k) {
                if (k == centre) continue;
                const uint8_t *n = line[k] + size_t(x) * 6;
                double difference = 0;
                for (int i = 0; i < 3; ++i) difference = std::max(difference, std::abs(double(get(n + 2 * i)) - double(get(c + 2 * i))));
                if (difference >= sigma) continue;
                double u = difference / sigma, weight = (1 - u * u) * (1 - u * u);
                for (int i = 0; i < 3; ++i) sum[i] += weight * get(n + 2 * i);
                total += weight;
            }
            for (int i = 0; i < 3; ++i) {
                auto value = uint16_t(std::clamp(sum[i] / total, 0., 65535.) + .5);
                destination[6 * x + 2 * i] = uint8_t(value >> 8);
                destination[6 * x + 2 * i + 1] = uint8_t(value);
            }
        }
    }
}

// "i,j,..." strictly increasing decode indices in 1..frames-1 where a new piece starts.
inline std::vector<int> breaks(const std::string &text, int frames) {
    std::vector<int> result;
    if (text.empty()) return result;
    if (text.size() > 1 << 20) throw std::runtime_error("Denoise breaks exceed 1 MiB");
    for (size_t start = 0;;) {
        auto end = text.find(',', start);
        auto item = text.substr(start, end == std::string::npos ? end : end - start);
        if (item.empty() || item.size() > 9 || item.find_first_not_of("0123456789") != std::string::npos)
            throw std::runtime_error("invalid denoise break");
        int index = std::stoi(item);
        if (index < 1 || index >= frames || (!result.empty() && index <= result.back()))
            throw std::runtime_error("Denoise breaks must strictly increase within the clip");
        result.push_back(index);
        if (end == std::string::npos) break;
        start = end + 1;
    }
    return result;
}
} // namespace denoise
