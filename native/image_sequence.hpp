#pragma once

#include <algorithm>
#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/syscall.h>
#include <unistd.h>
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/pixdesc.h>
#include <libavutil/sha.h>
}

namespace photos {
using Options = std::vector<std::pair<std::string, std::string>>;
struct Profile {
    std::string id, encoder, format, extension;
    int depth;
    Options options;
};

inline const std::vector<Profile> &profiles() {
    static const std::vector<Profile> all = {
        {"png", "png", "rgb48be", ".png", 16, {{"compression_level", "3"}}},
        {"tiff", "tiff", "rgb48le", ".tif", 16, {{"compression_algo", "deflate"}}},
        {"jpeg", "mjpeg", "yuvj444p", ".jpg", 8, {}},
        {"webp", "libwebp", "bgra", ".webp", 8, {{"lossless", "1"}, {"quality", "80"}}},
        {"dpx", "dpx", "rgb48be", ".dpx", 16, {}},
        {"exr", "exr", "gbrpf32le", ".exr", 32, {{"format", "float"}, {"compression", "zip16"}}},
    };
    return all;
}

inline bool available(const Profile &profile) {
    auto codec = avcodec_find_encoder_by_name(profile.encoder.c_str());
    if (!codec || !avcodec_find_decoder(codec->id) || !av_guess_format("image2pipe", nullptr, nullptr)) return false;
    const void *supported = nullptr;
    int count = 0;
    if (avcodec_get_supported_config(nullptr, codec, AV_CODEC_CONFIG_PIX_FORMAT, 0, &supported, &count) < 0)
        return false;
    auto formats = static_cast<const AVPixelFormat *>(supported);
    return !formats || std::find(formats, formats + count, av_get_pix_fmt(profile.format.c_str())) != formats + count;
}

inline const Profile &validate(bool png, const std::string &encoder, const std::string &format, const Options &options) {
    for (const auto &profile : profiles()) {
        if (png != (profile.id == "png") || profile.encoder != encoder || profile.format != format ||
            profile.options != options) continue;
        if (!available(profile)) throw std::runtime_error("numbered photo writer or reader unavailable");
        return profile;
    }
    throw std::runtime_error("unsupported numbered photo encoder, format or options");
}

inline void capabilities() {
    std::cout << ",\"numbered_photos\":{";
    bool first = true;
    for (const auto &profile : profiles()) {
        if (!available(profile)) continue;
        std::cout << (first ? "" : ",") << std::quoted(profile.id) << ":{\"encoder\":" << std::quoted(profile.encoder)
                  << ",\"pixel_format\":" << std::quoted(profile.format) << ",\"extension\":"
                  << std::quoted(profile.extension) << ",\"depth\":" << profile.depth << "}";
        first = false;
    }
    std::cout << "}";
}

// Stored OpenEXR pixels must be linear light. Convert only a declared sRGB
// transfer over BT.709 primaries. Guessing a transfer for untagged camera data
// would silently change its interpretation. The input is processed RGB16 SDR.
inline void linearize(AVFrame *frame, int (*interrupted)(void *)) {
    static const auto lut = [] {
        std::array<float, 65536> values{};
        for (size_t i = 0; i < values.size(); ++i) {
            double sample = double(i) / 65535.;
            values[i] = float(sample <= .04045 ? sample / 12.92 : std::pow((sample + .055) / 1.055, 2.4));
        }
        return values;
    }();
    if (frame->format != AV_PIX_FMT_GBRPF32LE || av_frame_make_writable(frame) < 0)
        throw std::runtime_error("cannot prepare linear OpenEXR samples");
    for (int c = 0; c < 3; ++c) {
        for (int y = 0; y < frame->height; ++y) {
            if (interrupted(nullptr)) throw std::runtime_error("cancelled");
            auto row = reinterpret_cast<float *>(frame->data[c] + int64_t(y) * frame->linesize[c]);
            for (int x = 0; x < frame->width; ++x) {
                if (!std::isfinite(row[x])) throw std::runtime_error("invalid OpenEXR sample");
                row[x] = lut[unsigned(std::clamp(row[x], 0.f, 1.f) * 65535.f + .5f)];
            }
        }
    }
}

// For formats without PNG's chunk CRCs, decode each encoded packet before it
// leaves the worker. The parent compares these digests with a separate disk
// read before removing the private verification file and publishing the batch.
class PacketChecks {
    AVCodecContext *decoder_ = nullptr;
    AVFrame *frame_ = nullptr;
    AVFrame *tiff_input_ = nullptr;
    AVSHA *digest_ = nullptr;
    int journal_ = -1;
    int width_ = 0, height_ = 0, depth_ = 0;
  public:
    PacketChecks() = default;
    PacketChecks(const PacketChecks &) = delete;
    PacketChecks &operator=(const PacketChecks &) = delete;
    ~PacketChecks() {
        if (journal_ >= 0) close(journal_);
        av_frame_free(&frame_);
        av_frame_free(&tiff_input_);
        avcodec_free_context(&decoder_);
        av_free(digest_);
    }

    void open_checks(int directory, const Profile &profile, AVCodecContext *encoder, uint64_t budget) {
        if (profile.id == "png") return;
        width_ = encoder->width;
        height_ = encoder->height;
        depth_ = profile.depth;
        auto codec = avcodec_find_decoder(encoder->codec_id);
        decoder_ = avcodec_alloc_context3(codec);
        frame_ = av_frame_alloc();
        digest_ = av_sha_alloc();
        if (!decoder_ || !frame_ || !digest_) throw std::bad_alloc();
        decoder_->max_pixels = (budget - (64ull << 20)) / 64;
        decoder_->thread_count = 1;
        decoder_->err_recognition = AV_EF_CAREFUL | AV_EF_EXPLODE | AV_EF_CRCCHECK;
        // The bundled TIFF encoder writes ResolutionUnit (296), which this
        // decoder treats as an unknown tag under EXPLODE. Check every RGB16
        // sample directly instead, including those in the last strip.
        if (profile.id == "tiff") decoder_->err_recognition &= ~AV_EF_EXPLODE;
        if (!codec || avcodec_open2(decoder_, codec, nullptr) < 0)
            throw std::runtime_error("cannot open the numbered photo verifier");
        journal_ = openat(directory, ".ptm-verified", O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
        auto tag = [](const char *name) { return name ? name : "unknown"; };
        if (journal_ < 0 || dprintf(journal_, "PTM1 %d %d %s %s %s %s\n", width_, height_,
                tag(av_color_primaries_name(encoder->color_primaries)), tag(av_color_transfer_name(encoder->color_trc)),
                tag(av_color_space_name(encoder->colorspace)), tag(av_color_range_name(encoder->color_range))) < 0)
            throw std::runtime_error("cannot create photo verification record");
    }

    void remember_tiff(const AVFrame *frame) {
        if (tiff_input_ || frame->format != AV_PIX_FMT_RGB48LE)
            throw std::runtime_error("unexpected TIFF verification frame");
        tiff_input_ = av_frame_clone(frame);
        if (!tiff_input_) throw std::bad_alloc();
    }

    void check(AVPacket *packet) {
        if (journal_ < 0) return;
        if (avcodec_send_packet(decoder_, packet) < 0 || avcodec_receive_frame(decoder_, frame_) < 0 ||
            frame_->width != width_ || frame_->height != height_ ||
            frame_->decode_error_flags || (frame_->flags & AV_FRAME_FLAG_CORRUPT))
            throw std::runtime_error("numbered photo failed decode verification");
        auto layout = av_pix_fmt_desc_get(AVPixelFormat(frame_->format));
        if (!layout || layout->nb_components < 3 || layout->comp[0].depth != depth_)
            throw std::runtime_error("unexpected numbered photo bit depth or channels");
        if (decoder_->codec_id == AV_CODEC_ID_TIFF) {
            if (!tiff_input_ || frame_->format != AV_PIX_FMT_RGB48LE)
                throw std::runtime_error("unexpected decoded TIFF layout");
            for (int y = 0; y < height_; ++y)
                if (std::memcmp(frame_->data[0] + int64_t(y) * frame_->linesize[0],
                                tiff_input_->data[0] + int64_t(y) * tiff_input_->linesize[0], size_t(width_) * 6))
                    throw std::runtime_error("TIFF verification failed to preserve RGB16 samples");
            av_frame_free(&tiff_input_);
        }
        av_frame_unref(frame_);
        if (avcodec_receive_frame(decoder_, frame_) != AVERROR(EAGAIN))
            throw std::runtime_error("expected one complete image per numbered file");
        std::array<uint8_t, 32> bytes{};
        if (av_sha_init(digest_, 256) < 0) throw std::runtime_error("cannot initialize photo digest");
        av_sha_update(digest_, packet->data, packet->size);
        av_sha_final(digest_, bytes.data());
        if (write(journal_, bytes.data(), bytes.size()) != ssize_t(bytes.size()))
            throw std::runtime_error("cannot record photo digest");
    }
};

class Sequence {
    std::filesystem::path temporary_, destination_;
    const Profile &profile_;
    int directory_ = -1;
    int expected_, written_ = 0;
    bool published_ = false;
    int (*interrupted_)(void *);
    PacketChecks checks_;

    std::array<char, 32> name(int number) const {
        std::array<char, 32> buffer{};
        std::snprintf(buffer.data(), buffer.size(), "frame-%08d%s", number, profile_.extension.c_str());
        return buffer;
    }

    bool owns_directory() const {
        struct stat opened{}, current{};
        return !fstat(directory_, &opened) && !lstat(temporary_.c_str(), &current) &&
               opened.st_dev == current.st_dev && opened.st_ino == current.st_ino;
    }

  public:
    Sequence(const std::filesystem::path &temporary, const std::filesystem::path &destination,
             const Profile &profile, int expected, int (*interrupted)(void *))
        : temporary_(temporary), destination_(destination), profile_(profile), expected_(expected), interrupted_(interrupted) {
        if (mkdir(temporary_.c_str(), 0700))
            throw std::system_error(errno, std::generic_category(), "create private photo sequence");
        directory_ = open(temporary_.c_str(), O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
        if (directory_ < 0)
            throw std::system_error(errno, std::generic_category(), "open private photo sequence");
    }
    Sequence(const Sequence &) = delete;
    Sequence &operator=(const Sequence &) = delete;

    ~Sequence() {
        if (!published_) {
            for (int i = 1; i <= written_; ++i)
                unlinkat(directory_, name(i).data(), 0);
            unlinkat(directory_, ".ptm-verified", 0);
            if (owns_directory()) rmdir(temporary_.c_str());
        }
        close(directory_);
    }

    void open_checks(AVCodecContext *encoder, uint64_t budget) {
        checks_.open_checks(directory_, profile_, encoder, budget);
    }

    void remember_tiff(const AVFrame *frame) { checks_.remember_tiff(frame); }

    void append(AVPacket *packet) {
        int size = packet->size;
        if (written_ >= (expected_ ? expected_ : 10000000) || !packet->data || size <= 0)
            throw std::runtime_error("unexpected photo packet or frame count");
        struct statvfs space{};
        constexpr uint64_t reserve = 5ull << 30;
        if (fstatvfs(directory_, &space) || !space.f_frsize ||
            space.f_bavail < (reserve + uint64_t(size) + space.f_frsize - 1) / space.f_frsize)
            throw std::runtime_error("photo sequence requires 5 GiB free after the next photo");
        checks_.check(packet);
        int file = openat(directory_, name(written_ + 1).data(),
                          O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (file < 0) throw std::system_error(errno, std::generic_category(), "create numbered photo");
        ++written_;
        int error = 0;
        for (int offset = 0; offset < size;) {
            if (interrupted_(nullptr)) { error = ECANCELED; break; }
            auto n = write(file, packet->data + offset, std::min(size - offset, 1024 * 1024));
            if (n <= 0) { error = n < 0 ? errno : EIO; break; }
            offset += int(n);
        }
        if (!error && fsync(file)) error = errno;
        if (close(file) && !error) error = errno;
        if (error) throw std::system_error(error, std::generic_category(), "write numbered photo");
    }

    void finish() {
        if (!written_ || (expected_ && written_ != expected_)) throw std::runtime_error("photo sequence frame count mismatch");
        if (fsync(directory_) || !owns_directory() || interrupted_(nullptr))
            throw std::runtime_error("photo sequence changed, cancelled or could not be synchronized");
#ifdef SYS_renameat2
        if (syscall(SYS_renameat2, AT_FDCWD, temporary_.c_str(), AT_FDCWD, destination_.c_str(),
                    1 /* RENAME_NOREPLACE */))
            throw std::system_error(errno, std::generic_category(), "publish new photo sequence folder");
        published_ = true;
#else
        throw std::runtime_error("atomic publication of new photo folders is unavailable");
#endif
    }
};
} // namespace photos
