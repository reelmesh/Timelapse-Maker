#pragma once
// Included after the renderer's bounded Graph, Frame, Output and packet helpers.
// Conversion always runs in a fresh CPU worker and reads one already-scoped file.
namespace video_convert {
using video_inspect::Movie;
using video_inspect::require;
using Arguments = std::map<std::string, std::string>;

inline void check_space(Output &out) {
    delivery::check_space(out.file, 0);
}

inline void create_container(Movie &movie, Output &out, bool photos) {
    check(avformat_alloc_output_context2(&out.format, nullptr, photos ? "image2pipe" : nullptr,
                                         out.destination.c_str()), "create converted output format");
    out.format->interrupt_callback = {Movie::interrupted, &movie};
}

inline bool supported_copy(const std::string &suffix, AVCodecID id) {
    const std::string codec = avcodec_get_name(id);
    if (suffix == ".mov" || suffix == ".mp4") {
        if (codec == "h264" || codec == "hevc" || codec == "aac" || codec == "mov_text") return true;
        return suffix == ".mov" && (codec == "prores" || codec == "dnxhd" ||
                                     codec == "pcm_s16le" || codec == "pcm_s24le");
    }
    if (codec == "vp9" || codec == "av1" || codec == "opus" || codec == "vorbis" || codec == "webvtt") return true;
    return suffix == ".mkv" && (codec == "ffv1" || codec == "h264" || codec == "hevc" || codec == "prores" ||
                                codec == "aac" || codec == "subrip" || codec == "ass");
}

// A stream without a display matrix and one carrying the identity are
// equivalent. Rotation alone does not identify a mirror, shear or translation.
using DisplayMatrix = std::array<int32_t, 9>;
inline DisplayMatrix display_matrix(const AVCodecParameters *p) {
    DisplayMatrix matrix{65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30};
    if (auto data = av_packet_side_data_get(p->coded_side_data, p->nb_coded_side_data, AV_PKT_DATA_DISPLAYMATRIX)) {
        require(data->size == sizeof(matrix), "invalid video orientation matrix");
        std::memcpy(matrix.data(), data->data, sizeof(matrix));
    }
    return matrix;
}

inline void rescale_exact(AVPacket *packet, AVRational from, AVRational to) {
    require(from.num > 0 && from.den > 0 && to.num > 0 && to.den > 0, "invalid rewrap time base");
    const auto pts = packet->pts, dts = packet->dts, duration = packet->duration;
    av_packet_rescale_ts(packet, from, to);
    auto exact = [&](int64_t a, int64_t b) {
        if (a == AV_NOPTS_VALUE || b == AV_NOPTS_VALUE) return a == b;
        return __int128_t(a) * from.num * to.den == __int128_t(b) * to.num * from.den;
    };
    require(exact(pts, packet->pts) && exact(dts, packet->dts) && exact(duration, packet->duration),
            "rewrap cannot preserve exact packet timestamps in this container");
}

struct PacketDigest {
    video_inspect::Digest hash;
    int64_t count = 0;
    void append(AVPacket *packet) {
        require(packet->size > 0 && !(packet->flags & AV_PKT_FLAG_CORRUPT) && ++count <= 10000000,
                "invalid or excessive rewrap packets");
        // Verify compressed bytes and timestamps per stream. Interleaving between
        // tracks can change, and the destination muxer may choose another time base.
        int64_t fields[] = {packet->size, packet->pts, packet->dts, packet->duration};
        av_sha_update(hash.sha.get(), reinterpret_cast<const uint8_t *>(fields), sizeof(fields));
        // Priming and end padding live outside the compressed audio bytes.
        // Absent trim and zero samples are equivalent, regardless of reason.
        size_t bytes = 0;
        auto skip = av_packet_get_side_data(packet, AV_PKT_DATA_SKIP_SAMPLES, &bytes);
        require(!skip || bytes >= 8, "invalid rewrap audio trim");
        static constexpr uint8_t no_trim[8]{};
        av_sha_update(hash.sha.get(), skip ? skip : no_trim, sizeof(no_trim));
        av_sha_update(hash.sha.get(), packet->data, packet->size);
    }
};

// Matroska may report EOF without an error or a frame count when its last
// cluster is truncated. Compare the span with a declared video duration when
// available. An audio or subtitle tail can legitimately outlast the picture.
struct PictureSpan {
    int64_t first = INT64_MAX, last = INT64_MIN, duration = 0;
    void observe(int64_t pts, int64_t length) {
        require(pts >= INT64_MIN / 2 && pts <= INT64_MAX / 2,
                "source presentation timestamps are missing or exceed limits");
        first = std::min(first, pts);
        if (pts > last) {
            last = pts;
            duration = length;
        }
    }
    int64_t finish(AVFormatContext *input, AVStream *video, int64_t count) const {
        require(count > 0 && (!video->nb_frames || count == video->nb_frames),
                "source video ended before its declared frame count");
        auto base = video->time_base;
        int64_t tail = duration;
        if (tail <= 0 && video->avg_frame_rate.num > 0 && video->avg_frame_rate.den > 0)
            tail = av_rescale_q(1, av_inv_q(video->avg_frame_rate), base);
        require(tail >= 0 && last - first <= INT64_MAX - tail, "invalid source frame duration");
        if (video->nb_frames) return tail;
        int64_t declared = video->duration;
        int64_t span = last - first + tail;
        if (declared <= 0 && input->nb_streams == 1 && input->duration > 0) {
            declared = av_rescale_q(input->duration, AVRational{1, AV_TIME_BASE}, base);
            require(declared > 0, "source duration exceeds the video time base");
            // A Matroska Segment duration may include the starting offset.
            if (first > 0) declared -= first;
        }
        require(declared <= 0 || (tail > 0 && span >= declared - 2),
                "source video ended before its declared duration");
        return tail;
    }
};

inline void rewrap(Movie &movie, Output &out, bool preflight, uint64_t budget) {
    auto input = movie.format;
    auto suffix = out.destination.extension().string();
    auto source = movie.container;
    require((source == "mov" && suffix == ".mp4") || (source == "mp4" && suffix == ".mov") ||
            (source == "mkv" && suffix == ".webm") || (source == "webm" && suffix == ".mkv"),
            "unsupported rewrap container pair");
    create_container(movie, out, false);
    out.format->avoid_negative_ts = AVFMT_AVOID_NEG_TS_DISABLED;
    for (unsigned i = 0; i < input->nb_streams; ++i) {
        auto src = input->streams[i];
        require(supported_copy(suffix, src->codecpar->codec_id) && !(src->disposition & AV_DISPOSITION_ATTACHED_PIC),
                "cannot rewrap every stream without loss");
        auto dest = avformat_new_stream(out.format, nullptr);
        if (!dest) throw std::bad_alloc();
        check(avcodec_parameters_copy(dest->codecpar, src->codecpar), "copy stream parameters");
        dest->codecpar->codec_tag = 0;
        dest->time_base = src->time_base;
        dest->avg_frame_rate = src->avg_frame_rate;
        dest->sample_aspect_ratio = src->sample_aspect_ratio;
        dest->disposition = src->disposition;
        if (auto language = av_dict_get(src->metadata, "language", nullptr, 0))
            check(av_dict_set(&dest->metadata, "language", language->value, 0), "copy stream language");
    }
    out.begin_file(preflight);
    if (preflight) { movie.require_picture(); return; }
    std::vector<PacketDigest> before(input->nb_streams), after(input->nb_streams);
    PictureSpan span;
    movie.probe_bytes = INT64_MAX;
    int frames = 0;
    while (movie.next()) {
        auto packet = movie.packet;
        auto i = unsigned(packet->stream_index);
        require(i < before.size(), "unexpected rewrap stream");
        auto stream = input->streams[i];
        if (stream->codecpar->codec_type == AVMEDIA_TYPE_VIDEO)
            span.observe(packet->pts, packet->duration);
        before[i].append(packet);
        rescale_exact(packet, stream->time_base, out.format->streams[i]->time_base);
        if (stream->codecpar->codec_type == AVMEDIA_TYPE_VIDEO) {
            delivery_yield::checkpoint();
            ++frames;
            check_space(out);
            std::cout << "frame=" << frames << "\n" << std::flush;
        }
        packet->pos = -1;
        check(av_interleaved_write_frame(out.format, packet), "copy video packet");
    }
    require(frames > 0, "source video contains no pictures");
    for (size_t i = 0; i < before.size(); ++i) {
        auto stream = input->streams[i];
        if (stream->codecpar->codec_type == AVMEDIA_TYPE_VIDEO)
            span.finish(input, stream, before[i].count);
        if (stream->codecpar->codec_type == AVMEDIA_TYPE_AUDIO) {
            require(before[i].count > 0, "source audio stream has no readable packets");
            // A fast-start MOV can reach normal EOF on an audio packet
            // boundary after the last picture. Its index accounts for edits.
            if (source == "mov" || source == "mp4")
                require(before[i].count >= avformat_index_get_entries_count(stream),
                        "source ended before all indexed audio packets were read");
        }
    }
    out.finish();
    Movie copy(budget, 1, movie.cancelled);
    copy.deadline = movie.deadline;
    copy.open_local(out.destination.c_str());
    require(copy.format->nb_streams == before.size(), "rewrap lost or added a stream");
    copy.probe_bytes = INT64_MAX;
    while (copy.next()) {
        auto i = unsigned(copy.packet->stream_index);
        require(i < after.size(), "unexpected copied stream");
        rescale_exact(copy.packet, copy.format->streams[i]->time_base, input->streams[i]->time_base);
        after[i].append(copy.packet);
    }
    for (size_t i = 0; i < before.size(); ++i) {
        auto src = input->streams[i]->codecpar, dst = copy.format->streams[i]->codecpar;
        require(src->codec_id == dst->codec_id &&
                before[i].count == after[i].count && before[i].hash.finish() == after[i].hash.finish(),
                "rewrap changed stream bytes, audio trim or packet timing");
        if (src->codec_type == AVMEDIA_TYPE_VIDEO)
            require(display_matrix(src) == display_matrix(dst), "rewrap changed the video display matrix");
        if (src->codec_type == AVMEDIA_TYPE_AUDIO && src->ch_layout.order != AV_CHANNEL_ORDER_UNSPEC)
            require(!av_channel_layout_compare(&src->ch_layout, &dst->ch_layout), "rewrap changed audio channel layout");
    }
    copy.unchanged(out.destination.c_str());
}

inline int64_t micros(const std::string &text) {
    require(!text.empty() && text.size() <= 12 && text.find_first_not_of("0123456789") == std::string::npos,
            "invalid video interval");
    return std::stoll(text);
}

// All offsets are relative to the first presented frame, even for clips with
// nonzero or negative timestamps. Never infer a frame index from a nominal rate.
struct Selection {
    int64_t start, end, interval;
    AVRational input_base, output_fps;
    std::vector<int> indexes;
    int64_t previous_bin = -1;
    size_t cursor = 0;

    Selection(const Arguments &args, AVRational base)
        : start(micros(args.at("--start-us"))), end(micros(args.at("--end-us"))),
          interval(micros(args.at("--interval-us"))), input_base(base), output_fps(rate(args.at("--output-fps"))) {
        require(!end || end > start, "invalid video interval boundaries");
        require(input_base.num > 0 && input_base.den > 0 && output_fps.num > 0 && output_fps.den > 0 &&
                av_q2d(output_fps) >= 1 && av_q2d(output_fps) <= 120, "invalid video time base or output rate");
        auto &text = args.at("--indexes");
        if (text == "-") return;
        require(!start && !end && !interval && text.size() < 10240, "invalid indexed frame selection");
        for (size_t i = 0;;) {
            size_t comma = text.find(',', i);
            auto entry = text.substr(i, comma - i);
            require(entry.find_first_not_of("0123456789") == std::string::npos, "invalid video frame index");
            int index = integer(entry, 0, 9999999);
            require(indexes.size() < 1024 && (indexes.empty() || index > indexes.back()), "invalid frame index order");
            indexes.push_back(index);
            if (comma == std::string::npos) break;
            i = comma + 1;
        }
    }

    bool selected(int index, int64_t pts) {
        if (!indexes.empty()) {
            if (cursor >= indexes.size() || index != indexes[cursor]) return false;
            ++cursor;
            return true;
        }
        int64_t us = av_rescale_q_rnd(pts, input_base, AVRational{1, 1000000}, AV_ROUND_DOWN);
        require(us >= 0, "video timestamp exceeds supported range");
        if (us < start || (end && us >= end)) return false;
        if (!interval) return true;
        auto bin = (us - start) / interval;
        if (bin == previous_bin) return false;
        previous_bin = bin;
        return true;
    }

    int before(int64_t pts, AVRational base) const {
        // Count output ticks in [start, pts), clamped to end. Preserve exact
        // boundaries at fractional rates rather than rounding to milliseconds.
        using Wide = __int128_t;
        Wide us = Wide(pts) * base.num * 1000000;
        if (end) us = std::min(us, Wide(end) * base.den);
        us -= Wide(start) * base.den;
        if (us <= 0) return 0;
        require(us <= Wide(10000000) * 1000000 * base.den, "excessive source duration");
        Wide denominator = Wide(1000000) * base.den * output_fps.den;
        Wide result = (us * output_fps.num + denominator - 1) / denominator;
        require(result <= 10000000, "converted video exceeds ten million frames");
        return int(result);
    }
};

inline std::string filters_for(const AVCodecParameters *p, const std::string &scale, const std::string &pixel) {
    const auto m = display_matrix(p);
    for (int i : {0, 1, 3, 4})
        require(m[i] == 0 || m[i] == 65536 || m[i] == -65536, "unsupported video orientation scale");
    require(m[0] == m[4] && m[1] == -m[3] && bool(m[0]) != bool(m[1]) &&
            !m[2] && !m[5] && m[8] == (1 << 30), "unsupported mirrored, skewed or perspective video orientation");
    // Phone captures may rotate around the origin then move the result back
    // inside its canvas. Other offsets cannot be represented by transpose.
    auto origin = [&](int32_t a, int32_t b) {
        return -(int64_t(std::min(a, 0)) * p->width + int64_t(std::min(b, 0)) * p->height);
    };
    require((!m[6] && !m[7]) || (m[6] == origin(m[0], m[3]) && m[7] == origin(m[1], m[4])),
            "unsupported translated video orientation");
    auto angle = Movie::rotation(p);
    std::string graph;
    if (angle == 90) graph = "transpose=cclock,";
    else if (angle == -90) graph = "transpose=clock,";
    else if (std::abs(angle) == 180) graph = "hflip,vflip,";
    else require(!angle, "unsupported video orientation");
    if (scale != "original") {
        const int width = scale == "720p" ? 1280 : scale == "1080p" ? 1920 : scale == "4k" ? 3840 : 0;
        require(width, "unsupported video size");
        graph += "scale=" + std::to_string(width) + ":-2:flags=lanczos,";
    }
    return graph + "format=" + pixel;
}

struct Encoder {
    Movie &movie;
    Output &out;
    Selection &selection;
    const Arguments &args;
    const photos::Options &options;
    const photos::Profile *photo;
    AVStream *stream;
    uint64_t budget;
    Graph graph;
    Packet compressed;
    Frame filtered;
    bool linearize = false;
    int encoded = 0;
    // The filter graph is configured once, including the input matrix,
    // range and pixel aspect. Check every decoded frame, even skipped ones.
    using SourceLayout = std::array<int64_t, 6>;
    SourceLayout source_layout{};
    static SourceLayout input_layout(const AVFrame *picture) {
        const auto aspect = picture->sample_aspect_ratio;
        return {picture->format, picture->colorspace, picture->color_range, picture->chroma_location,
                aspect.num ? aspect.num : 1, aspect.den ? aspect.den : 1};
    }
    struct CloseFile { void operator()(FILE *file) const { std::fclose(file); } };
    std::unique_ptr<FILE, CloseFile> timing;

    Encoder(Movie &input, Output &output, Selection &plan, const Arguments &arguments,
            const photos::Options &params, AVStream *video, uint64_t memory)
        : movie(input), out(output), selection(plan), args(arguments), options(params), photo(nullptr),
          stream(video), budget(memory) {
        const auto &name = args.at("--encoder");
        const auto &pixel = args.at("--pixel-format");
        if (args.at("--conversion-mode") == "frames")
            photo = &photos::validate(name == "png", name, pixel, options);
        else {
            require(name != "h264_nvenc" && name != "hevc_nvenc", "video conversion requires a CPU encoder");
            delivery::validate(name, pixel, out.destination, options);
        }
    }

    void open(AVFrame *input, bool preflight) {
        auto codec = avcodec_find_encoder_by_name(args.at("--encoder").c_str());
        auto pixel = av_get_pix_fmt(args.at("--pixel-format").c_str());
        require(codec && pixel != AV_PIX_FMT_NONE, "video conversion encoder unavailable");
        const auto *desc = av_pix_fmt_desc_get(AVPixelFormat(input->format));
        require(desc && !(desc->flags & AV_PIX_FMT_FLAG_ALPHA), "video conversion requires opaque inputs");
        require(input->color_trc != AVCOL_TRC_SMPTE2084 && input->color_trc != AVCOL_TRC_ARIB_STD_B67,
                "HDR video conversion is unavailable");
        auto fps = selection.output_fps;
        auto graph_text = filters_for(stream->codecpar, args.at("--scale"), args.at("--pixel-format"));
        auto space = AVCOL_SPC_UNSPECIFIED;
        if (photo && photo->id == "jpeg") space = AVCOL_SPC_SMPTE170M;
        else if (!(av_pix_fmt_desc_get(pixel)->flags & AV_PIX_FMT_FLAG_RGB) && input->color_primaries == AVCOL_PRI_BT709)
            space = AVCOL_SPC_BT709;
        graph.init(input, av_inv_q(fps), fps, graph_text, codec, space);
        int width = av_buffersink_get_w(graph.sink), height = av_buffersink_get_h(graph.sink);
        require(width >= 2 && height >= 2 && width <= 32768 && height <= 32768, "unsupported video geometry");
        auto layout = av_pix_fmt_desc_get(pixel);
        require(!((layout->log2_chroma_w && width % 2) || (layout->log2_chroma_h && height % 2)),
                "video dimensions do not support the requested chroma layout");
        if (codec->id == AV_CODEC_ID_DNXHD) require(width >= 256 && height >= 120, "DNxHR requires at least 256 × 120");
        uint64_t pixels = uint64_t(width) * height;
        uint64_t estimate = (64ull << 20) + uint64_t(input->width) * input->height * 64 + pixels * 64;
        estimate += delivery::encoder_scratch(codec, width, height);
        if (photo) {
            require(pixels <= (uint64_t(INT32_MAX) - (1 << 20)) / (photo->id == "exr" ? 20 : 13),
                    "photo dimensions exceed encoder limits");
            if (photo->id == "webp") require(width <= 16383 && height <= 16383, "unsupported WebP dimensions");
            if (photo->id == "exr") {
                require(input->color_primaries == AVCOL_PRI_BT709 &&
                        (input->color_trc == AVCOL_TRC_IEC61966_2_1 || input->color_trc == AVCOL_TRC_LINEAR),
                        "OpenEXR extraction requires sRGB or linear BT.709 video");
                linearize = input->color_trc == AVCOL_TRC_IEC61966_2_1;
            }
            estimate += pixels * (photo->id == "exr" ? 96 : photo->id == "webp" ? 48 : 16);
        }
        require(estimate <= budget, "video conversion exceeds the working memory budget");
        create_container(movie, out, bool(photo));
        auto encoder = out.encoder = avcodec_alloc_context3(codec);
        if (!encoder) throw std::bad_alloc();
        encoder->width = width;
        encoder->height = height;
        encoder->pix_fmt = pixel;
        encoder->framerate = fps;
        encoder->time_base = av_inv_q(fps);
        encoder->color_primaries = input->color_primaries;
        encoder->color_trc = linearize ? AVCOL_TRC_LINEAR : input->color_trc;
        encoder->color_range = av_buffersink_get_color_range(graph.sink);
        encoder->colorspace = av_buffersink_get_colorspace(graph.sink);
        delivery::configure_encoder(encoder, stage_threads(photo ? 1 : 2));
        encoder->sample_aspect_ratio = av_buffersink_get_sample_aspect_ratio(graph.sink);
        if (!encoder->sample_aspect_ratio.num) encoder->sample_aspect_ratio = {1, 1};
        if (photo && photo->id == "jpeg") {
            encoder->flags |= AV_CODEC_FLAG_QSCALE;
            encoder->global_quality = 2 * FF_QP2LAMBDA;
            encoder->color_range = AVCOL_RANGE_JPEG;
        }
        if (out.format->oformat->flags & AVFMT_GLOBALHEADER) encoder->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
        AVDictionary *config = nullptr;
        for (auto &[key, value] : options)
            if (av_dict_set(&config, key.c_str(), value.c_str(), 0) < 0) {
                av_dict_free(&config);
                throw std::bad_alloc();
            }
        int result = avcodec_open2(encoder, codec, &config);
        bool unused = av_dict_count(config) != 0;
        av_dict_free(&config);
        check(result, "open conversion encoder");
        require(!unused, "unsupported video conversion options");
        out.stream = avformat_new_stream(out.format, nullptr);
        if (!out.stream) throw std::bad_alloc();
        out.stream->avg_frame_rate = fps;
        out.stream->time_base = encoder->time_base;
        // Matroska writes the display dimensions from AVStream, independently
        // of the ratio in the encoder parameters. Transpose inverts this ratio.
        if (!photo) out.stream->sample_aspect_ratio = encoder->sample_aspect_ratio;
        check(avcodec_parameters_from_context(out.stream->codecpar, encoder), "configure converted stream");
        if (preflight || !photo) out.begin_file(preflight);
        else {
            out.photos = std::make_unique<photos::Sequence>(out.temporary, out.destination, *photo, 0, interrupt);
            out.photos->open_checks(encoder, budget);
        }
        if (preflight) return;
        auto path = out.destination.parent_path() / ".ptm-video-timing";
        timing.reset(std::fopen(path.c_str(), "wbx"));
        require(bool(timing), "cannot create conversion timing record");
        const auto base = stream->time_base;
        int written = !photo && selection.indexes.empty() && !selection.interval
            ? std::fprintf(timing.get(), "PTM2 %d %d %d/%d %d/%d\n", width, height,
                           base.num, base.den, fps.num, fps.den)
            : std::fprintf(timing.get(), "PTM1 %d %d %d/%d\n", width, height, base.num, base.den);
        require(written > 0, "cannot write conversion timing record");
    }

    void emit(AVFrame *frame, int index, int64_t pts) {
        movie.check();
        check_space(out);
        require(encoded < 10000000, "video output frame count exceeds the limit");
        frame->pts = encoded;
        frame->duration = 1;
        check(av_buffersrc_add_frame_flags(graph.source, frame, AV_BUFFERSRC_FLAG_KEEP_REF), "convert decoded frame");
        check(av_buffersink_get_frame(graph.sink, filtered.p), "receive converted frame");
        require(filtered.p->format == out.encoder->pix_fmt && filtered.p->width == out.encoder->width &&
                filtered.p->height == out.encoder->height, "conversion format changed during decode");
        while (filtered.p->nb_side_data)
            av_frame_remove_side_data(filtered.p, filtered.p->side_data[0]->type);
        av_dict_free(&filtered.p->metadata);
        filtered.p->color_primaries = out.encoder->color_primaries;
        filtered.p->color_trc = out.encoder->color_trc;
        filtered.p->color_range = out.encoder->color_range;
        filtered.p->colorspace = out.encoder->colorspace;
        filtered.p->pts = encoded;
        filtered.p->duration = 1;
        filtered.p->pict_type = AV_PICTURE_TYPE_NONE;
        if (linearize) photos::linearize(filtered.p, interrupt);
        if (photo && photo->id == "tiff") out.photos->remember_tiff(filtered.p);
        if (photo && photo->id == "jpeg") filtered.p->quality = out.encoder->global_quality;
        check(avcodec_send_frame(out.encoder, filtered.p), "encode converted frame");
        av_frame_unref(filtered.p);
        write_packets(out, compressed);
        require(std::fprintf(timing.get(), "%d %lld\n", index, static_cast<long long>(pts)) > 0,
                "cannot write conversion timing record");
        ++encoded;
    }

    void finish() {
        require(encoded > 0 && selection.cursor == selection.indexes.size(), "incomplete video frame selection");
        require(!std::fclose(timing.release()), "cannot finish video timing record");
        check(avcodec_send_frame(out.encoder, nullptr), "finish converted video");
        write_packets(out, compressed);
        out.finish();
    }
};

inline void decode(Movie &movie, Output &out, const Arguments &args, const photos::Options &options,
                   AVStream *video, bool preflight, uint64_t budget) {
    const auto streams = movie.format->nb_streams;
    require(integer(args.at("--omit-other-streams"), 0, 1) || streams == 1,
            "explicit approval required to omit other streams");
    const auto orientation = display_matrix(video->codecpar);
    Selection selection(args, video->time_base);
    Encoder encoder(movie, out, selection, args, options, video, budget);
    const bool preserve_duration = !encoder.photo && selection.indexes.empty() && !selection.interval;
    movie.open_decoder(video, stage_threads(2));
    Frame previous;
    int decoded = 0;
    PictureSpan span;
    int64_t last = -1;
    // Matroska often rounds a 24 fps picture to 42 ms. Treating 42 ms as an
    // exact boundary would duplicate the first picture and drop the second.
    // Recover the declared cadence only while every timestamp agrees with it
    // at the actual stream precision. Large jumps keep their missing slots.
    const auto base = video->time_base;
    const auto period = av_inv_q(video->avg_frame_rate);
    bool aligned = period.num > 0 && period.den > 0 && av_cmp_q(period, base) >= 0;
    int64_t slot = 0;
    auto emit_until = [&](int64_t stop, AVRational clock) {
        int count = selection.before(stop, clock);
        while (encoder.encoded < count) encoder.emit(previous.p, decoded - 1, last);
    };
    auto receive = [&](AVPacket *packet) {
        check(avcodec_send_packet(movie.decoder, packet), "decode video packet");
        for (;;) {
            movie.check();
            auto frame = movie.frame;
            av_frame_unref(frame);
            int result = avcodec_receive_frame(movie.decoder, frame);
            if (result == AVERROR_EOF || result == AVERROR(EAGAIN)) break;
            check(result, "decode source video frame");
            require(!(frame->flags & AV_FRAME_FLAG_CORRUPT) && !frame->decode_error_flags &&
                    frame->width == video->codecpar->width && frame->height == video->codecpar->height,
                    "invalid or changing source raster");
            if (auto matrix = av_frame_get_side_data(frame, AV_FRAME_DATA_DISPLAYMATRIX))
                require(matrix->size == sizeof(orientation) &&
                        !std::memcmp(matrix->data, orientation.data(), sizeof(orientation)),
                        "source video orientation changed during conversion");
            require(decoded < 10000000, "source exceeds ten million frames");
            span.observe(frame->pts, frame->duration);
            // A container can supply the only pixel aspect (e.g. FFV1 in
            // Matroska). Check the raw decoder layout before that override
            // so a change in the bitstream cannot be hidden by the container.
            const auto layout = Encoder::input_layout(frame);
            frame->sample_aspect_ratio = av_guess_sample_aspect_ratio(movie.format, video, frame);
            if (!decoded) {
                encoder.source_layout = layout;
                encoder.open(frame, preflight);
                if (preflight) return true;
            }
            require(layout == encoder.source_layout &&
                    frame->color_primaries == out.encoder->color_primaries &&
                    frame->color_trc == (encoder.linearize ? AVCOL_TRC_IEC61966_2_1 : out.encoder->color_trc),
                    "source colour, chroma, bit depth or pixel aspect changed during conversion");
            int64_t pts = frame->pts - span.first;
            require(pts > last, "presentation timestamps must strictly increase");
            if (preserve_duration) {
                if (decoded) {
                    if (aligned) {
                        auto current = av_rescale_q(pts, base, period);
                        aligned = current > slot && current < INT64_MAX && av_rescale_q(current, period, base) == pts;
                        if (aligned) slot = current;
                    }
                    if (aligned) emit_until(slot, period);
                    else emit_until(pts, base);
                }
                av_frame_unref(previous.p);
                av_frame_move_ref(previous.p, frame);
            } else if (selection.selected(decoded, pts)) {
                encoder.emit(frame, decoded, pts);
            }
            last = pts;
            std::cout << "frame=" << ++decoded << "\n" << std::flush;
        }
        return false;
    };
    while (movie.next()) {
        auto packet = movie.packet;
        require(movie.format->nb_streams == streams && unsigned(packet->stream_index) < streams,
                "source stream inventory changed during conversion");
        if (packet->stream_index != video->index) continue;
        delivery_yield::checkpoint();
        require(!(packet->flags & AV_PKT_FLAG_CORRUPT) && packet->size, "invalid source video packet");
        if (receive(packet)) return;
    }
    if (receive(nullptr)) return;
    auto last_duration = span.finish(movie.format, video, decoded);
    if (preserve_duration) {
        require(last_duration > 0 && last <= INT64_MAX - last_duration, "missing final source frame duration");
        if (aligned && last_duration >= av_rescale_q_rnd(1, period, base, AV_ROUND_DOWN) &&
            last_duration <= av_rescale_q_rnd(1, period, base, AV_ROUND_UP))
            emit_until(slot + 1, period);
        else
            emit_until(last + last_duration, base);
    }
    encoder.finish();
}

inline void run(const Arguments &args, const photos::Options &options) {
    const auto &mode = args.at("--conversion-mode");
    const auto &source = args.at("--convert-video");
    bool copy = mode == "rewrap";
    bool preflight = args.count("--preflight") && integer(args.at("--preflight"), 0, 1);
    require((copy || mode == "frames" || mode == "transcode") && (!copy || options.empty()) &&
            args.size() == (copy ? 6u : 15u) + args.count("--preflight"), "invalid video conversion request");
    auto budget = uint64_t(integer(args.at("--memory-mib"), 64, 1048576)) << 20;
    auto timeout = integer(args.at("--timeout-ms"), 1, 3600000);
    Output out;
    out.destination = fs::path(args.at("--output")).lexically_normal();
    out.temporary = fs::path(args.at("--temporary")).lexically_normal();
    require(out.destination.is_absolute() && out.temporary.is_absolute() &&
            out.temporary.filename() == out.destination.filename() &&
            out.temporary.parent_path().parent_path() == out.destination.parent_path() &&
            out.temporary.parent_path().filename().string().rfind(".ptm-job-", 0) == 0 &&
            !fs::exists(fs::symlink_status(out.destination)) &&
            !fs::exists(fs::symlink_status(out.temporary)), "conversion requires private new output paths");
    MemoryBudget memory(budget, "cpu");
    std::signal(SIGTERM, stop);
    std::signal(SIGINT, stop);
    av_log_set_level(AV_LOG_QUIET);
    Movie movie(budget, timeout, interrupt);
    movie.open_local(source.c_str());
    AVStream *video = nullptr;
    for (unsigned i = 0; i < movie.format->nb_streams; ++i) {
        auto stream = movie.format->streams[i];
        if (stream->codecpar->codec_type != AVMEDIA_TYPE_VIDEO || (stream->disposition & AV_DISPOSITION_ATTACHED_PIC))
            continue;
        require(!video, "video conversion needs one main video stream");
        video = stream;
    }
    require(video, "no local video stream available");
    if (copy) rewrap(movie, out, preflight, budget);
    else decode(movie, out, args, options, video, preflight, budget);
    movie.unchanged(source.c_str());
    std::cout << (preflight ? "preflight=ok\n" : "progress=end\n") << std::flush;
}
} // namespace video_convert
