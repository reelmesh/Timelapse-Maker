#pragma once
#include "denoise.hpp"
#include <array>
#include <cstring>
#include <map>

struct LinearTransfer {
    int loaded = -1;
    std::vector<double> decode;   // 16-bit code -> linear light, strictly increasing
    std::vector<uint32_t> start;  // first code whose linear value reaches bucket j/65536

    static double linear(int transfer, double v) {
        switch (transfer) {
        case AVCOL_TRC_UNSPECIFIED:  // Untagged input keeps the deflicker assumption: sRGB.
        case AVCOL_TRC_IEC61966_2_1: return v <= .04045 ? v/12.92 : std::pow((v+.055)/1.055, 2.4);
        case AVCOL_TRC_LINEAR: return v;
        case AVCOL_TRC_GAMMA22: return std::pow(v, 2.2);
        case AVCOL_TRC_GAMMA28: return std::pow(v, 2.8);
        case AVCOL_TRC_BT709: case AVCOL_TRC_SMPTE170M: case AVCOL_TRC_BT2020_10: case AVCOL_TRC_BT2020_12:
            return std::pow(v, 2.4);  // BT.1886 display EOTF with a zero black level.
        default: throw std::runtime_error("Unsupported source transfer characteristic for linear-light correction");
        }
    }

    void load(int transfer) {
        if (transfer == loaded) return;
        decode.resize(65536); start.resize(65537);
        for (size_t i = 0; i < decode.size(); ++i) {
            decode[i] = linear(transfer, double(i)/65535);
            if (i && !(decode[i] > decode[i-1])) throw std::logic_error("vignetting transfer is not strictly increasing");
        }
        size_t code = 0;
        for (size_t j = 0; j < start.size(); ++j) {
            while (code < decode.size() && decode[code] < double(j)/65536) ++code;
            start[j] = uint32_t(code);
        }
        loaded = transfer;
    }

    // Nearest code in linear light; an unchanged linear value returns its own code exactly.
    uint16_t encode(double target) const {
        if (target <= 0) return 0;
        if (target >= decode.back()) return 65535;
        size_t j = std::min<size_t>(size_t(target*65536), 65535);
        auto first = decode.begin()+start[j], last = decode.begin()+std::min<size_t>(start[j+1], 65535)+1;
        size_t i = std::lower_bound(first, last, target)-decode.begin();
        return uint16_t(target-decode[i-1] < decode[i]-target ? i-1 : i);
    }

};

// All effects sample a single, bounded RGB16 window after photo replacement.
// Adjacent replacements read their named originals. A cut starts a new trail.
struct Temporal {
    static constexpr size_t max_repair_bytes = 80 * 1024; // 4,096 records including 8-digit indices.
    static constexpr size_t max_shutter_bytes = 100000;
    enum Kind { blend, average, median, exposure, blur, trails };
    struct Step { Kind kind; int radius; double strength; };
    std::vector<Step> steps;
    std::map<int,int> repairs;
    LinearTransfer transfer;
    int period = 0, offset = 0;
    double trail_strength = 0;
    std::vector<uint16_t> trail;
    std::string shutter;

    static int index(const std::string &text, int maximum) {
        if (text.empty() || text.size() > 8 || text.find_first_not_of("0123456789") != std::string::npos)
            throw std::runtime_error("Invalid temporal index");
        int value = std::stoi(text);
        if (value > maximum) throw std::runtime_error("Temporal index exceeds clip or window");
        return value;
    }

    template<typename Add>
    static void records(const std::string &text, size_t limit, Add add) {
        if (text.empty() || text.size() > limit) throw std::runtime_error("Invalid temporal options");
        for (size_t i = 0;;) {
            auto end = text.find(';', i);
            auto record = text.substr(i, end - i);
            auto comma = record.find(',');
            if (comma == std::string::npos) throw std::runtime_error("Expected a temporal record");
            add(record.substr(0, comma), record.substr(comma + 1));
            if (end == std::string::npos) break;
            i = end + 1;
        }
    }

    void parse(const std::string &text, int window) {
        static const std::map<std::string, Kind> names{{"blend",blend}, {"average",average}, {"median",median},
                                                    {"exposure",exposure}, {"blur",blur}, {"trails",trails}};
        std::array<bool,6> seen{};
        records(text, 512, [&](auto name, auto remaining) {
            auto key = names.find(name);
            auto sep = remaining.find(',');
            if (key == names.end() || seen[key->second] || sep == std::string::npos)
                throw std::runtime_error("Choose distinct supported temporal effects");
            Kind kind = key->second;
            seen[kind] = true;
            int samples = index(remaining.substr(0, sep), kind == trails ? 10000 : window);
            auto amount = remaining.substr(sep + 1);
            size_t end = 0;
            double strength = std::stod(amount, &end);
            if (end != amount.size() || !(strength > 0 && strength <= 1))
                throw std::runtime_error("Invalid temporal strength");
            if (kind == trails) {
                if (samples < 2) throw std::runtime_error("Light trails require at least two photos");
                period = samples;
                trail_strength = strength;
            } else {
                if (samples < 3 || !(samples & 1)) throw std::runtime_error("Expected a 3, 5 or 7 photo window");
                steps.push_back({kind, samples/2, strength});
            }
        });
    }

    void replace(const std::string &text, int count) {
        records(text, max_repair_bytes, [&](auto id, auto method) {
            int i = index(id, count - 1);
            int direction = method == "previous" ? -1 : method == "next" ? 1 : method == "blend" ? 0 : 2;
            if (direction == 2 || (!i && direction <= 0) || (i == count-1 && direction >= 0)
                    || repairs.size() >= 4096 || !repairs.emplace(i, direction).second)
                throw std::runtime_error("Invalid photo replacement");
        });
    }

    bool filtering() const { return period || !steps.empty(); }
    bool active() const { return filtering() || !repairs.empty(); }

    void validate(int frames, const std::vector<int> &breaks) const {
        bool needs_widths = std::any_of(steps.begin(), steps.end(), [](const auto &step) { return step.kind == blur; });
        if (needs_widths != !shutter.empty() || (needs_widths &&
                (shutter.size() > max_shutter_bytes || shutter.size() != size_t(frames) ||
                 shutter.find_first_not_of("1234567") != std::string::npos)))
            throw std::runtime_error("Motion blur needs bounded widths for every photo");
        for (const auto &[i, direction] : repairs) {
            if ((direction <= 0 && std::binary_search(breaks.begin(), breaks.end(), i)) ||
                (direction >= 0 && std::binary_search(breaks.begin(), breaks.end(), i+1)))
                throw std::runtime_error("Replacement crosses a cut");
        }
    }

    void prepare(const std::vector<const AVFrame *> &images, const AVFrame *output) {
        if (!active()) return;
        for (auto *frame : images)
            if (!frame || !frame->data[0] || frame->width != output->width || frame->height != output->height ||
                frame->format != AV_PIX_FMT_RGB48BE || frame->color_trc != output->color_trc)
                throw std::runtime_error("Temporal window needs matching dimensions and transfer curves");
        transfer.load(output->color_trc);
        if (period) trail.resize(size_t(output->width) * output->height * 3);
    }

    void repair_rows(const AVFrame *left, const AVFrame *right, AVFrame *output, int first, int last) const {
        for (int y = first; y < last; ++y) {
            const auto *a = left->data[0] + size_t(y) * left->linesize[0];
            const auto *b = right->data[0] + size_t(y) * right->linesize[0];
            auto *dst = output->data[0] + size_t(y) * output->linesize[0];
            if (left == right) {
                std::memcpy(dst, a, size_t(output->width) * 6);
                continue;
            }
            for (int x = 0; x < output->width * 6; x += 2) {
                const double light = (transfer.decode[denoise::get(a+x)] + transfer.decode[denoise::get(b+x)]) * .5;
                auto value = transfer.encode(light);
                dst[x] = uint8_t(value >> 8);
                dst[x+1] = uint8_t(value);
            }
        }
    }

    void rows(const std::vector<const AVFrame *> &images, int centre, int i, int piece_start,
              AVFrame *output, int first, int last) {
        const bool reset = period && ((i - piece_start + offset) % period == 0);
        const int pitch = output->width * 3;
        for (int y = first; y < last; ++y) {
            std::array<const uint8_t *,7> line{};
            for (size_t j=0; j<images.size(); ++j)
                line[j] = images[j]->data[0] + size_t(y) * images[j]->linesize[0];
            auto *dst = output->data[0] + size_t(y) * output->linesize[0];
            for (int x = 0; x < pitch; ++x) {
                auto sample = [&](int j) { return transfer.decode[denoise::get(line[j] + x*2)]; };
                auto light = transfer.decode[denoise::get(dst + x*2)];
                for (const Step &step : steps) {
                    const int low = std::max(0, centre - step.radius);
                    const int high = std::min(int(images.size())-1, centre + step.radius);
                    double result = light;
                    if (step.kind == blend) {
                        if (centre > low) {
                            double sum = 0;
                            for (int k = low; k < centre; ++k) sum += sample(k);
                            result = sum / (centre - low);
                        }
                    } else if (step.kind == median) {
                        double sorted[7];
                        int n = 0;
                        for (int k = low; k <= high; ++k) {
                            double v = k == centre ? light : sample(k);
                            int pos = n++;
                            while (pos && sorted[pos-1] > v) { sorted[pos] = sorted[pos-1]; --pos; }
                            sorted[pos] = v;
                        }
                        result = (sorted[(n-1)/2] + sorted[n/2]) * .5;
                    } else {
                        double sum = 0, total = 0;
                        for (int k = low; k <= high; ++k) {
                            int distance = std::abs(k - centre);
                            double weight = 1.;
                            if (step.kind == exposure) weight = step.radius + 1 - distance;
                            if (step.kind == blur)
                                weight = std::clamp(.5 * (shutter[i]-'0'+1) - distance, 0., 1.);
                            sum += (k == centre ? light : sample(k)) * weight;
                            total += weight;
                        }
                        result = sum / total;
                    }
                    light += step.strength * (result - light);
                }
                if (period) {
                    auto &peak = trail[size_t(y) * pitch + x];
                    if (reset || transfer.decode[peak] < light) peak = transfer.encode(light);
                    light += trail_strength * (transfer.decode[peak] - light);
                }
                auto value = transfer.encode(light);
                dst[x*2] = uint8_t(value >> 8);
                dst[x*2+1] = uint8_t(value);
            }
        }
    }
};
