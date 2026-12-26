#pragma once

#include "image_sequence.hpp"

// One encoded packet per output tick. Use the ordinary libwebp encoder with
// FFmpeg's streaming WebP muxer so memory does not grow with the whole clip.
namespace animation {
inline const std::vector<photos::Profile> &profiles() {
    static const std::vector<photos::Profile> all = {
        {"apng", "apng", "rgb48be", ".apng", 16, {{"compression_level", "3"}}},
        {"animated-webp", "libwebp", "bgra", ".webp", 8, {{"lossless", "1"}, {"quality", "80"}}},
        {"gif", "gif", "rgb8", ".gif", 8, {{"gifflags", "0"}}},
    };
    return all;
}

inline bool available(const photos::Profile &profile) {
    return photos::available(profile) && av_guess_format(profile.extension.c_str() + 1, nullptr, nullptr);
}

inline void capabilities() {
    std::cout << ",\"animations\":{";
    bool first = true;
    for (const auto &profile : profiles()) {
        if (!animation::available(profile)) continue;
        std::cout << (first ? "" : ",") << std::quoted(profile.id) << ":{\"encoder\":" << std::quoted(profile.encoder)
                  << ",\"pixel_format\":" << std::quoted(profile.format) << ",\"extension\":"
                  << std::quoted(profile.extension) << ",\"max_fps\":" << (profile.id == "gif" ? 50 : 120)
                  << ",\"loop\":0,\"alpha\":false}";
        first = false;
    }
    std::cout << "}";
}

inline const photos::Profile &validate(const std::string &encoder, const std::string &format,
                                      const std::filesystem::path &destination,
                                      const photos::Options &options, AVRational fps) {
    for (const auto &profile : profiles()) {
        if (profile.encoder != encoder || profile.format != format || destination.extension() != profile.extension ||
            profile.options != options) continue;
        if (!animation::available(profile)) throw std::runtime_error("animation writer unavailable");
        if (av_q2d(fps) < 1 || av_q2d(fps) > (profile.id == "gif" ? 50 : 120))
            throw std::runtime_error("unsupported animation frame rate");
        if (profile.id == "apng" && (fps.num > UINT16_MAX || fps.den > UINT16_MAX))
            throw std::runtime_error("APNG cannot represent this exact frame delay");
        return profile;
    }
    throw std::runtime_error("unsupported animation encoder, pixel format, extension or options");
}

struct Clock {
    int frames = 0, emitted = 0, pending = 0;
    void packet(AVPacket *packet, AVRational tick, AVRational base, FILE *file) {
        if (emitted >= frames || packet->pts != emitted || packet->size <= 0 || !file)
            throw std::runtime_error("invalid animation packet order or count");
        // Rounding absolute boundaries distributes fractional milliseconds or
        // centiseconds evenly. The last delay includes any remaining fraction.
        packet->pts = packet->dts = av_rescale_q(emitted, tick, base);
        packet->duration = av_rescale_q(emitted + 1, tick, base) - packet->pts;
        if (packet->duration <= 0) throw std::runtime_error("animation clock lost a frame");
        struct statvfs space{};
        const uint64_t required = (5ull << 30) + pending + packet->size + (1 << 20);
        if (fstatvfs(fileno(file), &space) || !space.f_frsize ||
            space.f_bavail < (required + space.f_frsize - 1) / space.f_frsize)
            throw std::runtime_error("animation requires 5 GiB free after the next frame");
        pending = packet->size;  // The muxer keeps one packet until it knows the following timestamp.
        ++emitted;
    }
};
} // namespace animation
