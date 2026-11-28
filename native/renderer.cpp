#include "resample.hpp"
#include "color.hpp"
#include "exposure.hpp"
#include "memory.hpp"
#include <csignal>
#include <array>
#include <exception>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <fstream>
#include <future>
#include <iomanip>
#include <map>
#include <memory>
#include <string>
#include <dlfcn.h>
#include <unistd.h>
#include <poll.h>
#include <cerrno>
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavfilter/avfilter.h>
#include <libavfilter/buffersrc.h>
#include <libavfilter/buffersink.h>
#include <libavutil/error.h>
#include <libavutil/imgutils.h>
#include <libavutil/opt.h>
#include <libavutil/pixdesc.h>
}
namespace fs = std::filesystem;
namespace {
volatile std::sig_atomic_t cancelled = 0;
void stop(int) { cancelled = 1; }
int interrupt(void *) { return cancelled != 0 || memory_exceeded.load(); }
void check(int code, const char *operation) {
    if (code < 0) {
        char error[AV_ERROR_MAX_STRING_SIZE];
        av_strerror(code, error, sizeof(error));
        throw std::runtime_error(std::string(operation) + ": " + error);
    }
}
int integer(const std::string &text, int minimum, int maximum) {
    size_t end = 0;
    int value = std::stoi(text, &end);
    if (end != text.size() || value < minimum || value > maximum)
        throw std::runtime_error("invalid integer: " + text);
    return value;
}
AVRational rate(const std::string &text) {
    size_t end = 0;
    double value = std::stod(text, &end);
    if (end != text.size() || !std::isfinite(value) || value <= 0 || value > 1000)
        throw std::runtime_error("invalid frame rate");
    return av_d2q(value, 1000000);
}
struct Frame {
    AVFrame *p = av_frame_alloc();
    Frame() {
        if (!p)
            throw std::bad_alloc();
    }
    ~Frame() { av_frame_free(&p); }
    Frame(const Frame &) = delete;
    Frame &operator=(const Frame &) = delete;
};
struct Packet {
    AVPacket *p = av_packet_alloc();
    Packet() {
        if (!p)
            throw std::bad_alloc();
    }
    ~Packet() { av_packet_free(&p); }
};
struct Graph {
    AVFilterGraph *graph = nullptr;
    AVFilterContext *source = nullptr, *sink = nullptr;
    ~Graph() { avfilter_graph_free(&graph); }
    void init(const AVFrame *frame, AVRational timebase, AVRational fps, const std::string &filters,
              const AVCodec *encoder = nullptr, AVColorSpace output_space = AVCOL_SPC_UNSPECIFIED, int threads = 2) {
        graph = avfilter_graph_alloc();
        if (!graph)
            throw std::bad_alloc();
        graph->nb_threads = threads;
        char args[256];
        std::snprintf(args, sizeof(args),
                      "video_size=%dx%d:pix_fmt=%d:time_base=%d/%d:pixel_aspect=%d/%d:frame_rate=%d/"
                      "%d:colorspace=%d:range=%d",
                      frame->width, frame->height, frame->format, timebase.num, timebase.den,
                      frame->sample_aspect_ratio.num ? frame->sample_aspect_ratio.num : 1,
                      frame->sample_aspect_ratio.den ? frame->sample_aspect_ratio.den : 1, fps.num, fps.den,
                      frame->colorspace, frame->color_range);
        check(avfilter_graph_create_filter(&source, avfilter_get_by_name("buffer"), "source", args, nullptr,
                                           graph),
              "create source filter");
        sink = avfilter_graph_alloc_filter(graph, avfilter_get_by_name("buffersink"), "sink");
        if (!sink)
            throw std::bad_alloc();
        if (encoder) {
            const void *ranges = nullptr;
            int count = 0;
            check(avcodec_get_supported_config(nullptr, encoder, AV_CODEC_CONFIG_COLOR_RANGE, 0, &ranges,
                                               &count),
                  "query encoder color ranges");
            if (ranges && count)
                check(av_opt_set_array(sink, "colorranges", AV_OPT_SEARCH_CHILDREN, 0, count, AV_OPT_TYPE_INT,
                                       ranges),
                      "constrain output color range");
        }
        if (output_space != AVCOL_SPC_UNSPECIFIED)
            check(av_opt_set_array(sink, "colorspaces", AV_OPT_SEARCH_CHILDREN, 0, 1, AV_OPT_TYPE_INT,
                                   &output_space),
                  "constrain managed output matrix");
        check(avfilter_init_str(sink, nullptr), "initialize sink filter");
        AVFilterInOut *inputs = avfilter_inout_alloc(), *outputs = avfilter_inout_alloc();
        if (!inputs || !outputs) {
            avfilter_inout_free(&inputs);
            avfilter_inout_free(&outputs);
            throw std::bad_alloc();
        }
        outputs->name = av_strdup("in");
        outputs->filter_ctx = source;
        outputs->pad_idx = 0;
        inputs->name = av_strdup("out");
        inputs->filter_ctx = sink;
        inputs->pad_idx = 0;
        int code = avfilter_graph_parse_ptr(graph, filters.c_str(), &inputs, &outputs, nullptr);
        avfilter_inout_free(&inputs);
        avfilter_inout_free(&outputs);
        check(code, "parse processing graph");
        check(avfilter_graph_config(graph, nullptr), "configure processing graph");
    }
};
struct GPU {
    void *library = nullptr;
    void *context = nullptr;
    PtmProcess process = nullptr;
    PtmProcessExposure process_exposure = nullptr;
    PtmDestroy destroy = nullptr;
    std::vector<int> shape;
    std::string selected, location;
    uint64_t limit = 0;
    void reset() {
        if (context)
            destroy(context);
        if (library)
            dlclose(library);
        context = library = nullptr;
    }
    ~GPU() { reset(); }
    bool open(const std::string &backend, const fs::path &directory, const PtmGeometry &geometry,
              uint64_t budget, std::string &message) {
        std::vector<int> dimensions{geometry.sw, geometry.sh, geometry.x, geometry.y,
                                    geometry.cw, geometry.ch, geometry.dw, geometry.dh};
        if (context && selected == backend && location == directory.string() && limit == budget && shape == dimensions) {
            std::cerr << "gpu_context=reused\n";
            return true;
        }
        reset();
        selected = backend; location = directory.string(); limit = budget; shape = std::move(dimensions);
        library = dlopen((directory / ("timelapse-" + backend + ".so")).c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!library) {
            message = dlerror();
            return false;
        }
        auto create = reinterpret_cast<PtmCreate>(dlsym(library, "ptm_gpu_create"));
        process = reinterpret_cast<PtmProcess>(dlsym(library, "ptm_gpu_process"));
        process_exposure = reinterpret_cast<PtmProcessExposure>(dlsym(library, "ptm_gpu_process_exposure"));
        destroy = reinterpret_cast<PtmDestroy>(dlsym(library, "ptm_gpu_destroy"));
        if (!create || !process || !process_exposure || !destroy) {
            message = "incompatible GPU module";
            dlclose(library);
            library = nullptr;
            return false;
        }
        char error[512]{};
        context = create(&geometry, budget, directory.c_str(), error, sizeof(error));
        if (!context) {
            message = error;
            dlclose(library);
            library = nullptr;
            return false;
        }
        std::cerr << "gpu_context=created\n";
        return true;
    }
};
struct Output {
    AVFormatContext *format = nullptr;
    AVCodecContext *encoder = nullptr;
    AVStream *stream = nullptr;
    AVIOContext *io = nullptr;
    FILE *file = nullptr;
    AVIOContext *probe_io = nullptr;
    fs::path temporary, destination;
    bool owns = false, overwrite = false;
    ~Output() {
        avcodec_free_context(&encoder);
        if (probe_io) {
            uint8_t *buffer = nullptr;
            avio_close_dyn_buf(probe_io, &buffer);
            av_free(buffer);
        }
        if (format) {
            format->pb = nullptr;
            avformat_free_context(format);
        }
        if (io) {
            av_freep(&io->buffer);
            avio_context_free(&io);
        }
        if (file)
            std::fclose(file);
        if (owns) {
            std::error_code ignored;
            fs::remove(temporary, ignored);
        }
    }
    static int write(void *state, const uint8_t *buffer, int size) {
        auto &out = *static_cast<Output *>(state);
        if (cancelled || memory_exceeded.load())
            return AVERROR_EXIT;
        size_t written = std::fwrite(buffer, 1, size, out.file);
        return written == size_t(size) ? size : AVERROR(errno ? errno : EIO);
    }
    static int64_t seek(void *state, int64_t offset, int whence) {
        auto &out = *static_cast<Output *>(state);
        if (whence == AVSEEK_SIZE) {
            auto old = ftello(out.file);
            if (fseeko(out.file, 0, SEEK_END))
                return AVERROR(errno);
            auto size = ftello(out.file);
            if (fseeko(out.file, old, SEEK_SET))
                return AVERROR(errno);
            return size;
        }
        if (fseeko(out.file, offset, whence & ~AVSEEK_FORCE))
            return AVERROR(errno);
        return ftello(out.file);
    }
    void finish(bool durable = true) {
        if (format) {
            check(av_write_trailer(format), "finish output container");
            avio_flush(io);
            check(io->error, "flush output");
        }
        if (std::fflush(file) || (durable && fsync(fileno(file))))
            throw std::runtime_error("flush output file failed");
        int code = std::fclose(file);
        file = nullptr;
        if (code)
            throw std::runtime_error("close output file failed");
        if (cancelled || memory_exceeded.load())
            throw std::runtime_error("cancelled");
        if (overwrite)
            fs::rename(temporary, destination);
        else {
            fs::create_hard_link(temporary, destination);
            fs::remove(temporary);
        }
        owns = false;
    }
};
void open_display_cache(Output &out, const PtmGeometry &geometry, int frames, uint64_t limit) {
    if (geometry.dw > 1280 || geometry.dh > 1280 ||
        32 + uint64_t(geometry.dw) * geometry.dh * 3 * frames > limit)
        throw std::runtime_error("prepared playback exceeds its disk budget; use a shorter sequence");
    out.file = std::fopen(out.temporary.c_str(), "wbx");
    if (!out.file)
        throw std::runtime_error("cannot exclusively create playback cache");
    out.owns = true;
    std::array<uint8_t, 32> header{'P', 'T', 'M', 'C', 'A', 'C', 'H', 'E'};
    std::array<uint32_t, 6> fields{1, uint32_t(geometry.sw), uint32_t(geometry.sh),
                                 uint32_t(geometry.dw), uint32_t(geometry.dh), uint32_t(frames)};
    for (size_t i = 0; i < fields.size(); ++i)
        for (int b = 0; b < 4; ++b)
            header[8 + i * 4 + b] = uint8_t(fields[i] >> (8 * b));
    check(Output::write(&out, header.data(), header.size()), "write playback header");
}
void display_cache_frame(Output &out, const AVFrame *frame, const PtmGeometry &geometry, std::vector<uint8_t> &row) {
    if (frame->format != AV_PIX_FMT_RGB48BE || frame->width != geometry.dw || frame->height != geometry.dh)
        throw std::runtime_error("playback cache requires bounded RGB48 processing");
    row.resize(size_t(frame->width) * 3);
    for (int y = 0; y < frame->height; ++y) {
        auto source = frame->data[0] + size_t(y) * frame->linesize[0];
        // Match GdkPixbuf's 16-bit PNG display conversion; working/export precision stays 16-bit.
        for (size_t x = 0; x < row.size(); ++x)
            row[x] = source[x * 2];
        check(Output::write(&out, row.data(), row.size()), "write playback frame");
    }
}
struct Input {
    AVFormatContext *format = nullptr;
    AVCodecContext *decoder = nullptr;
    void open_decoder(const AVCodec *codec, const AVCodecParameters *parameters, uint64_t budget, int threads) {
        decoder = avcodec_alloc_context3(codec);
        if (!decoder)
            throw std::bad_alloc();
        check(avcodec_parameters_to_context(decoder, parameters), "initialize decoder");
        decoder->thread_count = threads;
        decoder->max_pixels = (budget - 64 * 1024 * 1024) / 64;
        decoder->err_recognition = AV_EF_CRCCHECK | AV_EF_BITSTREAM | AV_EF_BUFFER;
        check(avcodec_open2(decoder, codec, nullptr), "open decoder");
    }
    ~Input() {
        avcodec_free_context(&decoder);
        avformat_close_input(&format);
    }
};
// Each slot owns one packet and one decoded frame; the consumer preserves source order.
class ImageDecoder {
    Input input_;
    Packet packet_;
    Frame frame_;
    std::mutex mutex_;
    std::condition_variable wake_;
    bool requested_ = false, ready_ = false, stopped_ = false;
    std::exception_ptr error_;
    std::thread worker_;

  public:
    ImageDecoder(const AVCodec *codec, const AVCodecParameters *parameters, uint64_t budget) {
        input_.open_decoder(codec, parameters, budget, 1);
        worker_ = std::thread([this] {
            std::unique_lock<std::mutex> lock(mutex_);
            for (;;) {
                wake_.wait(lock, [this] { return requested_ || stopped_; });
                if (stopped_)
                    return;
                lock.unlock();
                std::exception_ptr error;
                try {
                    check(avcodec_send_packet(input_.decoder, packet_.p), "send image packet");
                    check(avcodec_receive_frame(input_.decoder, frame_.p), "decode source image");
                } catch (...) {
                    error = std::current_exception();
                }
                av_packet_unref(packet_.p);
                lock.lock();
                error_ = error;
                requested_ = false;
                ready_ = true;
                wake_.notify_one();
            }
        });
    }
    ~ImageDecoder() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            stopped_ = true;
        }
        wake_.notify_one();
        if (worker_.joinable())
            worker_.join();
    }
    void submit(AVPacket *packet) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (requested_ || ready_)
            throw std::logic_error("image decode slot is busy");
        av_packet_move_ref(packet_.p, packet);
        requested_ = true;
        wake_.notify_one();
    }
    void take(AVFrame *frame) {
        std::unique_lock<std::mutex> lock(mutex_);
        wake_.wait(lock, [this] { return ready_; });
        if (error_)
            std::rethrow_exception(error_);
        av_frame_unref(frame);
        av_frame_move_ref(frame, frame_.p);
        ready_ = false;
    }
};
struct Pool {
    AVBufferPool *p = nullptr;
    ~Pool() { av_buffer_pool_uninit(&p); }
};
void caps() {
    std::cout << "{\"protocol\":1,\"ffmpeg\":\"" << av_version_info() << "\",\"license\":\""
              << avcodec_license() << "\",\"configuration\":" << std::quoted(avcodec_configuration())
              << ",\"encoders\":[";
    void *state = nullptr;
    bool first = true;
    while (auto codec = av_codec_iterate(&state))
        if (av_codec_is_encoder(codec)) {
            std::cout << (first ? "" : ",") << "\"" << codec->name << "\"";
            first = false;
        }
    std::cout << "],\"encoder_details\":{";
    state = nullptr;
    first = true;
    while (auto codec = av_codec_iterate(&state)) {
        if (!av_codec_is_encoder(codec) || codec->type != AVMEDIA_TYPE_VIDEO)
            continue;
        const void *formats = nullptr;
        int count = 0;
        check(avcodec_get_supported_config(nullptr, codec, AV_CODEC_CONFIG_PIX_FORMAT, 0, &formats, &count),
              "query encoder formats");
        std::cout << (first ? "" : ",") << std::quoted(codec->name) << ":{\"pixel_formats\":";
        first = false;
        if (!formats) {
            std::cout << "null";
        } else {
            std::cout << "[";
            for (int i = 0; i < count; ++i)
                std::cout << (i ? "," : "")
                          << std::quoted(av_get_pix_fmt_name(static_cast<const AVPixelFormat *>(formats)[i]));
            std::cout << "]";
        }
        std::cout << "}";
    }
    std::cout << "},\"combined_export\":true,\"preflight\":true,\"icc_sdr\":true,\"still_preview\":"
              << (avcodec_find_encoder_by_name("png") && av_guess_format("image2pipe", nullptr, nullptr) ? "true" : "false")
              << ",\"preview_cache\":true,\"exposure_analysis\":true,\"gpu_memory_policy\":\"cgroup-v2-required\",\"lcms_"
                 "version\":"
              << cmsGetEncodedCMMversion() << "}\n";
}
} // namespace
struct Combined {
    Output output;
    std::map<std::string, std::string> configuration;
    std::vector<std::pair<std::string, std::string>> options;
    int64_t frames = 0, inputs = 0;
};
void write_packets(Output &out, Packet &packet) {
    for (;;) {
        int result = avcodec_receive_packet(out.encoder, packet.p);
        if (result == AVERROR(EAGAIN) || result == AVERROR_EOF) return;
        check(result, "receive encoder packet");
        av_packet_rescale_ts(packet.p, out.encoder->time_base, out.stream->time_base);
        packet.p->stream_index = out.stream->index;
        check(av_interleaved_write_frame(out.format, packet.p), "write encoded packet");
        av_packet_unref(packet.p);
    }
}
int render(int argc, char **argv, GPU *retained = nullptr,
           const std::map<std::string, std::string> *configuration = nullptr, Combined *combined = nullptr) {
    try {
        av_log_set_level(AV_LOG_ERROR);
        if (!retained && argc == 2 && std::string(argv[1]) == "--capabilities") {
            caps();
            return 0;
        }
        std::map<std::string, std::string> args;
        std::vector<std::pair<std::string, std::string>> options;
        for (int i = 1; i < argc; ++i) {
            std::string key = argv[i];
            if (key == "--ptm-native=1")
                continue;
            if (key == "--option") {
                if (i + 2 >= argc)
                    throw std::runtime_error("missing encoder option");
                options.emplace_back(argv[i + 1], argv[i + 2]);
                i += 2;
                continue;
            }
            if (i + 1 >= argc || key.rfind("--", 0) != 0 || args.count(key))
                throw std::runtime_error("invalid or repeated argument");
            args[key] = argv[++i];
        }
        for (const std::string key : {"--filter", "--gpu-filter"}) {
            const std::string file_key = key + "-file";
            if (args.count(file_key)) {
                if (args.count(key))
                    throw std::runtime_error("processing graph supplied both inline and in a file");
                const fs::path path(args.at(file_key));
                if (!fs::is_regular_file(path) || fs::file_size(path) > 1024 * 1024)
                    throw std::runtime_error("processing graph file must be regular and at most 1 MiB");
                std::ifstream file(path, std::ios::binary);
                std::string graph(1024 * 1024 + 1, '\0');
                file.read(graph.data(), graph.size());
                graph.resize(file.gcount());
                if (file.bad() || graph.empty() || graph.size() > 1024 * 1024 || graph.find('\0') != std::string::npos)
                    throw std::runtime_error("invalid processing graph file");
                args.erase(file_key);
                args[key] = std::move(graph);
            }
        }
        for (const auto &pair : args)
            if (pair.first != "--input" && pair.first != "--start" && pair.first != "--frames" &&
                pair.first != "--input-fps" && pair.first != "--output-fps" && pair.first != "--filter" &&
                pair.first != "--gpu-filter" && pair.first != "--encoder" && pair.first != "--pixel-format" &&
                pair.first != "--output" && pair.first != "--temporary" && pair.first != "--backend" &&
                pair.first != "--gpu-dir" && pair.first != "--crop-x" && pair.first != "--crop-y" &&
                pair.first != "--crop-width" && pair.first != "--crop-height" &&
                pair.first != "--memory-mib" && pair.first != "--vram-mib" && pair.first != "--overwrite" &&
                pair.first != "--preflight" && pair.first != "--still-preview" &&
                pair.first != "--preview-cache" && pair.first != "--cache-mib" && pair.first != "--preview-indices" &&
                pair.first != "--analyze-luminance" && pair.first != "--exposure-file" && pair.first != "--exposure-start")
                throw std::runtime_error("unknown argument: " + pair.first);
        auto value = [&](const std::string &key) -> const std::string & {
            auto it = args.find(key);
            if (it == args.end())
                throw std::runtime_error("missing argument: " + key);
            return it->second;
        };
        if (retained) {
            for (const auto &[key, setting] : *configuration)
                if (value(key) != setting) throw std::runtime_error("preview worker configuration changed");
            if (value("--preview-cache") != "1" || integer(value("--frames"), 1, 24) < 1 ||
                args.count("--preflight") || args.count("--still-preview") || args.count("--analyze-luminance"))
                throw std::runtime_error("preview worker accepts only bounded cache windows");
        }
        bool preflight = args.count("--preflight") && integer(value("--preflight"), 0, 1);
        bool preview = args.count("--still-preview") && integer(value("--still-preview"), 0, 1);
        bool cache = args.count("--preview-cache") && integer(value("--preview-cache"), 0, 1);
        bool analyze = args.count("--analyze-luminance") && integer(value("--analyze-luminance"), 0, 1);
        bool correct = args.count("--exposure-file");
        if (combined) {
            if (preview || cache || analyze || retained)
                throw std::runtime_error("combined output accepts export clips only");
            for (const std::string key : {"--backend", "--memory-mib", "--vram-mib", "--gpu-dir", "--output", "--temporary", "--overwrite", "--encoder", "--pixel-format", "--output-fps"}) {
                auto [it, inserted] = combined->configuration.emplace(key, value(key));
                if (!inserted && it->second != value(key))
                    throw std::runtime_error("combined export configuration changed: " + key);
            }
            if (combined->output.encoder && combined->options != options)
                throw std::runtime_error("combined encoder options must match");
            combined->options = options;
        }
        if (correct != bool(args.count("--exposure-start")))
            throw std::runtime_error("exposure file and start must be supplied together");
        if (analyze && (preview || cache || preflight || correct || value("--backend") != "cpu"))
            throw std::runtime_error("luminance analysis requires a standalone CPU source pass");
        if (!cache && args.count("--cache-mib"))
            throw std::runtime_error("cache budget requires playback cache mode");
        if (cache && (preview || preflight || (value("--backend") != "cpu" && value("--backend") != "cuda" && value("--backend") != "hip") ||
                      value("--encoder") != "png" || value("--pixel-format") != "rgb48be"))
            throw std::runtime_error("playback cache requires explicit CPU/CUDA/HIP RGB48 processing");
        uint64_t cache_limit = cache ? uint64_t(integer(value("--cache-mib"), 1, 5120)) * 1024 * 1024 : 0;
        int frames = integer(value("--frames"), 1, 10000000);
        std::vector<int> preview_indices;
        if (args.count("--preview-indices")) {
            const auto &text = value("--preview-indices");
            if (!cache || frames > 24 || text.empty() || text.size() > 71 || text.back() == ',')
                throw std::runtime_error("preview indices require one nonempty playback window of at most 24 frames");
            for (size_t start = 0; start < text.size();) {
                auto end = text.find(',', start);
                auto item = text.substr(start, end == std::string::npos ? end : end - start);
                if (item.empty() || item.find_first_not_of("0123456789") != std::string::npos)
                    throw std::runtime_error("invalid preview index");
                int index = integer(item, 0, frames - 1);
                if (!preview_indices.empty() && index <= preview_indices.back())
                    throw std::runtime_error("preview indices must be strictly increasing");
                preview_indices.push_back(index);
                if (end == std::string::npos) break;
                start = end + 1;
            }
        }
        int selected_frames = preview_indices.empty() ? frames : int(preview_indices.size());
        if (preview && (frames != 1 || (value("--backend") != "cpu" && value("--backend") != "cuda" && value("--backend") != "hip") || value("--encoder") != "png" ||
                        value("--pixel-format") != "rgb48be"))
            throw std::runtime_error("still preview requires one frame, an explicit backend and 16-bit RGB PNG output");
        integer(value("--start"), 0, 2147483647);
        auto input_fps = rate(value("--input-fps")), output_fps = rate(value("--output-fps"));
        AVRational input_tb = av_inv_q(input_fps);
        uint64_t budget = uint64_t(integer(value("--memory-mib"), 64, 1048576)) * 1024 * 1024;
        av_max_alloc(size_t(std::min<uint64_t>(budget, SIZE_MAX)));
        uint64_t gpu_budget = uint64_t(integer(value("--vram-mib"), 1, 1048576)) * 1024 * 1024;
        std::string backend = value("--backend");
        if (backend != "cpu" && backend != "auto" && backend != "cuda" && backend != "hip")
            throw std::runtime_error("unknown processing backend");
        if (backend != "cpu")
            require_gpu_memory_cgroup(budget);
        std::unique_ptr<MemoryBudget> memory;
        if (!retained && !combined) memory = std::make_unique<MemoryBudget>(budget, backend);
        exposure::Curve exposure_curve;
        if (correct)
            exposure_curve.open(value("--exposure-file"), integer(value("--exposure-start"), 0, 10000000), frames);
#ifdef PTM_SANITIZED
        std::cerr << "memory_enforcement=rss-watchdog-only-sanitizer\n";
#else
        std::cerr << "memory_enforcement=" << (backend == "cpu" ? "address-space" : "data-segment")
                  << "+rss-watchdog budget=" << budget << "\n";
#endif
        const AVCodec *codec = avcodec_find_encoder_by_name(value("--encoder").c_str());
        if (!codec)
            throw std::runtime_error("encoder unavailable in this FFmpeg build: " + value("--encoder"));
        AVPixelFormat pixel_format = av_get_pix_fmt(value("--pixel-format").c_str());
        if (pixel_format == AV_PIX_FMT_NONE)
            throw std::runtime_error("unknown output pixel format");
        const void *formats = nullptr;
        int format_count = 0;
        check(avcodec_get_supported_config(nullptr, codec, AV_CODEC_CONFIG_PIX_FORMAT, 0, &formats,
                                           &format_count),
              "query encoder formats");
        if (formats) {
            auto supported = static_cast<const AVPixelFormat *>(formats);
            if (std::find(supported, supported + format_count, pixel_format) == supported + format_count)
                throw std::runtime_error("encoder does not support requested pixel format: " +
                                         value("--pixel-format"));
        }
        Output local_output;
        Output &out = combined ? combined->output : local_output;
        out.destination = fs::absolute(value("--output")).lexically_normal();
        out.temporary = fs::absolute(value("--temporary")).lexically_normal();
        if (cache && fs::weakly_canonical(out.destination.parent_path()) ==
                         fs::weakly_canonical(fs::path(value("--input")).parent_path()))
            throw std::runtime_error("playback cache must be separate from the source folder");
        if (preview && fs::weakly_canonical(value("--input")) == fs::weakly_canonical(out.destination))
            throw std::runtime_error("preview output must not replace its source image");
        out.overwrite = integer(value("--overwrite"), 0, 1) != 0;
        if (out.temporary == out.destination ||
            (out.temporary.parent_path() != out.destination.parent_path() &&
             !(out.temporary.parent_path().parent_path() == out.destination.parent_path() &&
               out.temporary.parent_path().filename().string().rfind(".ptm-job-", 0) == 0)))
            throw std::runtime_error("temporary output must be a separate file beside the destination");
        if (!out.overwrite && fs::exists(out.destination))
            throw std::runtime_error("output exists");
        if (!fs::is_directory(out.destination.parent_path()) ||
            access(out.destination.parent_path().c_str(), W_OK | X_OK) != 0)
            throw std::runtime_error("output folder is not writable");
        if (fs::is_directory(out.destination))
            throw std::runtime_error("output destination is a directory");
        std::signal(SIGTERM, stop);
        std::signal(SIGINT, stop);
        Input in;
        in.format = avformat_alloc_context();
        if (!in.format)
            throw std::bad_alloc();
        in.format->interrupt_callback = {interrupt, nullptr};
        AVDictionary *dict = nullptr;
        av_dict_set(&dict, "start_number", value("--start").c_str(), 0);
        av_dict_set(&dict, "start_number_range", "1", 0);
        av_dict_set(&dict, "framerate", value("--input-fps").c_str(), 0);
        if (preview)
            av_dict_set(&dict, "pattern_type", "none", 0);
        int code =
            avformat_open_input(&in.format, value("--input").c_str(), av_find_input_format("image2"), &dict);
        av_dict_free(&dict);
        check(code, "open sequence");
        // A single image packet supplies dimensions; the selected frame count controls EOF.
        in.format->probesize = 32;
        in.format->max_analyze_duration = 1;
        std::vector<AVDictionary *> probe_options(in.format->nb_streams, nullptr);
        for (auto &probe : probe_options) {
            av_dict_set_int(&probe, "max_pixels", (budget - 64 * 1024 * 1024) / 64, 0);
            av_dict_set(&probe, "threads", "1", 0);
        }
        int inspected = avformat_find_stream_info(in.format, probe_options.data());
        for (auto &probe : probe_options)
            av_dict_free(&probe);
        check(inspected, "inspect sequence");
        const AVCodec *decoder = nullptr;
        int stream = av_find_best_stream(in.format, AVMEDIA_TYPE_VIDEO, -1, -1, &decoder, 0);
        check(stream, "find image stream");
        auto parameters = in.format->streams[stream]->codecpar;
        if (parameters->width < 2 || parameters->height < 2 || parameters->width > 32768 ||
            parameters->height > 32768 ||
            uint64_t(parameters->width) * parameters->height * 64 + 64 * 1024 * 1024 > budget)
            throw std::runtime_error("source exceeds configured working-memory budget");
        auto input_description = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(parameters->format));
        bool parallel_decode = (cache || analyze) && selected_frames > 1 && decoder->id == AV_CODEC_ID_MJPEG &&
                                input_description && input_description->comp[0].depth == 8;
        if (!parallel_decode)
            in.open_decoder(decoder, parameters, budget, 2);
        if (cache)
            std::cerr << "preview_decode_workers=" << (parallel_decode ? 2 : 1) << "\n";
        if (analyze)
            std::cerr << "analysis_decode_workers=" << (parallel_decode ? 2 : 1) << "\n";
        Packet packet, compressed;
        int source_packets = 0;
        auto read_packet = [&]() {
            for (;;) {
                if (interrupt(nullptr)) throw std::runtime_error("cancelled");
                av_packet_unref(packet.p);
                int result = av_read_frame(in.format, packet.p);
                if (result < 0) return result;
                if (packet.p->stream_index != stream) continue;
                int index = source_packets++;
                // Image2 packets are independent stills; omitted retime frames need no decode.
                if (preview_indices.empty() || std::binary_search(preview_indices.begin(), preview_indices.end(), index))
                    return result;
            }
        };
        Frame decoded, filtered, converted, gpu_frame, exposure_frame;
        Graph cpu, pre, post, exposure_graph;
        std::unique_ptr<exposure::Pixels> exposure_pixels;
        if (analyze || correct) exposure_pixels = std::make_unique<exposure::Pixels>();
        ManagedColor color;
        int source_format = -1, source_width = 0, source_height = 0;
        GPU local_gpu;
        GPU &gpu = retained ? *retained : local_gpu;
        Pool pool;
        Graph *active = nullptr;
        PtmGeometry geometry{};
        bool initialized = false;
        int input_count = 0, output_count = 0;
        std::vector<uint8_t> cache_row;
        auto packets = [&]() { write_packets(out, compressed); };
        auto drain = [&]() {
            for (;;) {
                if (cancelled || memory_exceeded.load())
                    throw std::runtime_error("cancelled");
                int result = av_buffersink_get_frame(active->sink, filtered.p);
                if (result == AVERROR(EAGAIN) || result == AVERROR_EOF)
                    break;
                check(result, "receive processed frame");
                if (cache) {
                    if (output_count >= selected_frames)
                        throw std::runtime_error("playback cache produced too many frames");
                    display_cache_frame(out, filtered.p, geometry, cache_row);
                    av_frame_unref(filtered.p);
                    ++output_count;
                    continue;
                }
                filtered.p->pts = av_rescale_q(filtered.p->pts, av_buffersink_get_time_base(active->sink),
                                               out.encoder->time_base);
                if (combined) {
                    if (combined->frames + output_count >= 10000000)
                        throw std::runtime_error("combined output frame limit exceeded");
                    filtered.p->pts = combined->frames + output_count;
                }
                check(avcodec_send_frame(out.encoder, filtered.p), "send encoder frame");
                av_frame_unref(filtered.p);
                packets();
                if (++output_count > 10000000)
                    throw std::runtime_error("output frame limit exceeded");
            }
        };
        struct PreparedFrame {
            Frame frame;
            int depth;
            bool managed;
            std::unique_ptr<std::array<uint16_t, 65536>> lookup;
        };
        const bool gpu_exposure = correct && (value("--backend") == "cuda" || value("--backend") == "hip");
        auto prepare = [&](int index) {
            if (cancelled || memory_exceeded.load())
                throw std::runtime_error("cancelled");
            if (decoded.p->flags & AV_FRAME_FLAG_CORRUPT)
                throw std::runtime_error("corrupt source frame");
            auto description = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(decoded.p->format));
            if (!description || description->flags & AV_PIX_FMT_FLAG_FLOAT)
                throw std::runtime_error("floating-point source images are not yet supported");
            if (decoded.p->color_trc == AVCOL_TRC_SMPTE2084 || decoded.p->color_trc == AVCOL_TRC_ARIB_STD_B67)
                throw std::runtime_error(
                    "HDR transfer is not supported; refusing an implicit SDR conversion");
            if (source_format != -1 && (decoded.p->width != source_width || decoded.p->height != source_height ||
                                       decoded.p->format != source_format))
                throw std::runtime_error("source geometry or pixel format changed within sequence");
            source_format = decoded.p->format;
            source_width = decoded.p->width; source_height = decoded.p->height;
            decoded.p->pts = index;
            decoded.p->duration = 1;
            AVFrame *working = color.apply(decoded.p);
            auto ready = std::make_unique<PreparedFrame>();
            if (exposure_pixels) {
                exposure::validate_color(working);
                if (!exposure_graph.graph)
                    exposure_graph.init(working, input_tb, input_fps, "format=rgb48be");
                check(av_buffersrc_add_frame_flags(exposure_graph.source, working, AV_BUFFERSRC_FLAG_KEEP_REF),
                      "convert deflicker input");
                check(av_buffersink_get_frame(exposure_graph.sink, exposure_frame.p), "receive deflicker input");
                working = exposure_frame.p;
                if (correct) {
                    int source_index = preview_indices.empty() ? index : preview_indices.at(index);
                    double stops = exposure_curve.read(source_index);
                    if (gpu_exposure) {
                        ready->lookup = std::make_unique<std::array<uint16_t, 65536>>();
                        exposure_pixels->lookup(*ready->lookup, stops, working->color_trc == AVCOL_TRC_LINEAR);
                    } else exposure_pixels->apply(working, stops);
                }
            }
            ready->depth = description->comp[0].depth;
            ready->managed = working != decoded.p;
            check(av_frame_ref(ready->frame.p, working), "retain prepared frame");
            av_frame_unref(decoded.p); av_frame_unref(exposure_frame.p);
            return ready;
        };
        auto process = [&](const PreparedFrame &ready) {
            if (interrupt(nullptr)) throw std::runtime_error("cancelled");
            AVFrame *working = ready.frame.p;
            if (analyze) {
                if (!initialized) {
                    geometry = {working->width, working->height,
                                integer(value("--crop-x"), 0, 32768), integer(value("--crop-y"), 0, 32768),
                                integer(value("--crop-width"), 0, 32768), integer(value("--crop-height"), 0, 32768), 2, 2};
                    if (!geometry.cw) geometry.cw = geometry.sw;
                    if (!geometry.ch) geometry.ch = geometry.sh;
                    validate_geometry(geometry);
                    out.file = std::fopen(out.temporary.c_str(), "wbx");
                    if (!out.file) throw std::runtime_error("cannot exclusively create luminance analysis");
                    out.owns = true;
                    std::array<uint8_t, 16> header{'P','T','M','L','U','M','A','1'};
                    exposure::put32(header.data()+8, frames); exposure::put32(header.data()+12, 16);
                    check(Output::write(&out, header.data(), header.size()), "write luminance header");
                    initialized = true;
                }
                auto measurement = exposure_pixels->measure(working, geometry.x, geometry.y, geometry.cw, geometry.ch);
                uint8_t bytes[16];
                exposure::put_double(bytes, measurement[0]); exposure::put_double(bytes+8, measurement[1]);
                check(Output::write(&out, bytes, sizeof(bytes)), "write luminance measurement");
                ++input_count; ++output_count;
                std::cout << "frame=" << (combined ? combined->inputs + input_count : input_count) << "\n" << std::flush;
                return;
            }
            bool alpha = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(working->format))->flags &
                         AV_PIX_FMT_FLAG_ALPHA;
            auto output_space =
                !ready.managed
                    ? AVCOL_SPC_UNSPECIFIED
                    : (av_pix_fmt_desc_get(pixel_format)->flags & AV_PIX_FMT_FLAG_RGB ? AVCOL_SPC_RGB
                                                                                      : AVCOL_SPC_BT709);
            if (!initialized) {
                geometry = {working->width,
                            working->height,
                            integer(value("--crop-x"), 0, 32768),
                            integer(value("--crop-y"), 0, 32768),
                            integer(value("--crop-width"), 0, 32768),
                            integer(value("--crop-height"), 0, 32768),
                            2,
                            2};
                if (!geometry.cw)
                    geometry.cw = geometry.sw;
                if (!geometry.ch)
                    geometry.ch = geometry.sh;
                validate_geometry(geometry);
                cpu.init(working, input_tb, input_fps, value("--filter"), codec, output_space,
                         cache && correct ? std::clamp(std::thread::hardware_concurrency(), 2u, 6u) : 2);
                geometry.dw = av_buffersink_get_w(cpu.sink);
                geometry.dh = av_buffersink_get_h(cpu.sink);
                validate_geometry(geometry);
                // Reject impossible geometry before allocating the remaining processing buffers.
                uint64_t estimated = uint64_t(geometry.sw) * geometry.sh * 64 +
                                     uint64_t(geometry.dw) * geometry.dh * 64 + 64 * 1024 * 1024;
                if (estimated > budget)
                    throw std::runtime_error("processing geometry exceeds configured working-memory budget");
                int encoder_threads = 2;
                if (!combined && std::string(codec->name) == "prores_ks") {
                    const auto maximum = std::clamp(std::thread::hardware_concurrency(), 2u, 6u);
                    // Reserve extra frame/scratch space and thread stacks before adding encoder workers.
                    const uint64_t extra = uint64_t(geometry.dw) * geometry.dh * 16 + 8 * 1024 * 1024;
                    while (encoder_threads < int(maximum) && extra <= budget - estimated) {
                        estimated += extra;
                        ++encoder_threads;
                    }
                }
                std::cerr << "working_memory_estimate=" << estimated << " budget=" << budget
                          << " source_depth=" << ready.depth
                          << " managed_srgb=" << ready.managed << "\n";
                active = &cpu;
                if (backend == "auto" && alpha) {
                    backend = "cpu";
                    std::cerr << "alpha input: using CPU processing\n";
                }
                if (backend != "cpu") {
                    std::string message;
                    bool ready = false;
                    for (auto candidate : {"cuda", "hip"})
                        if (backend == "auto" || backend == candidate) {
                            if (gpu.open(candidate, value("--gpu-dir"), geometry, gpu_budget, message)) {
                                ready = true;
                                backend = candidate;
                                break;
                            }
                            std::cerr << candidate << ": " << message << "\n";
                        }
                    if (!ready && backend != "auto")
                        throw std::runtime_error("requested GPU backend unavailable: " + message);
                    if (ready) {
                        if (alpha)
                            throw std::runtime_error("GPU processing of alpha images is not yet supported");
                        if (!gpu_exposure) pre.init(working, input_tb, input_fps, "format=gbrp16le");
                        gpu_frame.p->format = AV_PIX_FMT_GBRP16LE;
                        gpu_frame.p->width = geometry.dw;
                        gpu_frame.p->height = geometry.dh;
                        gpu_frame.p->sample_aspect_ratio = av_buffersink_get_sample_aspect_ratio(cpu.sink);
                        gpu_frame.p->colorspace = AVCOL_SPC_RGB;
                        gpu_frame.p->color_range = AVCOL_RANGE_JPEG;
                        post.init(gpu_frame.p, input_tb, input_fps, cache ? "format=rgb48be" : value("--gpu-filter"), codec,
                                  output_space);
                        active = &post;
                        int bytes =
                            av_image_get_buffer_size(AV_PIX_FMT_GBRP16LE, geometry.dw, geometry.dh, 32);
                        check(bytes, "GPU staging size");
                        pool.p = av_buffer_pool_init(bytes, nullptr);
                        if (!pool.p)
                            throw std::bad_alloc();
                    } else
                        backend = "cpu";
                }
                std::cerr << "processing_backend=" << backend << " output=" << geometry.dw << "x"
                          << geometry.dh << " source_size=" << geometry.sw << "x" << geometry.sh << "\n";
                if (cache) {
                    open_display_cache(out, geometry, selected_frames, cache_limit);
                } else if (combined && out.encoder) {
                    if (out.encoder->width != geometry.dw || out.encoder->height != geometry.dh ||
                        out.encoder->pix_fmt != pixel_format ||
                        av_cmp_q(out.encoder->sample_aspect_ratio, av_buffersink_get_sample_aspect_ratio(active->sink)) ||
                        out.encoder->color_primaries != working->color_primaries ||
                        out.encoder->color_trc != working->color_trc ||
                        out.encoder->colorspace != av_buffersink_get_colorspace(active->sink) ||
                        out.encoder->color_range != av_buffersink_get_color_range(active->sink))
                        throw std::runtime_error("combined clips require matching output dimensions, sample aspect and color metadata; adjust framing/resolution or use separate files");
                    initialized = true;
                    if (preflight) return;
                } else {
                    out.encoder = avcodec_alloc_context3(codec);
                    if (!out.encoder)
                        throw std::bad_alloc();
                    out.encoder->width = geometry.dw;
                    out.encoder->height = geometry.dh;
                    out.encoder->pix_fmt = pixel_format;
                    out.encoder->time_base = av_inv_q(output_fps);
                    out.encoder->framerate = output_fps;
                    out.encoder->thread_count = encoder_threads;
                    std::cerr << "encoder_threads=" << encoder_threads << "\n";
                    out.encoder->sample_aspect_ratio = av_buffersink_get_sample_aspect_ratio(active->sink);
                    out.encoder->color_primaries = working->color_primaries;
                    out.encoder->color_trc = working->color_trc;
                    out.encoder->colorspace = av_buffersink_get_colorspace(active->sink);
                    out.encoder->color_range = av_buffersink_get_color_range(active->sink);
                    check(avformat_alloc_output_context2(&out.format, nullptr, preview ? "image2pipe" : nullptr, out.destination.c_str()),
                          "create output format");
                    out.format->interrupt_callback = {interrupt, nullptr};
                    if (out.format->oformat->flags & AVFMT_GLOBALHEADER)
                        out.encoder->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
                    AVDictionary *settings = nullptr;
                    for (const auto &option : options) {
                        if (std::string(codec->name) == "prores_ks" &&
                            (option.first == "threads" || option.first == "thread_type")) {
                            av_dict_free(&settings);
                            throw std::runtime_error("ProRes threading is controlled by the worker memory budget");
                        }
                        av_dict_set(&settings, option.first.c_str(), option.second.c_str(), 0);
                    }
                    int result = avcodec_open2(out.encoder, codec, &settings);
                    bool unused = av_dict_count(settings) > 0;
                    av_dict_free(&settings);
                    check(result, "open encoder");
                    if (unused)
                        throw std::runtime_error("unsupported encoder option");
                    out.stream = avformat_new_stream(out.format, nullptr);
                    if (!out.stream)
                        throw std::bad_alloc();
                    out.stream->time_base = out.encoder->time_base;
                    out.stream->avg_frame_rate = output_fps;
                    check(avcodec_parameters_from_context(out.stream->codecpar, out.encoder),
                          "copy encoder parameters");
                    if (preflight) {
                        check(avio_open_dyn_buf(&out.probe_io), "create preflight buffer");
                        out.format->pb = out.probe_io;
                        out.format->flags |= AVFMT_FLAG_CUSTOM_IO;
                        check(avformat_write_header(out.format, nullptr), "validate container header");
                        initialized = true;
                        return;
                    }
                    out.file = std::fopen(out.temporary.c_str(), "wbx");
                    if (!out.file)
                        throw std::runtime_error("cannot exclusively create temporary output");
                    out.owns = true;
                    auto buffer = static_cast<uint8_t *>(av_malloc(65536));
                    if (!buffer)
                        throw std::bad_alloc();
                    out.io = avio_alloc_context(buffer, 65536, 1, &out, nullptr, Output::write, Output::seek);
                    if (!out.io) {
                        av_free(buffer);
                        throw std::bad_alloc();
                    }
                    out.format->pb = out.io;
                    out.format->flags |= AVFMT_FLAG_CUSTOM_IO;
                    check(avformat_write_header(out.format, nullptr), "write container header");
                }
                initialized = true;
            }
            if (gpu.context) {
                if (!ready.lookup) {
                    check(av_buffersrc_add_frame_flags(pre.source, working, AV_BUFFERSRC_FLAG_KEEP_REF),
                          "convert GPU input");
                    check(av_buffersink_get_frame(pre.sink, converted.p), "receive 16-bit GPU input");
                }
                av_frame_unref(gpu_frame.p);
                gpu_frame.p->buf[0] = av_buffer_pool_get(pool.p);
                if (!gpu_frame.p->buf[0])
                    throw std::bad_alloc();
                check(av_image_fill_arrays(gpu_frame.p->data, gpu_frame.p->linesize,
                                           gpu_frame.p->buf[0]->data, AV_PIX_FMT_GBRP16LE, geometry.dw,
                                           geometry.dh, 32),
                      "map GPU staging buffer");
                gpu_frame.p->format = AV_PIX_FMT_GBRP16LE;
                gpu_frame.p->width = geometry.dw;
                gpu_frame.p->height = geometry.dh;
                check(av_frame_copy_props(gpu_frame.p, ready.lookup ? working : converted.p), "copy frame metadata");
                gpu_frame.p->sample_aspect_ratio = av_buffersink_get_sample_aspect_ratio(cpu.sink);
                const uint16_t *source[3];
                uint16_t *destination[3];
                for (int c = 0; c < 3; ++c) {
                    source[c] = reinterpret_cast<const uint16_t *>(converted.p->data[c]);
                    destination[c] = reinterpret_cast<uint16_t *>(gpu_frame.p->data[c]);
                }
                char error[512]{};
                int result = ready.lookup
                    ? gpu.process_exposure(gpu.context, working->data[0], working->linesize[0], ready.lookup->data(),
                                           destination, gpu_frame.p->linesize, error, sizeof(error))
                    : gpu.process(gpu.context, source, converted.p->linesize, destination,
                                  gpu_frame.p->linesize, error, sizeof(error));
                if (result)
                    throw std::runtime_error(std::string("GPU processing failed: ") + error);
                av_frame_unref(converted.p);
                check(av_buffersrc_add_frame_flags(post.source, gpu_frame.p, AV_BUFFERSRC_FLAG_KEEP_REF),
                      "submit GPU frame");
                av_frame_unref(gpu_frame.p);
            } else
                check(av_buffersrc_add_frame_flags(cpu.source, working, AV_BUFFERSRC_FLAG_KEEP_REF),
                      "submit source frame");
            ++input_count;
            drain();
            std::cout << "frame=" << (combined ? combined->inputs + input_count : input_count) << "\n" << std::flush;
        };
        if (parallel_decode) {
            std::array<std::unique_ptr<ImageDecoder>, 2> workers;
            for (auto &worker : workers)
                worker = std::make_unique<ImageDecoder>(decoder, parameters, budget);
            auto submit = [&](int slot) {
                check(read_packet(), "read source packet");
                workers[slot]->submit(packet.p);
            };
            int submitted = std::min(selected_frames, 2);
            for (int i = 0; i < submitted; ++i)
                submit(i);
            std::future<void> pending;
            if (correct) std::cerr << "preview_processing_overlap=1\n";
            for (int index = 0; index < selected_frames && !interrupt(nullptr); ++index) {
                int slot = index % 2;
                workers[slot]->take(decoded.p);
                if (submitted < selected_frames) {
                    submit(slot);
                    ++submitted;
                }
                auto ready = prepare(index);
                // One corrected frame may resize while the producer prepares the next; never queue images.
                if (pending.valid()) pending.get();
                if (correct)
                    pending = std::async(std::launch::async, [&, ready = std::move(ready)] { process(*ready); });
                else
                    process(*ready);
            }
            if (pending.valid()) pending.get();
        } else {
            bool eof = false;
            while (input_count < selected_frames && !interrupt(nullptr)) {
                if (!eof) {
                    int result = read_packet();
                    if (result == AVERROR_EOF) {
                        eof = true;
                        check(avcodec_send_packet(in.decoder, nullptr), "drain decoder");
                    } else {
                        check(result, "read source packet");
                        check(avcodec_send_packet(in.decoder, packet.p), "send decoder packet");
                        av_packet_unref(packet.p);
                    }
                }
                for (;;) {
                    int result = avcodec_receive_frame(in.decoder, decoded.p);
                    if (result == AVERROR(EAGAIN) || result == AVERROR_EOF)
                        break;
                    check(result, "decode image");
                    auto ready = prepare(input_count);
                    process(*ready);
                    if (preflight && initialized) {
                        std::cout << "preflight=ok\n";
                        return 0;
                    }
                    if (input_count == selected_frames)
                        break;
                }
                if (eof)
                    break;
            }
        }
        if (cancelled || memory_exceeded.load())
            throw std::runtime_error("cancelled");
        if (input_count != selected_frames)
            throw std::runtime_error("sequence ended before selected frame count");
        if (analyze) {
            out.finish();
            std::cout << "progress=end\n";
            return 0;
        }
        check(av_buffersrc_close(active->source, input_count, AV_BUFFERSRC_FLAG_PUSH), "close filter input");
        drain();
        if (!cache && !combined) {
            check(avcodec_send_frame(out.encoder, nullptr), "drain encoder");
            packets();
        }
        if (cache && output_count != selected_frames)
            throw std::runtime_error("playback cache frame count mismatch");
        if (preview && output_count != 1)
            throw std::runtime_error("still preview must produce exactly one frame");
        if (output_count == 0)
            throw std::runtime_error("render produced no output frames");
        if (combined) {
            combined->frames += output_count;
            combined->inputs += input_count;
            return 0;
        }
        // Session caches are disposable; persistent output still requires fsync.
        out.finish(!cache);
        std::cerr << "encoded_frames=" << output_count << "\n";
        std::cout << "progress=end\n";
        return 0;
    } catch (const std::exception &e) {
        std::cerr << (memory_exceeded.load() ? "worker memory budget exceeded" : e.what()) << "\n";
        return cancelled ? 130 : 1;
    }
}

int combine(int argc, char **argv) {
    try {
        std::map<std::string, std::string> config;
        for (int i = 1; i < argc; ++i) {
            std::string key = argv[i];
            if (key == "--ptm-native=1") continue;
            if ((key != "--combined" && key != "--backend" && key != "--memory-mib" && key != "--vram-mib" &&
                 key != "--gpu-dir" && key != "--output" && key != "--temporary" && key != "--overwrite" && key != "--preflight") ||
                i + 1 >= argc || config.count(key)) throw std::runtime_error("invalid combined export configuration");
            config[key] = argv[++i];
        }
        const auto manifest = config.at("--combined");
        bool preflight = config.count("--preflight") && integer(config.at("--preflight"), 0, 1);
        config.erase("--combined"); config.erase("--preflight");
        if (config.size() != 7) throw std::runtime_error("incomplete combined export configuration");
        auto backend = config.at("--backend");
        if (backend != "cpu" && backend != "cuda" && backend != "hip" && backend != "auto")
            throw std::runtime_error("invalid combined backend");
        auto budget = uint64_t(integer(config.at("--memory-mib"), 64, 1048576)) * 1024 * 1024;
        if (backend != "cpu") require_gpu_memory_cgroup(budget);
        MemoryBudget memory(budget, backend);
        std::signal(SIGTERM, stop); std::signal(SIGINT, stop);
        if (!fs::is_regular_file(manifest) || fs::file_size(manifest) > 64 * 1024 * 1024)
            throw std::runtime_error("combined manifest must be a regular file of at most 64 MiB");
        std::ifstream input(manifest, std::ios::binary);
        char magic[8]; input.read(magic, 8);
        if (!input || std::memcmp(magic, "PTMCMB01", 8)) throw std::runtime_error("invalid combined manifest");
        Combined combined; combined.configuration = config;
        unsigned clips = 0;
        for (;;) {
            if (interrupt(nullptr)) throw std::runtime_error("cancelled");
            uint8_t header[4]; input.read(reinterpret_cast<char *>(header), 4);
            if (!input.gcount() && input.eof()) break;
            if (input.gcount() != 4) throw std::runtime_error("truncated combined manifest");
            auto bytes = exposure::get32(header);
            if (!bytes || bytes > 65536 || ++clips > 10000)
                throw std::runtime_error("combined manifest exceeds clip/argument limits");
            std::string payload(bytes, '\0'); input.read(payload.data(), bytes);
            if (!input || payload.back() != '\0') throw std::runtime_error("truncated combined clip");
            std::vector<char *> arguments{argv[0]};
            for (size_t offset = 0; offset < payload.size();) {
                auto end = payload.find('\0', offset);
                if (end == offset || arguments.size() >= 128) throw std::runtime_error("invalid combined argument");
                arguments.push_back(payload.data() + offset); offset = end + 1;
            }
            // The outer operation owns the preflight mode and final atomic publication.
            for (const auto *arg : arguments)
                if (std::string(arg) == "--preflight") throw std::runtime_error("clip preflight flag is not allowed");
            char flag[] = "--preflight", enabled[] = "1";
            if (preflight) { arguments.push_back(flag); arguments.push_back(enabled); }
            std::cout << "sequence=" << clips << "\n" << std::flush;
            int result = render(int(arguments.size()), arguments.data(), nullptr, nullptr, &combined);
            if (result) return result;
        }
        if (!clips || !combined.output.encoder) throw std::runtime_error("combined export has no clips");
        if (preflight) { std::cout << "preflight=ok\n"; return 0; }
        Packet packet;
        check(avcodec_send_frame(combined.output.encoder, nullptr), "drain combined encoder");
        write_packets(combined.output, packet);
        combined.output.finish();
        std::cerr << "encoded_frames=" << combined.frames << "\n";
        std::cout << "progress=end\n";
        return 0;
    } catch (const std::exception &e) {
        std::cerr << (memory_exceeded.load() ? "worker memory budget exceeded" : e.what()) << "\n";
        return cancelled ? 130 : 1;
    }
}

// A single bounded request at a time; EOF or any job failure tears down the device.
int main(int argc, char **argv) {
    if (argc > 1 && std::string(argv[1]) == "--combined") return combine(argc, argv);
    if (argc < 2 || std::string(argv[1]) != "--preview-worker") return render(argc, argv);
    try {
        std::map<std::string, std::string> configuration;
        for (int i = 2; i < argc; ++i) {
            std::string key = argv[i];
            if (key == "--ptm-native=1") continue;
            if ((key != "--backend" && key != "--memory-mib" && key != "--vram-mib" && key != "--gpu-dir") ||
                i + 1 >= argc || configuration.count(key)) throw std::runtime_error("invalid preview worker configuration");
            configuration[key] = argv[++i];
        }
        if (configuration.size() != 4) throw std::runtime_error("incomplete preview worker configuration");
        auto backend = configuration.at("--backend");
        if (backend != "cpu" && backend != "cuda" && backend != "hip") throw std::runtime_error("invalid preview backend");
        auto budget = uint64_t(integer(configuration.at("--memory-mib"), 64, 1048576)) * 1024 * 1024;
        integer(configuration.at("--vram-mib"), 1, 1048576);
        if (backend != "cpu") require_gpu_memory_cgroup(budget);
        MemoryBudget memory(budget, backend);
        GPU gpu;
        std::signal(SIGTERM, stop); std::signal(SIGINT, stop);
        auto read_exact = [&](char *buffer, size_t bytes, bool allow_eof) {
            size_t done = 0;
            while (done < bytes) {
                if (interrupt(nullptr)) throw std::runtime_error("cancelled");
                pollfd input{STDIN_FILENO, POLLIN, 0};
                int ready = poll(&input, 1, 100);
                if (ready < 0 && errno == EINTR) continue;
                if (ready < 0) throw std::runtime_error("preview request poll failed");
                if (!ready) continue;
                auto count = read(STDIN_FILENO, buffer + done, bytes - done);
                if (count < 0 && errno == EINTR) continue;
                if (count == 0 && allow_eof && done == 0) return false;
                if (count <= 0) throw std::runtime_error("incomplete preview request");
                done += size_t(count);
            }
            return true;
        };
        std::cout << "worker_ready=1\n" << std::flush;
        for (;;) {
            uint8_t header[4];
            if (!read_exact(reinterpret_cast<char *>(header), 4, true)) return 0;
            auto bytes = exposure::get32(header);
            if (!bytes || bytes > 65536) throw std::runtime_error("preview request exceeds 64 KiB limit");
            std::string payload(bytes, '\0');
            read_exact(payload.data(), bytes, false);
            if (payload.back() != '\0') throw std::runtime_error("invalid preview request terminator");
            std::vector<char *> arguments{argv[0]};
            for (size_t offset = 0; offset < payload.size();) {
                auto end = payload.find('\0', offset);
                if (end == offset || arguments.size() >= 128) throw std::runtime_error("invalid preview argument count/value");
                arguments.push_back(payload.data() + offset); offset = end + 1;
            }
            int result = render(int(arguments.size()), arguments.data(), &gpu, &configuration);
            std::cout << "worker_result=" << result << "\n" << std::flush;
            if (result) return result;
        }
    } catch (const std::exception &e) {
        std::cerr << e.what() << "\n";
        return cancelled ? 130 : 1;
    }
}
