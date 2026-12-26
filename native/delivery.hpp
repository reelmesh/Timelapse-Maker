#pragma once

#include <algorithm>
#include <array>
#include <cstring>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <map>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/statvfs.h>
#include <vector>
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/imgutils.h>
#include <libavutil/mem.h>
#include <libavutil/pixdesc.h>
#include <libavutil/sha.h>
}

namespace delivery {
// FFmpeg's VC-3 rate control allocates two 32-bit values per quantizer per 16×16 block.
// Slice workers share this table. Frame workers would allocate a full copy for each thread.
constexpr int dnxhr_qmax = 1024;

inline uint64_t encoder_scratch(const AVCodec *codec, int width, int height) {
    if (codec->id != AV_CODEC_ID_DNXHD) return 0;
    uint64_t entries = uint64_t((width + 15) / 16) * ((height + 15) / 16) * (dnxhr_qmax + 1);
    if (entries > INT32_MAX) throw std::runtime_error("DNxHR frame exceeds the rate control table limit");
    return entries * 8;
}

inline void configure_encoder(AVCodecContext *encoder, int threads) {
    encoder->thread_count = threads;
    if (encoder->codec_id == AV_CODEC_ID_DNXHD) {
        encoder->thread_type = FF_THREAD_SLICE;
        encoder->qmax = dnxhr_qmax;
        std::cerr << "dnxhr_thread_type=slice\n";
    }
    if (auto name = av_color_space_name(encoder->colorspace))
        std::cout << "output_color_space=" << name << "\n";
}

inline void check_space(FILE *file, uint64_t pending) {
    if (!file) return;
    struct statvfs space{};
    constexpr uint64_t reserve = 5ull << 30;
    if (fstatvfs(fileno(file), &space) || !space.f_frsize ||
        space.f_bavail < (reserve + pending + space.f_frsize - 1) / space.f_frsize)
        throw std::runtime_error("output requires 5 GiB free after the next packet");
}

constexpr int hash_limit = 16;
using Options = std::map<std::string, std::string>;

// The worker is a separate process. Only these exact contracts may reach avcodec_open2,
// including nested x265 options. No caller-supplied paths, protocols or thread overrides.
struct Profile {
    std::string id, encoder, format, extension;
    Options fixed;
    std::string quality = "";
    int maximum = 0;
};

inline const std::vector<Profile> &profiles() {
    static const Options aom = {{"cpu-used", "6"}, {"b", "0"}, {"lag-in-frames", "0"}, {"row-mt", "1"}};
    static const Options nvenc = {{"preset", "p5"}, {"rc", "vbr"}, {"b", "0"}, {"surfaces", "8"},
                                  {"rc-lookahead", "0"}, {"bf", "0"}, {"gpu", "0"}};
    auto nvidia = [](const char *profile) {
        Options options = nvenc;
        options["profile"] = profile;
        return options;
    };
    static const std::vector<Profile> rules = {
        {"h264_mp4", "libx264", "yuv420p", ".mp4", {{"preset", "medium"}}, "crf", 51},
        {"h265_mp4", "libx265", "yuv420p", ".mp4", {{"preset", "medium"}}, "crf", 51},
        {"h265_10bit_mp4", "libx265", "yuv420p10le", ".mp4", {{"preset", "medium"}, {"profile", "main10"}}, "crf", 51},
        {"h264_lossless_mp4", "libx264", "yuv444p10le", ".mp4",
         {{"preset", "medium"}, {"profile", "high444"}, {"qp", "0"}, {"tune", "zerolatency"}}},
        {"h265_lossless_mp4", "libx265", "yuv444p10le", ".mp4",
         {{"preset", "medium"}, {"profile", "main444-10"}, {"x265-params", "lossless=1:pools=none"}, {"tune", "zerolatency"}}},
        {"h264_nvenc_mp4", "h264_nvenc", "yuv420p", ".mp4", nvidia("high"), "cq", 51},
        {"h265_nvenc_mp4", "hevc_nvenc", "yuv420p", ".mp4", nvidia("main"), "cq", 51},
        {"h265_nvenc_10bit_mp4", "hevc_nvenc", "p010le", ".mp4", nvidia("main10"), "cq", 51},
        {"vp9_webm", "libvpx-vp9", "yuv420p", ".webm", {{"deadline", "good"}, {"b", "0"}, {"cpu-used", "1"}}, "crf", 63},
        {"vp9_10bit_webm", "libvpx-vp9", "yuv420p10le", ".webm",
         {{"deadline", "good"}, {"b", "0"}, {"cpu-used", "1"}, {"profile", "2"}}, "crf", 63},
        {"ffv1_mkv", "ffv1", "gbrp16le", ".mkv", {{"level", "3"}, {"coder", "1"}, {"context", "1"}, {"slicecrc", "1"}}},
        {"prores_proxy_mov", "prores_ks", "yuv422p10le", ".mov", {{"profile", "0"}}},
        {"prores_lt_mov", "prores_ks", "yuv422p10le", ".mov", {{"profile", "1"}}},
        {"prores_422_mov", "prores_ks", "yuv422p10le", ".mov", {{"profile", "2"}}},
        {"prores_mov", "prores_ks", "yuv422p10le", ".mov", {{"profile", "3"}}},
        {"prores_4444_mov", "prores_ks", "yuv444p10le", ".mov", {{"profile", "4"}, {"alpha_bits", "0"}}},
        {"prores_4444_xq_mov", "prores_ks", "yuv444p10le", ".mov", {{"profile", "5"}, {"alpha_bits", "0"}}},
        {"dnxhr_lb_mov", "dnxhd", "yuv422p", ".mov", {{"profile", "dnxhr_lb"}}},
        {"dnxhr_sq_mov", "dnxhd", "yuv422p", ".mov", {{"profile", "dnxhr_sq"}}},
        {"dnxhr_mov", "dnxhd", "yuv422p", ".mov", {{"profile", "dnxhr_hq"}}},
        {"dnxhr_hqx_mov", "dnxhd", "yuv422p10le", ".mov", {{"profile", "dnxhr_hqx"}}},
        {"dnxhr_444_mov", "dnxhd", "yuv444p10le", ".mov", {{"profile", "dnxhr_444"}}},
        {"huffyuv_mkv", "huffyuv", "yuv422p", ".mkv", {}},
        {"ffvhuff_mkv", "ffvhuff", "gbrp16le", ".mkv", {}},
        {"raw_rgb_mov", "rawvideo", "rgb48be", ".mov", {}},
        {"raw_yuv_mov", "rawvideo", "uyvy422", ".mov", {}},
        {"av1_webm", "libaom-av1", "yuv420p", ".webm", aom, "crf", 63},
        {"av1_10bit_webm", "libaom-av1", "yuv420p10le", ".webm", aom, "crf", 63},
        {"av1_12bit_webm", "libaom-av1", "yuv444p12le", ".webm", aom, "crf", 63},
    };
    return rules;
}

// Table A-1, in macroblocks and kbit/s. A placement at a given level still
// requires a successful encoder open and a matching post-encode SPS level.
struct Level { int blocks, per_second, kbps; };
inline const std::map<std::string, Level> levels = {
    {"3.1", {3600, 108000, 14000}}, {"3.2", {5120, 216000, 20000}},
    {"4.0", {8192, 245760, 20000}}, {"4.1", {8192, 245760, 50000}}, {"4.2", {8704, 522240, 50000}},
    {"5.0", {22080, 589824, 135000}}, {"5.1", {36864, 983040, 240000}}, {"5.2", {36864, 2073600, 240000}},
    {"6.0", {139264, 4177920, 240000}}, {"6.1", {139264, 8355840, 480000}}, {"6.2", {139264, 16711680, 800000}},
};

inline void validate_level(const Options &options, int width, int height, AVRational fps) {
    if (!options.count("level")) return;
    const auto &limit = levels.at(options.at("level"));
    int64_t cols = (width + 15) / 16, rows = (height + 15) / 16;
    int64_t kbps = options.count("b") ? std::stoi(options.at("b")) / 1000 : 0;
    if (cols * rows > limit.blocks || std::max(cols * cols, rows * rows) > limit.blocks * 8 ||
        cols * rows * fps.num > int64_t(limit.per_second) * fps.den || kbps > limit.kbps)
        throw std::runtime_error("H.264 level is too low for the requested dimensions, frame rate or bitrate");
}

inline void controls(const std::string &encoder, const Options &actual, Options &expected) {
    auto accept = [&](const char *key, std::initializer_list<std::string> values) {
        auto it = actual.find(key);
        if (it != actual.end() && std::find(values.begin(), values.end(), it->second) != values.end())
            expected[key] = it->second;
    };
    if (encoder == "libx264" || encoder == "libx265") {
        accept("preset", {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"});
        accept("tune", {"animation", "grain", "fastdecode", "zerolatency"});
        if (encoder == "libx264") {
            accept("tune", {"film", "stillimage"});
            if (!actual.count("crf") || std::stoi(actual.at("crf"))) {
                accept("profile", {"baseline", "main", "high"});
                if (actual.count("level") && levels.count(actual.at("level")))
                    expected["level"] = actual.at("level");
            }
        }
    } else if (encoder == "libvpx-vp9") {
        accept("cpu-used", {"0", "1", "4"});
        accept("tune", {"psnr", "ssim"});
    } else if (encoder == "libaom-av1") {
        accept("cpu-used", {"2", "4", "6"});
        accept("tune", {"psnr", "ssim"});
    }
}

inline void validate(const std::string &encoder, const std::string &format, const std::filesystem::path &destination,
                     const std::vector<std::pair<std::string, std::string>> &options) {
    const Options actual(options.begin(), options.end());
    if (actual.size() != options.size())
        throw std::runtime_error("repeated encoder option");
    if (encoder == "prores_ks" && (actual.count("threads") || actual.count("thread_type")))
        throw std::runtime_error("ProRes threading is controlled by the worker memory budget");
    for (const auto &profile : profiles()) {
        if (profile.encoder != encoder || profile.format != format || destination.extension() != profile.extension)
            continue;
        // The original direct worker protocol also allows default FFV1 settings.
        if (actual.empty() && encoder == "ffv1") return;
        Options expected = profile.fixed;
        bool adjustable = profile.quality == "crf" &&
            (encoder == "libx264" || encoder == "libx265" || encoder == "libvpx-vp9" || encoder == "libaom-av1");
        if (adjustable && !actual.count("crf") && actual.count("b")) {
            const auto &rate = actual.at("b");
            if (rate.empty() || rate.size() > 9 || rate.find_first_not_of("0123456789") != std::string::npos ||
                std::stoi(rate) < 64000 || std::stoi(rate) > 300000000 || std::stoi(rate) % 1000)
                throw std::runtime_error("invalid target video bitrate");
            expected["b"] = rate;
        } else if (!profile.quality.empty()) {
            const auto found = actual.find(profile.quality);
            if (found == actual.end()) continue;
            const auto &quality = found->second;
            if (quality.empty() || quality.size() > 2 || quality.find_first_not_of("0123456789") != std::string::npos ||
                std::stoi(quality) > profile.maximum)
                throw std::runtime_error("invalid encoder quality for " + encoder);
            expected.emplace(profile.quality, quality);
        }
        if (adjustable) controls(encoder, actual, expected);
        if (expected == actual) return;
    }
    throw std::runtime_error("unsupported encoder option, profile, pixel format or container for " + encoder);
}

// libvpx exposes in-memory statistics. No external files, paths or private
// encoder parameter strings are accepted, including during combined export.
struct Passes {
    std::string stats;
    int frames = 0;
    int64_t inputs = 0;
    bool first() const { return frames && stats.empty(); }
    void start(AVCodecContext *encoder) {
        if (!frames) return;
        if (first()) encoder->flags |= AV_CODEC_FLAG_PASS1;
        else {
            encoder->flags |= AV_CODEC_FLAG_PASS2;
            encoder->stats_in = stats.data();
        }
        std::cerr << "encoding_pass=" << (first() ? 1 : 2) << "/2\n";
    }
    bool collected(AVCodecContext *encoder, int64_t count, int64_t sources) {
        if (!frames) return false;
        if (count != frames || (!first() && sources != inputs))
            throw std::runtime_error("two-pass frame count differs from the planned duration");
        if (!first()) return false;
        size_t limit = size_t(frames + 1) * 1024;
        if (!encoder->stats_out || !*encoder->stats_out || strnlen(encoder->stats_out, limit) == limit)
            throw std::runtime_error("missing or oversized VP9 statistics");
        stats = encoder->stats_out;
        inputs = sources;
        return true;
    }
    int64_t progress(int64_t done) const { return frames ? (inputs + done) / 2 : done; }
};

// This reports library availability only. Device admission and opening the encoder and
// muxer for the actual geometry remain mandatory at preflight.
inline void capabilities() {
    std::cout << ",\"delivery_profiles\":{";
    bool first = true;
    for (const auto &profile : profiles()) {
        const auto *codec = avcodec_find_encoder_by_name(profile.encoder.c_str());
        const auto *muxer = av_guess_format(nullptr, ("output" + profile.extension).c_str(), nullptr);
        const void *supported = nullptr;
        int count = 0;
        // Matroska stores these two archival formats as V_MS/VFW/FOURCC.
        int compliance = profile.encoder == "huffyuv" || profile.encoder == "ffvhuff"
            ? FF_COMPLIANCE_UNOFFICIAL : FF_COMPLIANCE_NORMAL;
        if (!codec || !muxer || avformat_query_codec(muxer, codec->id, compliance) == 0 ||
            avcodec_get_supported_config(nullptr, codec, AV_CODEC_CONFIG_PIX_FORMAT, 0, &supported, &count) < 0)
            continue;
        const auto *formats = static_cast<const AVPixelFormat *>(supported);
        if (formats && std::find(formats, formats + count, av_get_pix_fmt(profile.format.c_str())) == formats + count)
            continue;
        std::cout << (first ? "" : ",") << std::quoted(profile.id) << ":{\"encoder\":" << std::quoted(profile.encoder)
                  << ",\"pixel_format\":" << std::quoted(profile.format) << ",\"container\":" << std::quoted(profile.extension.substr(1))
                  << ",\"quality\":" << std::quoted(profile.quality.empty() ? std::string("fixed") : profile.quality)
                  << ",\"quality_max\":" << profile.maximum << ",\"options\":{";
        first = false;
        bool start = true;
        for (const auto &[key, value] : profile.fixed) {
            std::cout << (start ? "" : ",") << std::quoted(key) << ":" << std::quoted(value);
            start = false;
        }
        std::cout << "}}";
    }
    std::cout << "},\"delivery_alpha\":false,\"encoder_input_hash_limit\":" << hash_limit;
}

// Qualification only. Hash active samples just before encoding, excluding row padding.
inline void trace_samples(const AVFrame *frame) {
    auto pixel = AVPixelFormat(frame->format);
    if (pixel != AV_PIX_FMT_YUV444P10LE && pixel != AV_PIX_FMT_GBRP16LE && pixel != AV_PIX_FMT_YUV422P &&
        pixel != AV_PIX_FMT_RGB48BE && pixel != AV_PIX_FMT_UYVY422)
        throw std::runtime_error("input hashes require a supported lossless format");
    std::unique_ptr<AVSHA, decltype(&av_free)> sha(av_sha_alloc(), av_free);
    if (!sha || av_sha_init(sha.get(), 256) < 0)
        throw std::runtime_error("cannot initialize encoder sample verification");
    for (int plane = 0; plane < av_pix_fmt_count_planes(pixel); ++plane) {
        int width = av_image_get_linesize(pixel, frame->width, plane);
        if (width <= 0 || !frame->data[plane] || std::abs(int64_t(frame->linesize[plane])) < width)
            throw std::runtime_error("missing encoder sample plane");
        for (int y = 0; y < frame->height; ++y)
            av_sha_update(sha.get(), frame->data[plane] + int64_t(y) * frame->linesize[plane], width);
    }
    std::array<uint8_t, 32> digest{};
    av_sha_final(sha.get(), digest.data());
    std::ostringstream line;
    line << "encoder_input_sha256=" << std::hex << std::setfill('0');
    for (auto byte : digest) line << std::setw(2) << int(byte);
    std::cerr << line.str() << "\n";
}
} // namespace delivery
