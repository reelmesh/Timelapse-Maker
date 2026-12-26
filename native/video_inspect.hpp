#pragma once

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <iomanip>
#include <iostream>
#include <memory>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/display.h>
#include <libavutil/imgutils.h>
#include <libavutil/mem.h>
#include <libavutil/opt.h>
#include <libavutil/pixdesc.h>
#include <libavutil/sha.h>
}

namespace video_inspect {
constexpr std::array<const char *, 10> decoders = {"h264", "hevc", "vp9", "ffv1", "prores", "dnxhd",
                                                  "huffyuv", "ffvhuff", "rawvideo", "libdav1d"};

inline void capabilities() {
    bool complete = true;
    std::cout << ",\"video_inspection\":{\"demuxers\":[";
    bool first = true;
    for (const char *name : {"mov", "matroska"}) {
        if (!av_find_input_format(name)) { complete = false; continue; }
        std::cout << (first ? "" : ",") << std::quoted(name);
        first = false;
    }
    std::cout << "],\"decoders\":[";
    first = true;
    for (const char *name : decoders) {
        if (!avcodec_find_decoder_by_name(name)) { complete = false; continue; }
        std::cout << (first ? "" : ",") << std::quoted(name);
        first = false;
    }
    std::cout << "],\"verification\":" << (complete ? "true" : "false") << "}";
}

inline const AVCodec *decoder_for(AVCodecID id) {
    for (const char *name : decoders) {
        auto codec = avcodec_find_decoder_by_name(name);
        if (codec && codec->id == id) return codec;
    }
    return nullptr;
}

inline void require(bool valid, const char *reason) {
    if (!valid) throw std::runtime_error(reason);
}

inline std::string number(int64_t value) {
    return value == AV_NOPTS_VALUE ? "null" : std::to_string(value);
}

inline std::string ratio(AVRational value) {
    if (value.num <= 0 || value.den <= 0) return "null";
    return "\"" + std::to_string(value.num) + "/" + std::to_string(value.den) + "\"";
}

// Strings in this report come from FFmpeg's own static registries. Arbitrary user
// metadata (including camera, location and titles) never crosses the process boundary.
inline std::string name(const char *text) {
    if (!text) return "null";
    std::ostringstream s;
    s << std::quoted(text);
    return s.str();
}

struct Digest {
    std::unique_ptr<AVSHA, decltype(&av_free)> sha{av_sha_alloc(), av_free};
    Digest() {
        require(sha && av_sha_init(sha.get(), 256) == 0, "cannot initialize video digest");
    }
    std::string finish() {
        std::array<uint8_t, 32> bytes{};
        av_sha_final(sha.get(), bytes.data());
        std::ostringstream s;
        s << std::hex << std::setfill('0');
        for (auto byte : bytes) s << std::setw(2) << int(byte);
        return s.str();
    }
};

// Read the EBML document type, not a filename extension or a substring in a payload.
inline std::string ebml_type(const uint8_t *bytes, size_t count) {
    size_t pos = 4;
    auto read = [&](bool id) -> uint64_t {
        require(pos < count && bytes[pos], "invalid EBML header");
        uint8_t mask = 0x80;
        size_t length = 1;
        while (!(bytes[pos] & mask)) { mask >>= 1; ++length; }
        require(length <= count - pos && (!id || length <= 4), "incomplete EBML header");
        uint64_t value = id ? bytes[pos] : bytes[pos] & (mask - 1);
        for (size_t i = 1; i < length; ++i) value = value * 256 + bytes[pos + i];
        pos += length;
        return value;
    };
    auto size = read(false);
    require(size <= count - pos, "unsupported EBML header size");
    count = pos + size;
    while (pos < count) {
        auto id = read(true);
        size = read(false);
        require(size <= count - pos, "truncated EBML header");
        if (id == 0x4282) {
            if (size == 4 && !std::memcmp(bytes + pos, "webm", 4)) return "webm";
            if (size == 8 && !std::memcmp(bytes + pos, "matroska", 8)) return "mkv";
            break;
        }
        pos += size;
    }
    throw std::runtime_error("expected a Matroska or WebM document");
}

struct Movie {
    using Clock = std::chrono::steady_clock;
    Clock::time_point deadline;
    int (*cancelled)(void *);
    int fd = -1;
    struct stat identity{};
    AVFormatContext *format = nullptr;
    AVIOContext *io = nullptr;
    AVCodecContext *decoder = nullptr;
    AVPacket *packet = nullptr;
    AVFrame *frame = nullptr;
    int64_t max_pixels;
    int64_t probe_bytes = 256LL << 20;
    std::string container;

    Movie(uint64_t budget, int timeout, int (*stop)(void *))
        : deadline(Clock::now() + std::chrono::milliseconds(timeout)), cancelled(stop),
          max_pixels((budget - (64ull << 20)) / 64) {
        require(max_pixels > 0, "insufficient video inspection memory");
        av_max_alloc(std::min<uint64_t>(512ull << 20, budget / 4));
    }
    Movie(const Movie &) = delete;
    Movie &operator=(const Movie &) = delete;
    ~Movie() {
        av_frame_free(&frame);
        av_packet_free(&packet);
        avcodec_free_context(&decoder);
        avformat_close_input(&format);
        if (io) av_freep(&io->buffer);
        avio_context_free(&io);
        if (fd >= 0) close(fd);
    }

    static int interrupted(void *opaque) {
        auto &file = *static_cast<Movie *>(opaque);
        return file.cancelled(nullptr) || Clock::now() >= file.deadline;
    }
    void check() {
        require(!cancelled(nullptr), "video inspection cancelled or memory limit reached");
        require(Clock::now() < deadline, "video inspection timed out");
    }
    static int read(void *opaque, uint8_t *buffer, int count) {
        auto &file = *static_cast<Movie *>(opaque);
        if (interrupted(opaque)) return AVERROR_EXIT;
        if (file.probe_bytes < count) return AVERROR(EFBIG);
        auto n = ::read(file.fd, buffer, count);
        if (n < 0) return AVERROR(errno);
        file.probe_bytes -= n;
        return n ? int(n) : AVERROR_EOF;
    }
    static int64_t seek(void *opaque, int64_t offset, int mode) {
        auto &file = *static_cast<Movie *>(opaque);
        if (interrupted(opaque)) return AVERROR_EXIT;
        mode &= ~AVSEEK_FORCE;
        if (mode == AVSEEK_SIZE) return file.identity.st_size;
        if (mode != SEEK_SET && mode != SEEK_CUR && mode != SEEK_END) return AVERROR(EINVAL);
        auto pos = lseek(file.fd, offset, mode);
        return pos < 0 ? AVERROR(errno) : pos;
    }
    static int refuse_open(AVFormatContext *, AVIOContext **, const char *, int, AVDictionary **) {
        return AVERROR(EACCES);
    }
    void unchanged(const char *path) {
        struct stat info{};
        require(lstat(path, &info) == 0 && info.st_dev == identity.st_dev && info.st_ino == identity.st_ino &&
                info.st_size == identity.st_size && info.st_mtim.tv_sec == identity.st_mtim.tv_sec &&
                info.st_mtim.tv_nsec == identity.st_mtim.tv_nsec && info.st_ctim.tv_sec == identity.st_ctim.tv_sec &&
                info.st_ctim.tv_nsec == identity.st_ctim.tv_nsec, "video changed during inspection");
        check();
    }

    void open_local(const char *path) {
        require(path[0] == '/', "video inspection requires an absolute local path");
        fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
        require(fd >= 0 && !fstat(fd, &identity) && S_ISREG(identity.st_mode) && identity.st_size >= 8,
                "video inspection requires a regular local file");
        std::array<uint8_t, 4096> header;
        auto n = pread(fd, header.data(), header.size(), 0);
        require(n >= 8, "incomplete video header");
        bool ebml = !std::memcmp(header.data(), "\x1a\x45\xdf\xa3", 4);
        if (ebml) {
            container = ebml_type(header.data(), size_t(n));
        } else {
            auto box = std::string(reinterpret_cast<char *>(header.data() + 4), 4);
            require(box == "ftyp" || box == "moov" || box == "mdat" || box == "wide" ||
                    box == "free" || box == "skip", "expected a local MOV, MP4, Matroska or WebM video");
        }
        auto demuxer = av_find_input_format(ebml ? "matroska" : "mov");
        require(demuxer, "the native renderer lacks this video demuxer");
        format = avformat_alloc_context();
        packet = av_packet_alloc();
        frame = av_frame_alloc();
        if (!format || !packet || !frame) throw std::bad_alloc();
        auto buffer = static_cast<uint8_t *>(av_malloc(65536));
        if (!buffer) throw std::bad_alloc();
        io = avio_alloc_context(buffer, 65536, 0, this, read, nullptr, seek);
        if (!io) { av_free(buffer); throw std::bad_alloc(); }
        format->pb = io;
        format->flags |= AVFMT_FLAG_CUSTOM_IO;
        format->interrupt_callback = {interrupted, this};
        format->io_open = refuse_open;
        format->max_streams = 64;
        format->max_probe_packets = 64;
        format->probesize = 4 << 20;
        format->max_analyze_duration = 2 * AV_TIME_BASE;
        format->max_index_size = 16 << 20;
        format->max_picture_buffer = 16 << 20;
        format->duration_probesize = 4 << 20;
        std::string whitelist;
        for (auto codec : decoders) {
            if (!whitelist.empty()) whitelist += ",";
            whitelist += codec;
        }
        require(av_opt_set(format, "protocol_whitelist", "", 0) >= 0 &&
                av_opt_set(format, "codec_whitelist", whitelist.c_str(), 0) >= 0,
                "cannot restrict video readers");
        AVDictionary *options = nullptr;
        if (!ebml) {
            av_dict_set(&options, "enable_drefs", "0", 0);
            av_dict_set(&options, "use_absolute_path", "0", 0);
        }
        // Never pass a source URI, filename or base directory to a demuxer.
        int result = avformat_open_input(&format, "", demuxer, &options);
        bool unused = av_dict_count(options) != 0;
        av_dict_free(&options);
        check();
        require(result >= 0 && !unused && format->nb_streams && format->nb_streams <= 64,
                "invalid or incomplete local video header");
        if (!ebml) {
            auto brand = av_dict_get(format->metadata, "major_brand", nullptr, 0);
            container = brand && std::strcmp(brand->value, "qt  ") ? "mp4" : "mov";
        }
        std::vector<AVDictionary *> probe(format->nb_streams, nullptr);
        for (auto &item : probe) {
            av_dict_set_int(&item, "max_pixels", max_pixels, 0);
            av_dict_set_int(&item, "threads", 1, 0);
        }
        result = avformat_find_stream_info(format, probe.data());
        for (auto &item : probe) av_dict_free(&item);
        check();
        require(result >= 0 && format->nb_streams <= 64 && !io->error, "cannot inspect video streams within limits");
        bool video = false;
        for (unsigned i = 0; i < format->nb_streams; ++i) {
            auto stream = format->streams[i];
            auto p = stream->codecpar;
            if (p->codec_type != AVMEDIA_TYPE_VIDEO || (stream->disposition & AV_DISPOSITION_ATTACHED_PIC)) continue;
            require(p->width > 0 && p->height > 0 && p->width <= 32768 && p->height <= 32768 &&
                    int64_t(p->width) * p->height <= max_pixels, "video frame exceeds the configured memory budget");
            video = true;
        }
        require(video, "no local video stream found");
    }

    bool next() {
        check();
        av_packet_unref(packet);
        int result = av_read_frame(format, packet);
        check();
        require(!io->error && (result >= 0 || result == AVERROR_EOF), "cannot read complete video packets");
        return result >= 0;
    }

    void open_decoder(AVStream *stream, int threads) {
        auto p = stream->codecpar;
        auto codec = decoder_for(p->codec_id);
        require(codec, "no local decoder for this video stream");
        decoder = avcodec_alloc_context3(codec);
        if (!decoder) throw std::bad_alloc();
        require(avcodec_parameters_to_context(decoder, p) >= 0, "cannot configure video decoder");
        decoder->max_pixels = max_pixels;
        decoder->thread_count = threads;
        decoder->thread_type = FF_THREAD_SLICE;
        decoder->pkt_timebase = stream->time_base;
        decoder->err_recognition = AV_EF_CAREFUL | AV_EF_EXPLODE | AV_EF_CRCCHECK;
        require(avcodec_open2(decoder, codec, nullptr) >= 0, "cannot open local video decoder");
        probe_bytes = INT64_MAX;
    }

    void require_picture() {
        for (int i = 0; i < 128 && next(); ++i) {
            auto s = format->streams[packet->stream_index];
            if (s->codecpar->codec_type == AVMEDIA_TYPE_VIDEO && !(s->disposition & AV_DISPOSITION_ATTACHED_PIC)
                    && packet->size > 0 && !(packet->flags & AV_PKT_FLAG_CORRUPT)) return;
        }
        throw std::runtime_error("no readable video packet in the local probe window");
    }

    static double rotation(const AVCodecParameters *p) {
        auto data = av_packet_side_data_get(p->coded_side_data, p->nb_coded_side_data, AV_PKT_DATA_DISPLAYMATRIX);
        if (!data) return 0;
        require(data->size >= 9 * sizeof(int32_t), "invalid video orientation matrix");
        auto angle = av_display_rotation_get(reinterpret_cast<const int32_t *>(data->data));
        require(std::isfinite(angle), "invalid video rotation");
        return angle;
    }

    static bool is_timecode(AVStream *stream) {
        return stream->codecpar->codec_type == AVMEDIA_TYPE_DATA &&
               stream->codecpar->codec_tag == MKTAG('t', 'm', 'c', 'd');
    }

    static const char *timecode(AVStream *stream) {
        auto entry = av_dict_get(stream->metadata, "timecode", nullptr, 0);
        if (!entry || std::strlen(entry->value) != 11 ||
            std::strspn(entry->value, "0123456789:;") != 11) return nullptr;
        return entry->value;
    }

    void stream_report(std::ostream &s, AVStream *stream) {
        auto p = stream->codecpar;
        auto profile = decoder && p->codec_type == AVMEDIA_TYPE_VIDEO && decoder->profile != AV_PROFILE_UNKNOWN
                     ? decoder->profile : p->profile;
        const char *language = nullptr;
        auto lang = av_dict_get(stream->metadata, "language", nullptr, 0);
        if (lang && std::strlen(lang->value) == 3 && std::strspn(lang->value, "abcdefghijklmnopqrstuvwxyz") == 3)
            language = lang->value;
        s << "{\"index\":" << stream->index << ",\"type\":" << name(av_get_media_type_string(p->codec_type))
          << ",\"codec\":" << name(is_timecode(stream) ? "tmcd" : avcodec_get_name(p->codec_id))
          << ",\"timecode\":" << name(timecode(stream))
          << ",\"profile\":" << name(avcodec_profile_name(p->codec_id, profile))
          << ",\"language\":" << name(language) << ",\"disposition\":" << stream->disposition
          << ",\"attached_picture\":" << ((stream->disposition & AV_DISPOSITION_ATTACHED_PIC) ? "true" : "false")
          << ",\"time_base\":" << ratio(stream->time_base) << ",\"start\":" << number(stream->start_time)
          << ",\"duration\":" << number(stream->duration)
          << ",\"frames\":" << (stream->nb_frames > 0 ? std::to_string(stream->nb_frames) : "null");
        if (p->codec_type == AVMEDIA_TYPE_VIDEO) {
            auto pixel = decoder ? decoder->pix_fmt : AVPixelFormat(p->format);
            auto desc = av_pix_fmt_desc_get(pixel);
            s << ",\"width\":" << p->width << ",\"height\":" << p->height << ",\"rotation\":" << rotation(p)
              << ",\"avg_rate\":" << ratio(stream->avg_frame_rate) << ",\"base_rate\":" << ratio(stream->r_frame_rate)
              << ",\"sample_aspect\":" << ratio(av_guess_sample_aspect_ratio(format, stream, nullptr))
              << ",\"decoder_available\":" << (decoder_for(p->codec_id) ? "true" : "false")
              << ",\"pixel_format\":" << name(av_get_pix_fmt_name(pixel))
              << ",\"level\":" << (p->level == AV_LEVEL_UNKNOWN ? "null" : std::to_string(p->level))
              << ",\"bit_depth\":" << (desc ? std::to_string(desc->comp[0].depth) : "null")
              << ",\"color_primaries\":" << name(av_color_primaries_name(p->color_primaries))
              << ",\"color_transfer\":" << name(av_color_transfer_name(p->color_trc))
              << ",\"color_space\":" << name(av_color_space_name(p->color_space))
              << ",\"color_range\":" << name(av_color_range_name(p->color_range));
        } else if (p->codec_type == AVMEDIA_TYPE_AUDIO) {
            s << ",\"sample_rate\":" << p->sample_rate << ",\"channels\":" << p->ch_layout.nb_channels;
        }
        s << "}";
    }

    std::string report(const std::string &verification) {
        std::string comment = "null";
        if (auto entry = av_dict_get(format->metadata, "comment", nullptr, 0)) {
            auto bytes = std::strlen(entry->value);
            if (bytes <= 1024 * 1024) {
                Digest digest;
                av_sha_update(digest.sha.get(), reinterpret_cast<const uint8_t *>(entry->value), bytes);
                comment = name(digest.finish().c_str());
            }
        }
        std::ostringstream s;
        s << "{\"version\":1,\"bytes\":" << identity.st_size << ",\"container\":" << std::quoted(container)
          << ",\"duration_us\":" << number(format->duration) << ",\"start_us\":" << number(format->start_time)
          << ",\"comment_sha256\":" << comment << ",\"streams\":[";
        for (unsigned i = 0; i < format->nb_streams; ++i) {
            if (i) s << ",";
            stream_report(s, format->streams[i]);
        }
        s << "],\"verification\":" << verification << "}";
        require(s.str().size() < (128 << 10), "video report exceeds the size limit");
        return s.str();
    }

    std::string sample_digest() {
        auto pixel = AVPixelFormat(frame->format);
        int lines[4]{};
        require(av_image_fill_linesizes(lines, pixel, frame->width) >= 0, "cannot inspect video plane strides");
        ptrdiff_t strides[4] = {lines[0], lines[1], lines[2], lines[3]};
        size_t bytes[4]{};
        require(av_image_fill_plane_sizes(bytes, pixel, frame->height, strides) >= 0, "invalid video plane size");
        Digest digest;
        for (int plane = 0; plane < 4; ++plane) {
            if (!bytes[plane]) continue;
            require(frame->data[plane] && lines[plane] > 0 && std::abs(int64_t(frame->linesize[plane])) >= lines[plane],
                    "missing video plane");
            for (size_t y = 0; y < bytes[plane] / lines[plane]; ++y) {
                check();
                av_sha_update(digest.sha.get(), frame->data[plane] + int64_t(y) * frame->linesize[plane], lines[plane]);
            }
        }
        return digest.finish();
    }

    // Only the application's one-video, one-packet-per-tick outputs are eligible for
    // verification. Other local files may be inspected without claiming constant rate.
    std::string verify(int count, AVRational fps, bool full, int threads) {
        const bool tmcd = container == "mov" && format->nb_streams == 2 && is_timecode(format->streams[1]);
        require(format->nb_streams == 1 || tmcd, "unexpected streams in the encoded movie");
        auto stream = format->streams[0];
        if (tmcd)
            require(timecode(stream) && timecode(format->streams[1]) &&
                    !std::strcmp(timecode(stream), timecode(format->streams[1])), "missing or inconsistent MOV timecode");
        auto p = stream->codecpar;
        auto base = stream->time_base;
        require(base.num > 0 && base.den > 0 && fps.num > 0 && fps.den > 0, "invalid time base or frame rate");
        auto expected_rate = fps;
        if (container == "mkv" || container == "webm") {
            // The pinned muxer stores floored nanoseconds per frame and its reader
            // reduces that reciprocal to a rational with a 30000 numerator limit.
            auto nanos = 1000000000LL * fps.den / fps.num;
            av_reduce(&expected_rate.num, &expected_rate.den, 1000000000, nanos, 30000);
        }
        require(av_cmp_q(stream->avg_frame_rate, expected_rate) == 0, "exported frame rate differs from the plan");
        require(!stream->nb_frames || stream->nb_frames == count, "declared video frame count differs from the plan");
        require(stream->start_time == 0 || stream->start_time == AV_NOPTS_VALUE, "unexpected video start time");
        open_decoder(stream, threads);
        auto pts = [&](int64_t tick) { return av_rescale_q(tick, av_inv_q(fps), base); };
        const std::set<int> targets{0, count / 2, count - 1};
        std::ostringstream samples;
        int sampled = 0;
        int decoded = 0;
        int pixel = -1;
        auto decode = [&](AVPacket *input, int target) {
            require(avcodec_send_packet(decoder, input) >= 0, "video decoder rejected a packet");
            for (;;) {
                check();
                av_frame_unref(frame);
                int result = avcodec_receive_frame(decoder, frame);
                if (result == AVERROR(EAGAIN) || result == AVERROR_EOF) return false;
                require(result >= 0 && !(frame->flags & AV_FRAME_FLAG_CORRUPT) && !frame->decode_error_flags,
                        "video contains an undecodable frame");
                if (pixel < 0) pixel = frame->format;
                require(frame->width == p->width && frame->height == p->height && frame->format == pixel,
                        "video dimensions or pixel format changed during decode");
                if (target >= 0 && frame->pts < pts(target)) continue;
                int index = target < 0 ? decoded : target;
                require(index < count && frame->pts == pts(index), "unexpected decoded video timestamp");
                ++decoded;
                if (targets.count(index)) {
                    samples << (sampled++ ? "," : "") << "{\"index\":" << index << ",\"pts\":" << frame->pts
                            << ",\"sha256\":" << std::quoted(sample_digest()) << "}";
                }
                if (target >= 0) return true;
            }
        };

        // B-frames can arrive out of presentation order. The bit set proves that
        // every planned timestamp occurs exactly once without retaining any packets.
        std::vector<bool> seen(size_t(count), false);
        int packets = 0;
        int timecode_packets = 0;
        int64_t dts = AV_NOPTS_VALUE;
        const bool sequential = full || count <= 3;
        while (next()) {
            if (tmcd && packet->stream_index == 1) {
                require(!timecode_packets++ && packet->size == 4 && !(packet->flags & AV_PKT_FLAG_CORRUPT),
                        "invalid MOV timecode packet");
                continue;
            }
            require(packet->stream_index == 0 && packet->size > 0 && packet->pts >= 0 &&
                    !(packet->flags & (AV_PKT_FLAG_CORRUPT | AV_PKT_FLAG_DISCARD)), "invalid video packet");
            if (packet->dts != AV_NOPTS_VALUE) {
                require(dts == AV_NOPTS_VALUE || packet->dts > dts, "non-increasing video decode timestamps");
                dts = packet->dts;
            }
            auto tick = av_rescale_q(packet->pts, base, av_inv_q(fps));
            require(tick >= 0 && tick < count && packet->pts == pts(tick) && !seen[tick],
                    "missing, repeated or off-grid video timestamp");
            seen[tick] = true;
            ++packets;
            if (sequential) decode(packet, -1);
        }
        require(packets == count, "video packet count differs from the planned frame count");
        require(timecode_packets == int(tmcd), "missing MOV timecode packet");
        if (sequential) {
            decode(nullptr, -1);
        } else {
            for (int target : targets) {
                check();
                require(av_seek_frame(format, 0, pts(target), AVSEEK_FLAG_BACKWARD) >= 0,
                        "cannot seek to a representative video frame");
                avcodec_flush_buffers(decoder);
                bool found = false;
                while (next()) {
                    if (tmcd && packet->stream_index == 1) continue;
                    if (decode(packet, target)) { found = true; break; }
                }
                require(found || decode(nullptr, target), "cannot decode a representative video frame");
            }
        }
        require(decoded == (full ? count : int(targets.size())) && sampled == int(targets.size()),
                "decoded frame count differs from the plan");
        std::ostringstream result;
        result << "{\"mode\":\"" << (full ? "full" : "sampled") << "\",\"frames\":" << packets
               << ",\"decoded_frames\":" << decoded << ",\"rate\":" << ratio(fps)
               << ",\"samples\":[" << samples.str() << "]}";
        return result.str();
    }
};
} // namespace video_inspect
