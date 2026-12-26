#include "resample.hpp"
#include "color.hpp"
#include "exposure.hpp"
#include "memory.hpp"
#include "motion.hpp"
#include "subject_tracker.hpp"
#include "spots.hpp"
#include "temporal.hpp"
#include "delivery.hpp"
#include "delivery_yield.hpp"
#include "image_sequence.hpp"
#include "animation.hpp"
#include "video_inspect.hpp"
#include <cfenv>
#include <deque>
#include <csignal>
#include <array>
#include <exception>
#include <cstdlib>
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
#include <utility>
#include <dlfcn.h>
#include <unistd.h>
#include <poll.h>
#include <cerrno>
#include <fcntl.h>
#include <sys/syscall.h>
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavfilter/avfilter.h>
#include <libavfilter/buffersrc.h>
#include <libavfilter/buffersink.h>
#include <libavutil/error.h>
#include <libavutil/avstring.h>
#include <libavutil/imgutils.h>
#include <libavutil/opt.h>
#include <libavutil/pixdesc.h>
#include <libavutil/hwcontext.h>
#include <libavutil/timecode.h>
}
namespace fs = std::filesystem;
namespace {
constexpr int output_region_max = 1152;
constexpr int64_t output_region_bytes = 8 * 1024 * 1024;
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
// A profile can only lower a stage's existing hardware and memory-admitted thread count.
int stage_threads(int admitted) {
    static const int limit = [] {
        const char *text = std::getenv("TIMELAPSE_THREADS");
        if (!text) return 8;
        if (text[0] < '1' || text[0] > '8' || text[1])
            throw std::runtime_error("TIMELAPSE_THREADS must be an integer from 1 to 8");
        return text[0] - '0';
    }();
    return std::min(admitted, limit);
}
AVRational rate(const std::string &text) {
    if (text == "24000/1001") return {24000, 1001};
    if (text == "30000/1001") return {30000, 1001};
    if (text == "60000/1001") return {60000, 1001};
    size_t end = 0;
    double value = std::stod(text, &end);
    if (end != text.size() || !std::isfinite(value) || value <= 0 || value > 1000)
        throw std::runtime_error("invalid frame rate");
    return av_d2q(value, 1000000);
}
void validate_timecode(const std::string &text, AVRational fps) {
    const bool broadcast = fps.den == 1001 && (fps.num == 24000 || fps.num == 30000 || fps.num == 60000);
    const bool standard = fps.den == 1 && (fps.num == 24 || fps.num == 25 || fps.num == 30 ||
                                          fps.num == 48 || fps.num == 50 || fps.num == 60);
    AVTimecode timecode{};
    char canonical[AV_TIMECODE_STR_SIZE]{};
    if ((!broadcast && !standard) || text.size() != 11 || text[2] != ':' || text[5] != ':' ||
        (text[8] != ';' && text[8] != ':') || text.find_first_not_of("0123456789:;") != std::string::npos ||
        (text[8] == ';' && (!broadcast || fps.num == 24000)) ||
        av_timecode_init_from_string(&timecode, fps, text.c_str(), nullptr) < 0)
        throw std::runtime_error("invalid MOV timecode or timecode rate");
    timecode.flags |= AV_TIMECODE_FLAG_24HOURSMAX;
    if (text != av_timecode_make_string(&timecode, canonical, 0))
        throw std::runtime_error("invalid or skipped MOV timecode");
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
// Plain scaling and Pan & Zoom use the same libswscale filter support as export. Take the
// rectangle from that full result so no tap sees an artificial edge at a tile boundary.
void extract_output_region(AVFrame *frame, const std::array<int, 4> &region) {
    const auto [x, y, width, height] = region;
    if (frame->format != AV_PIX_FMT_RGB48BE || x > frame->width - width || y > frame->height - height)
        throw std::runtime_error("processed output does not cover the inspection region");
    Frame tile;
    tile.p->format = frame->format;
    tile.p->width = width;
    tile.p->height = height;
    check(av_frame_get_buffer(tile.p, 32), "allocate output inspection region");
    check(av_frame_copy_props(tile.p, frame), "copy output inspection metadata");
    for (int row = 0; row < height; ++row) {
        if (interrupt(nullptr)) throw std::runtime_error("cancelled");
        std::memcpy(tile.p->data[0] + row * tile.p->linesize[0],
                    frame->data[0] + int64_t(y + row) * frame->linesize[0] + x * 6, size_t(width) * 6);
    }
    av_frame_unref(frame);
    av_frame_move_ref(frame, tile.p);
}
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
        graph->nb_threads = stage_threads(threads);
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

struct WarpMap {
    struct Anchor { double x, y, dx, dy, left, right, up, down; };
    int width, height, columns, rows;
    double contraction = 0;
    std::vector<Anchor> anchors;
    std::vector<std::vector<size_t>> bins;

    static std::vector<double> numbers(const std::string &text, size_t count) {
        std::vector<double> result;
        size_t offset = 0;
        while (offset < text.size()) {
            auto comma = text.find(',', offset);
            auto item = text.substr(offset, comma == std::string::npos ? comma : comma-offset);
            size_t end = 0;
            double value = std::stod(item, &end);
            if (end != item.size() || !std::isfinite(value)) throw std::runtime_error("Warp requires finite numbers");
            result.push_back(value);
            if (result.size() > count || comma == std::string::npos) break;
            offset = comma + 1;
            if (offset == text.size()) throw std::runtime_error("Incomplete Warp parameters");
        }
        if (result.size() != count) throw std::runtime_error("Incorrect Warp parameter count");
        return result;
    }

    WarpMap(int w, int h, const std::string &grid, const std::string &strength, const std::string &points)
        : width(w), height(h) {
        auto shape = numbers(grid, 2), controls = numbers(strength, 2);
        if (shape[0] != std::floor(shape[0]) || shape[1] != std::floor(shape[1]) ||
            shape[0] < 2 || shape[0] > 16 || shape[1] < 2 || shape[1] > 16)
            throw std::runtime_error("Warp grid must contain 2 to 16 cells per axis");
        columns = int(shape[0]); rows = int(shape[1]);
        if (controls[0] < 0 || controls[0] > 1 || controls[1] < 0 || controls[1] > 1)
            throw std::runtime_error("Warp influence and diffusion must be between zero and one");
        if (points.empty() || points.size() > 32768) throw std::runtime_error("Warp requires a bounded nonempty control field");
        double radius = std::min(width, height) * (.15 + .85 * controls[1]);
        constexpr double gradient = 96. / (25. * 2.2360679774997896964);
        std::vector<std::array<double, 2>> unique;
        for (size_t offset = 0; offset < points.size();) {
            auto separator = points.find(';', offset);
            auto point = numbers(points.substr(offset, separator == std::string::npos ? separator : separator-offset), 4);
            if (point[0] <= 0 || point[0] >= 1 || point[1] <= 0 || point[1] >= 1 ||
                std::abs(point[2]) > .5 || std::abs(point[3]) > .5 || unique.size() >= 256)
                throw std::runtime_error("Warp controls must be unique interior anchors with bounded offsets");
            std::array<double, 2> position{point[0], point[1]};
            if (std::find(unique.begin(), unique.end(), position) != unique.end())
                throw std::runtime_error("Repeated Warp anchor");
            unique.push_back(position);
            double x = point[0] * width, y = point[1] * height;
            Anchor anchor{x, y, point[2] * width * controls[0], point[3] * height * controls[0],
                          std::min(radius, x), std::min(radius, width-x), std::min(radius, y), std::min(radius, height-y)};
            if (anchor.dx != 0 || anchor.dy != 0) {
                contraction += std::hypot(anchor.dx, anchor.dy) * gradient /
                    std::min({anchor.left, anchor.right, anchor.up, anchor.down});
                anchors.push_back(anchor);
            }
            if (separator == std::string::npos) break;
            offset = separator + 1;
            if (offset == points.size()) throw std::runtime_error("Incomplete Warp control field");
        }
        if (!std::isfinite(contraction) || contraction > .5 + 1e-12)
            throw std::runtime_error("Warp deformation exceeds the safe contraction limit; reduce influence or offsets");
        bins.resize(size_t(columns) * rows);
        for (size_t i = 0; i < anchors.size(); ++i) {
            const auto &a = anchors[i];
            int x0 = cell(a.x-a.left, width, columns), x1 = cell(a.x+a.right, width, columns);
            int y0 = cell(a.y-a.up, height, rows), y1 = cell(a.y+a.down, height, rows);
            for (int y = y0; y <= y1; ++y) for (int x = x0; x <= x1; ++x)
                bins[size_t(y) * columns + x].push_back(i);
        }
    }

    static int cell(double position, int size, int count) {
        return int(std::clamp(std::floor(position / size * count), 0., double(count-1)));
    }

    std::array<double, 6> evaluate(double x, double y) const {
        std::array<double, 6> result{};
        if (x <= 0 || x >= width || y <= 0 || y >= height) return result;
        for (auto index : bins[size_t(cell(y, height, rows)) * columns + cell(x, width, columns)]) {
            const auto &a = anchors[index];
            double rx = x < a.x ? a.left : a.right, ry = y < a.y ? a.up : a.down;
            double u = (x-a.x)/rx, v = (y-a.y)/ry, remaining = 1-u*u-v*v;
            if (remaining <= 0) continue;
            double weight = remaining*remaining*remaining;
            double gx = -6*u*remaining*remaining/rx, gy = -6*v*remaining*remaining/ry;
            result[0] += a.dx*weight; result[1] += a.dy*weight;
            result[2] += a.dx*gx; result[3] += a.dx*gy;
            result[4] += a.dy*gx; result[5] += a.dy*gy;
        }
        return result;
    }

    std::array<double, 6> invert(double tx, double ty) const {
        double x = tx, y = ty;
        for (int iteration = 0; iteration < 48; ++iteration) {
            auto field = evaluate(x, y);
            if (std::hypot(x+field[0]-tx, y+field[1]-ty) <= 1e-7) {
                double a = 1+field[2], b = field[3], c = field[4], d = 1+field[5], determinant = a*d-b*c;
                if (!std::isfinite(determinant) || determinant < .25-1e-10)
                    throw std::runtime_error("Warp inverse Jacobian is invalid");
                return {x, y, d/determinant, -b/determinant, -c/determinant, a/determinant};
            }
            x = tx-field[0]; y = ty-field[1];
        }
        throw std::runtime_error("Warp inverse did not converge within its pixel tolerance");
    }
};

struct LensMap {
    // Edge-coordinate centers, radial normalization and coefficients c0..c4.
    std::vector<std::array<double, 8>> stages;
    explicit LensMap(const std::string &text) {
        if (text.empty() || text.size() > 2048) throw std::runtime_error("Lens correction requires bounded radial stages");
        for (size_t offset = 0; offset < text.size();) {
            auto separator = text.find(';', offset);
            auto values = WarpMap::numbers(text.substr(offset, separator == std::string::npos ? separator : separator-offset), 8);
            if (stages.size() >= 2 || values[0] < 0 || values[0] > 32768 || values[1] < 0 || values[1] > 32768 ||
                values[2] <= 0 || values[2] > 16)
                throw std::runtime_error("Lens correction has unsupported center, scale or stage count");
            std::array<double, 8> stage;
            std::copy(values.begin(), values.end(), stage.begin());
            for (int i = 3; i < 8; ++i) if (std::abs(stage[i]) > 16)
                throw std::runtime_error("Lens correction coefficients exceed supported bounds");
            stages.push_back(stage);
            if (separator == std::string::npos) break;
            offset = separator+1;
            if (offset == text.size()) throw std::runtime_error("Incomplete lens correction stages");
        }
    }

    double validate_domain(const std::array<std::array<double,2>,4> &corners) const {
        double bound = 1., distance = 0., previous_x = 0., previous_y = 0.;
        bool first = true;
        for (const auto &stage : stages) {
            if (first) {
                for (const auto &point : corners)
                    distance = std::max(distance, std::hypot(point[0]-stage[0],point[1]-stage[1]));
                first = false;
            } else distance += std::hypot(previous_x-stage[0],previous_y-stage[1]);
            double radius = distance*stage[2], max_scale = 0, stage_bound = 0;
            // Interval arithmetic, rather than sampled derivatives, bounds every radius between the corners.
            for (int interval = 0; interval < 256; ++interval) {
                double low = radius*interval/256., high = radius*(interval+1)/256.;
                double flo = stage[3], fhi = stage[3], glo = stage[3], ghi = stage[3];
                double lp = 1., hp = 1.;
                for (int degree = 1; degree <= 4; ++degree) {
                    lp *= low; hp *= high;
                    double a = stage[3+degree]*lp, b = stage[3+degree]*hp;
                    flo += std::min(a,b); fhi += std::max(a,b);
                    glo += (degree+1)*std::min(a,b); ghi += (degree+1)*std::max(a,b);
                }
                if (!std::isfinite(flo) || !std::isfinite(fhi) || !std::isfinite(glo) || !std::isfinite(ghi) || flo <= .05 || glo <= .05)
                    throw std::runtime_error("Lens correction folds or becomes unstable over the requested canvas; reduce correction");
                max_scale = std::max(max_scale,fhi);
                stage_bound = std::max({stage_bound,fhi,ghi});
            }
            bound *= stage_bound;
            if (!std::isfinite(bound) || bound > 16.)
                throw std::runtime_error("Lens correction exceeds the supported magnification bound");
            // Radial mapping keeps directions about this stage's center. Bound the
            // actual projected polygon's radius, not corners of its larger AABB.
            distance *= max_scale;
            previous_x=stage[0]; previous_y=stage[1];
        }
        return bound;
    }

    std::array<double, 6> map(double x, double y) const {
        std::array<double,4> jacobian{1.,0.,0.,1.};
        for (const auto &stage : stages) {
            double dx=x-stage[0], dy=y-stage[1], r=std::hypot(dx,dy)*stage[2];
            double scale=stage[7], derivative=0.;
            for (int degree=3; degree>=0; --degree) {
                derivative=derivative*r+scale;
                scale=scale*r+stage[3+degree];
            }
            double radial=scale+r*derivative;
            if (!std::isfinite(scale) || !std::isfinite(radial) || scale<=.05 || radial<=.05 || scale>16 || radial>16)
                throw std::runtime_error("Lens correction is unstable at the requested sample");
            double factor=r>0 ? derivative*stage[2]*stage[2]/r : 0.;
            double a=scale+factor*dx*dx, b=factor*dx*dy, d=scale+factor*dy*dy;
            jacobian={a*jacobian[0]+b*jacobian[2],a*jacobian[1]+b*jacobian[3],
                      b*jacobian[0]+d*jacobian[2],b*jacobian[1]+d*jacobian[3]};
            x=stage[0]+dx*scale; y=stage[1]+dy*scale;
        }
        return {x,y,jacobian[0],jacobian[1],jacobian[2],jacobian[3]};
    }
};

// Radial vignetting gain on the full source raster, in linear light, before any geometry sampling.
// Centers use the --lens-stages edge convention: pixel (x,y) has its center at (x+.5,y+.5).
// Rows are independent and every helper used per pixel is const, so bands give bit-identical output.
template <class Rows> void run_row_bands(int threads, int count, Rows &rows) {
    const int n = std::clamp(threads, 1, std::max(1, count));
    if (n == 1) { rows(0, count); return; }
    std::vector<std::exception_ptr> errors(n);
    auto band = [&](int i) {
        try { rows(int(int64_t(count) * i / n), int(int64_t(count) * (i + 1) / n)); }
        catch (...) { errors[i] = std::current_exception(); }
    };
    std::vector<std::thread> workers;
    try { for (int i = 1; i < n; ++i) workers.emplace_back(band, i); }
    catch (...) { for (auto &worker : workers) worker.join(); throw; }
    band(0);
    for (auto &worker : workers) worker.join();
    for (auto &error : errors) if (error) std::rethrow_exception(error);
}

struct LensVignetting : LinearTransfer {
    double cx, cy, norm, k1, k2, k3, strength;
    int full_width = 0, full_height = 0;  // the stored raster; a reduced decode maps its pixels onto it

    LensVignetting(const std::string &text, int width, int height) : full_width(width), full_height(height) {
        std::vector<double> v;
        try { v = WarpMap::numbers(text, 7); }
        catch (const std::exception &) { throw std::runtime_error("Lens vignetting requires cx,cy,norm,k1,k2,k3,strength as finite numbers"); }
        cx=v[0]; cy=v[1]; norm=v[2]; k1=v[3]; k2=v[4]; k3=v[5]; strength=v[6];
        if (cx < 0 || cx > 32768 || cy < 0 || cy > 32768 || norm <= 0 || norm > 16 || strength < 0 || strength > 2 ||
            std::abs(k1) > 16 || std::abs(k2) > 16 || std::abs(k3) > 16)
            throw std::runtime_error("Lens vignetting has unsupported center, scale, coefficients or strength");
        double radius = 0;
        for (double x : {0., double(width)}) for (double y : {0., double(height)})
            radius = std::max(radius, std::hypot(x-cx, y-cy)*norm);
        const double extent = radius*radius;
        // Interval bound of 1+k1*s+k2*s^2+k3*s^3 over every squared radius s in the image.
        for (int interval = 0; interval < 256; ++interval) {
            double low = extent*interval/256., high = extent*(interval+1)/256., lp = 1, hp = 1, minimum = 1;
            for (double k : {k1, k2, k3}) { lp *= low; hp *= high; minimum += std::min(k*lp, k*hp); }
            if (!std::isfinite(minimum) || minimum <= 0)
                throw std::runtime_error("Lens vignetting model is not positive over the image; reduce correction");
        }
    }

    void apply(AVFrame *frame, int threads = 1) {
        if (strength == 0 || (k1 == 0 && k2 == 0 && k3 == 0)) return;
        if (frame->format != AV_PIX_FMT_GBRP16LE) throw std::runtime_error("Lens vignetting requires planar RGB16 input");
        load(frame->color_trc);
        check(av_frame_make_writable(frame), "prepare lens vignetting frame");
        const double scale = norm*norm;
        const double fx = double(full_width)/frame->width, fy = double(full_height)/frame->height;
        auto rows = [&](int first, int last) {
        for (int y = first; y < last; ++y) {
            if (interrupt(nullptr)) throw std::runtime_error("cancelled");
            uint16_t *rows[3];
            for (int c = 0; c < 3; ++c) rows[c] = reinterpret_cast<uint16_t *>(frame->data[c] + size_t(y)*frame->linesize[c]);
            const double dy = (y+.5)*fy-cy;
            for (int x = 0; x < frame->width; ++x) {
                const double dx = (x+.5)*fx-cx, s = (dx*dx+dy*dy)*scale;
                const double denominator = 1+s*(k1+s*(k2+s*k3));
                if (!(denominator > 0)) throw std::runtime_error("Lens vignetting model is not positive at the requested pixel");
                const double gain = strength == 1 ? 1/denominator : std::pow(denominator, -strength);
                if (gain == 1) continue;
                for (int c = 0; c < 3; ++c) rows[c][x] = encode(decode[rows[c][x]]*gain);
            }
        }
        };
        run_row_bands(threads, frame->height, rows);
    }
};

// Lateral colour: red/blue source points scale radially about the optical center (edge convention).
struct LensTCA {
    double cx, cy, norm, radius = 0;
    std::array<double, 3> red{}, blue{};  // v + c*r + b*r^2

    LensTCA(const std::string &text, int width, int height) {
        std::vector<double> v;
        try { v = WarpMap::numbers(text, 9); }
        catch (const std::exception &) { throw std::runtime_error("Lens colour fringing requires cx,cy,norm,vr,cr,br,vb,cb,bb as finite numbers"); }
        cx=v[0]; cy=v[1]; norm=v[2];
        red={v[3],v[4],v[5]}; blue={v[6],v[7],v[8]};
        if (cx < 0 || cx > 32768 || cy < 0 || cy > 32768 || norm <= 0 || norm > 16)
            throw std::runtime_error("Lens colour fringing has unsupported center or scale");
        for (double x : {0., double(width)}) for (double y : {0., double(height)})
            radius = std::max(radius, std::hypot(x-cx, y-cy)*norm);
        for (const auto &k : {red, blue}) {
            for (double value : k) if (std::abs(value) > 16)
                throw std::runtime_error("Lens colour fringing coefficients exceed supported bounds");
            // Scale and radial derivative v+2cr+3br^2 must stay positive and bounded over the source.
            for (int interval = 0; interval < 256; ++interval) {
                double lo = radius*interval/256., hi = radius*(interval+1)/256.;
                double low = k[0]+std::min(k[1]*lo, k[1]*hi)+std::min(k[2]*lo*lo, k[2]*hi*hi);
                double high = k[0]+std::max(k[1]*lo, k[1]*hi)+std::max(k[2]*lo*lo, k[2]*hi*hi);
                double slope = k[0]+std::min(2*k[1]*lo, 2*k[1]*hi)+std::min(3*k[2]*lo*lo, 3*k[2]*hi*hi);
                if (!std::isfinite(low) || !std::isfinite(high) || !std::isfinite(slope) || low < .5 || high > 2 || slope < .5)
                    throw std::runtime_error("Lens colour fringing correction is unstable over the image; reduce correction");
            }
        }
    }

    // u,v are pixel-index sample coordinates (center at integers), as SpatialMap::sample uses.
    auto points(double u, double v) const {
        const double dx = u+.5-cx, dy = v+.5-cy;
        // Hold the scale beyond the validated source-corner radius; such points lie outside the source.
        const double r = (blue[1] || blue[2] || red[1] || red[2]) ? std::min(std::hypot(dx, dy)*norm, radius) : 0.;
        auto point = [&](const std::array<double, 3> &k) -> std::array<double, 2> {
            const double s = k[0]+r*(k[1]+r*k[2]);
            if (s == 1) return {u, v};  // Identity coefficients stay bit-exact.
            return {cx+dx*s-.5, cy+dy*s-.5};
        };
        return std::make_pair(point(blue), point(red));
    }
};

struct SpatialMap {
    std::array<double, 9> inverse{};  // the selected piece's matrix
    std::vector<std::pair<int, std::array<double, 9>>> pieces;  // (first output tick, inverse), ascending
    static constexpr size_t max_pieces = 4096;
    int width = 0, height = 0;
    int crop_x = 0, crop_y = 0, crop_width = 0, crop_height = 0;
    bool clamp_border = false;
    std::unique_ptr<WarpMap> warp;
    std::unique_ptr<LensMap> lens;
    std::unique_ptr<LensVignetting> vignetting;
    std::unique_ptr<LensTCA> tca;
    int threads = 1;  // admitted against the memory budget (one thread stack each)
    static constexpr int max_taps = 256;
    // Stabilize: this frame's source translation, applied after the matrix and before Lens.
    bool stabilized = false;
    std::array<double, 2> shift{};
    bool subject_tracking = false;
    subject::Matrix tracked{};

    SpatialMap(const std::string &matrix, const std::string &size, const std::string &border,
               int x, int y, int cw, int ch) {
        if (border != "clamp" && border != "black") throw std::runtime_error("Geometry border must be clamp or black");
        clamp_border = border == "clamp";
        auto comma = size.find(',');
        if (comma == std::string::npos || size.find(',', comma + 1) != std::string::npos)
            throw std::runtime_error("Geometry requires expected source width,height");
        width = integer(size.substr(0, comma), 2, 32768);
        height = integer(size.substr(comma + 1), 2, 32768);
        crop_x=x; crop_y=y; crop_width=cw ? cw : width; crop_height=ch ? ch : height;
        validate_geometry({width,height,crop_x,crop_y,crop_width,crop_height,2,2});
        inverse = parse(matrix);
        pieces = {{0, inverse}};
    }

    // Nine bounded, non-singular coefficients with no projective pole over the corrected canvas.
    std::array<double, 9> parse(const std::string &matrix) const {
        std::array<double, 9> m{};
        size_t offset = 0;
        for (int i = 0; i < 9; ++i) {
            auto comma = matrix.find(',', offset);
            if ((i < 8) != (comma != std::string::npos))
                throw std::runtime_error("Geometry requires nine inverse matrix coefficients");
            auto text = matrix.substr(offset, comma == std::string::npos ? comma : comma - offset);
            size_t end = 0;
            m[i] = std::stod(text, &end);
            if (end != text.size() || !std::isfinite(m[i]) || std::abs(m[i]) > 1e12)
                throw std::runtime_error("Geometry matrix must contain bounded finite coefficients");
            offset = comma + 1;
        }
        double determinant = m[0] * (m[4]*m[8] - m[5]*m[7]) - m[1] * (m[3]*m[8] - m[5]*m[6]) + m[2] * (m[3]*m[7] - m[4]*m[6]);
        if (!std::isfinite(determinant) || std::abs(determinant) < 1e-12)
            throw std::runtime_error("Geometry matrix is singular");
        bool positive = m[8] > 0;
        for (double x : {double(crop_x), double(crop_x+crop_width)}) for (double y : {double(crop_y), double(crop_y+crop_height)}) {
            double denominator = m[6] * x + m[7] * y + m[8];
            if (std::abs(denominator) < 1e-9 || (denominator > 0) != positive)
                throw std::runtime_error("Geometry has a projective pole inside the corrected canvas");
        }
        return m;
    }

    // --geometry-pieces "tick:m0,...,m8;...": per-piece inverse matrices keyed by first output tick.
    void schedule(const std::string &text) {
        pieces.clear();
        size_t offset = 0;
        while (offset <= text.size()) {
            auto semicolon = text.find(';', offset);
            auto entry = text.substr(offset, semicolon == std::string::npos ? semicolon : semicolon - offset);
            auto colon = entry.find(':');
            if (colon == std::string::npos || pieces.size() >= max_pieces)
                throw std::runtime_error("Geometry pieces require at most 4096 tick:matrix entries");
            int tick = integer(entry.substr(0, colon), 0, 10000000);
            if (pieces.empty() ? tick != 0 : tick <= pieces.back().first)
                throw std::runtime_error("Geometry piece ticks must ascend from 0");
            pieces.emplace_back(tick, parse(entry.substr(colon + 1)));
            if (semicolon == std::string::npos) break;
            offset = semicolon + 1;
        }
        inverse = pieces.front().second;
    }

    // Matrix of the piece containing output tick; returns whether it changed.
    bool select(int tick) {
        auto chosen = pieces.front().second;
        for (const auto &[first, m] : pieces) if (first <= tick) chosen = m;
        if (chosen == inverse) return false;
        inverse = chosen;
        return true;
    }

    static double lanczos(double distance) {
        constexpr double pi = 3.14159265358979323846;
        distance = std::abs(distance);
        if (distance < 1e-12) return 1.;
        if (distance >= 3.) return 0.;
        return std::sin(pi * distance) * std::sin(pi * distance / 3.) / (pi * pi * distance * distance / 3.);
    }

    void validate_footprint(const std::array<int, 4> &start, const std::array<int, 4> &end, int dw, int dh) const {
        for (const auto &piece : pieces) validate_footprint(piece.second, start, end, dw, dh);
    }

    void validate_footprint(const std::array<double, 9> &m, const std::array<int, 4> &start, const std::array<int, 4> &end,
                            int dw, int dh) const {
        double minimum = std::numeric_limits<double>::infinity(), ux = 0, uy = 0, vx = 0, vy = 0;
        std::array<std::array<double,2>,4> projected{};
        size_t corner = 0;
        for (double x : {double(std::min(start[0], end[0])), double(std::max(start[0]+start[2], end[0]+end[2]))})
            for (double y : {double(std::min(start[1], end[1])), double(std::max(start[1]+start[3], end[1]+end[3]))}) {
                double denominator = m[6]*x + m[7]*y + m[8];
                minimum = std::min(minimum, std::abs(denominator));
                double nu = m[0]*x + m[1]*y + m[2], nv = m[3]*x + m[4]*y + m[5];
                projected[corner++]={nu/denominator,nv/denominator};
                ux = std::max(ux, std::abs(m[0]*denominator - m[6]*nu));
                uy = std::max(uy, std::abs(m[1]*denominator - m[7]*nu));
                vx = std::max(vx, std::abs(m[3]*denominator - m[6]*nv));
                vy = std::max(vy, std::abs(m[4]*denominator - m[7]*nv));
            }
        double dx = double(std::max(start[2], end[2])) / dw, dy = double(std::max(start[3], end[3])) / dh;
        double sx = warp ? std::hypot(ux,uy)*std::max(dx,dy)/(1-warp->contraction) : std::hypot(ux*dx,uy*dy);
        double sy = warp ? std::hypot(vx,vy)*std::max(dx,dy)/(1-warp->contraction) : std::hypot(vx*dx,vy*dy);
        if (lens) sx=sy=lens->validate_domain(projected)*std::hypot(sx,sy);
        // Conservative bounds cover every tick and every output pixel before creating an output file.
        if (sx / (minimum*minimum) > (max_taps-2)/6. || sy / (minimum*minimum) > (max_taps-2)/6.)
            throw std::runtime_error("Straighten minification exceeds the supported 256-tap Lanczos footprint; use a larger output or milder correction");
    }

    // Radial distortion and chromatic aberration move both axes at every pixel.
    // Share one immutable kernel table across all rows of a CPU preview.
    struct LensKernel {
        static constexpr int steps = 2048;
        std::array<double, 3 * steps + 1> samples;

        LensKernel() {
            for (int i = 0; i <= 3 * steps; ++i) samples[i] = lanczos(double(i) / steps);
        }

        double weight(double offset) const {
            const double position = std::abs(offset) * steps;
            const int i = int(position);
            if (i < 1 || i + 2 > 3 * steps) return lanczos(offset);
            // Newton's cubic through the actual Lanczos samples at 0,1,-1,2.
            // Inside (-3,3), L(x) = E cos(pi x (U + V/3)) for independent
            // uniform U,V in [-1,1]. Thus |L''''| <= (4 pi/3)^4 and the
            // interpolation error <= (4 pi/3)^4 * (9/16) / (24 * steps^4)
            // < 4.2e-13. Never interpolate across the cutoff.
            const double t = position - i;
            const double *p = samples.data() + i;
            const double a = p[1] - p[0];
            const double b = a - (p[0] - p[-1]);
            const double c = (p[2] - p[1]) - a - b;
            return p[0] + t * (a + (t - 1.) * (.5 * b + (t + 1.) * (1./6.) * c));
        }
    };
    std::unique_ptr<LensKernel> lens_kernel;

    static int weights(double center, double scale, std::array<double, max_taps> &values, int &first,
                       const LensKernel *kernel = nullptr) {
        if (!std::isfinite(center) || !std::isfinite(scale) || scale > (max_taps - 2) / 6.)
            throw std::runtime_error("Straighten minification exceeds the supported 256-tap Lanczos footprint; use a larger output or milder correction");
        first = int(std::ceil(center - 3 * scale));
        int count = int(std::floor(center + 3 * scale)) - first + 1;
        if (count < 1 || count > max_taps)
            throw std::runtime_error("Invalid geometry resampling footprint");
        double sum = 0;
        if (kernel) {
            if (count > table_taps) return 0;
            double norm = 0.;
            for (int i = 0; i < count; ++i) {
                sum += values[i] = kernel->weight((center - first - i) / scale);
                norm += std::abs(values[i]);
            }
            if (sum < .5 || norm > 4 * sum) return 0;
        } else {
            for (int i = 0; i < count; ++i) sum += values[i] = lanczos((center - first - i) / scale);
        }
        if (std::abs(sum) < 1e-12) throw std::runtime_error("Invalid geometry resampling weights");
        for (int i = 0; i < count; ++i) values[i] /= sum;
        return count;
    }

    // A JPEG reduced decode (IDCT scaling) is ceil(full / 2^k) on both axes.
    bool reduced_of(int w, int h) const {
        for (int k = 0; k <= 3; ++k)
            if (w == AV_CEIL_RSHIFT(width, k) && h == AV_CEIL_RSHIFT(height, k)) return true;
        return false;
    }

    // For crop, fill zoom and translation every row uses the same horizontal weights.
    static constexpr int table_taps = 16;
    struct Stencil {
        std::array<double, table_taps> weight;
        std::array<int, table_taps> index;
        double norm = 0.;
        int count = 0, nearest = -2;  // -2 fractional, -1 integer outside the source
    };
    using RGB = std::array<double, 3>;
    static constexpr int stripe = 64;
    struct RowCache {
        std::array<std::array<RGB, stripe>, table_taps> pixels;
        std::array<int, table_taps> source;
    };
    bool axis_tables = false, reuse_rows = false;
    uint64_t table_bytes(int columns) const {
        const auto &m = inverse;
        if (columns > 2048 || pieces.size() != 1 || m[1] || m[3] || m[6] || m[7] || m[8] != 1. ||
            m[0] < .5 || m[0] > 1. || m[4] < .5 || m[4] > 1. ||
            warp || lens || tca || vignetting || subject_tracking) return 0;
        return sizeof(Stencil) * size_t(columns);
    }

    // At most 16 taps per axis and L1 norms <= 4 give an absolute term sum
    // below 1.05e6 per channel. Each ordering uses <= 768 operations, so its
    // binary64 roundoff is below 1e-7 (gamma_768 * 1.05e6). Near a half code
    // always use the reference j-then-i sum, with a much wider 1e-4 guard.
    static bool unambiguous(const RGB &value, double margin = .0001) {
        for (double v : value)
            if (std::abs(v - std::floor(v) - .5) <= margin) return false;
        return true;
    }

    void sample_translation(const AVFrame *input, AVFrame *output, const std::array<int, 4> &box,
                            int origin_x, int origin_y, double dx, double dy, double px, double py,
                            double rx, double ry) const {
        const bool cropped = crop_x || crop_y || crop_width != width || crop_height != height;
        const bool tap_crop = cropped && !stabilized;
        const bool reduced = input->width != width || input->height != height;
        auto plan = [&](Stencil &stencil, int axis, int location) {
            const int start = axis ? crop_y : crop_x;
            const int end = start + (axis ? crop_height : crop_width);
            const int size = axis ? input->height : input->width;
            const double step = axis ? dy : dx, pan = axis ? py : px, ratio = axis ? ry : rx;
            const double zoom = inverse[axis ? 4 : 0];
            const double scale = std::max(1., (zoom * pan) * step * ratio);
            const double canvas = box[axis] + ((location + .5) * step) * pan;
            double center = zoom * canvas + inverse[axis ? 5 : 2] - .5;
            if (cropped) {
                if (clamp_border) center = std::clamp(center, double(start), double(end-1));
                else if (center+.5 < start || center+.5 > end) return;
            }
            center += shift[axis];
            if (reduced) center = (center + .5) * ratio - .5;
            if (clamp_border) center = std::clamp(center, -3*scale, size-1+3*scale);
            else if (center + 3*scale < 0 || center - 3*scale >= size) return;
            const int low = tap_crop ? int(std::floor(start * ratio)) : 0;
            const int high = tap_crop ? std::min(size, int(std::ceil(end * ratio))) - 1 : size-1;
            auto source = [&](int i) {
                return clamp_border ? std::clamp(i, low, high) : (i < low || i > high ? -1 : i);
            };
            if (scale <= 1.000000001 && std::abs(center - std::round(center)) < 1e-9)
                stencil.nearest = source(int(std::round(center)));
            int first = 0;
            std::array<double, max_taps> values;
            int count = weights(center, scale, values, first);
            if (count > table_taps) throw std::logic_error("Invalid translation table footprint");
            for (int i = 0; i < count; ++i) {
                int index = source(first + i);
                if (index < 0 || values[i] == 0.) continue;
                stencil.index[stencil.count] = index;
                stencil.weight[stencil.count++] = values[i];
                stencil.norm += std::abs(values[i]);
            }
        };
        std::vector<Stencil> columns(output->width);
        for (int x = 0; x < output->width; ++x) plan(columns[x], 0, origin_x + x);
        const bool cacheable = reuse_rows && std::all_of(columns.begin(), columns.end(),
                                                         [](const Stencil &s) { return s.norm <= 4.; });
        const bool integer_x = std::all_of(columns.begin(), columns.end(),
                                           [](const Stencil &s) { return s.nearest != -2; });
        auto row = [&](int c, int iy) {
            return reinterpret_cast<const uint16_t *>(input->data[c] + size_t(iy) * input->linesize[c]);
        };
        auto accumulate = [&](RGB &value, int iy, const Stencil &horizontal, double wy) {
            const uint16_t *a = row(0, iy), *b = row(1, iy), *d = row(2, iy);
            for (int i = 0; i < horizontal.count; ++i) {
                int ix = horizontal.index[i];
                double weight = horizontal.weight[i] * wy;
                value[0] += a[ix] * weight;
                value[1] += b[ix] * weight;
                value[2] += d[ix] * weight;
            }
        };
        auto rows = [&](int first, int last) {
            auto cache = cacheable ? std::make_unique<RowCache>() : nullptr;
            const int step = cache ? stripe : output->width;
            for (int left = 0; left < output->width; left += step) {
                const int right = std::min(left + step, output->width);
                if (cache) cache->source.fill(-1);
                for (int y = first; y < last; ++y) {
                    if (interrupt(nullptr)) throw std::runtime_error("cancelled");
                    Stencil vertical;
                    plan(vertical, 1, origin_y + y);
                    const bool reuse = cache && vertical.norm <= 4. && !(integer_x && vertical.nearest != -2);
                    std::array<const RGB *, table_taps> lines;
                    if (reuse) {
                        // A stencil spans <= 16 consecutive rows, so no two
                        // distinct rows in use can alias the same ring slot.
                        for (int j = 0; j < vertical.count; ++j) {
                            const int iy = vertical.index[j], slot = iy % table_taps;
                            RGB *line = cache->pixels[slot].data();
                            if (cache->source[slot] != iy) {
                                for (int x = left; x < right; ++x) {
                                    line[x-left] = {};
                                    accumulate(line[x-left], iy, columns[x], 1.);
                                }
                                cache->source[slot] = iy;
                            }
                            lines[j] = line;
                        }
                    }
                    uint16_t *dst[3];
                    for (int c = 0; c < 3; ++c)
                        dst[c] = reinterpret_cast<uint16_t *>(output->data[c] + size_t(y) * output->linesize[c]);
                    for (int x = left; x < right; ++x) {
                        const Stencil &horizontal = columns[x];
                        if (horizontal.nearest != -2 && vertical.nearest != -2) {
                            for (int c = 0; c < 3; ++c)
                                dst[c][x] = horizontal.nearest < 0 || vertical.nearest < 0 ? 0
                                    : row(c, vertical.nearest)[horizontal.nearest];
                            continue;
                        }
                        RGB value{};
                        if (reuse) {
                            for (int j = 0; j < vertical.count; ++j)
                                for (int c = 0; c < 3; ++c)
                                    value[c] += lines[j][x-left][c] * vertical.weight[j];
                        }
                        if (!reuse || !unambiguous(value)) {
                            value = {};
                            for (int j = 0; j < vertical.count; ++j)
                                accumulate(value, vertical.index[j], horizontal, vertical.weight[j]);
                        }
                        for (int c = 0; c < 3; ++c)
                            dst[c][x] = uint16_t(std::clamp(value[c], 0., 65535.) + .5);
                    }
                }
            }
        };
        run_row_bands(threads, output->height, rows);
    }

    void sample(const AVFrame *input, AVFrame *output, const std::array<int, 4> &box,
                int canvas_width, int canvas_height, int origin_x, int origin_y) const {
        if (!reduced_of(input->width, input->height))
            throw std::runtime_error("Geometry source dimensions changed after planning");
        // Every coordinate below is in full-source pixels; the input raster may be a reduced decode of it.
        const int in_w = input->width, in_h = input->height;
        const double rx = double(in_w) / width, ry = double(in_h) / height;
        const auto &m = inverse;
        // A tile changes only where sampling begins. Warp, lens, Lanczos footprint and
        // source boundaries are all defined on the complete delivery canvas.
        const double dx = double(crop_width) / canvas_width, dy = double(crop_height) / canvas_height;
        const double px = double(box[2])/crop_width, py = double(box[3])/crop_height;
        if (axis_tables && m[0] * px * dx * rx <= (table_taps-1) / 6. &&
            m[4] * py * dy * ry <= (table_taps-1) / 6.)
            return sample_translation(input, output, box, origin_x, origin_y, dx, dy, px, py, rx, ry);
        auto rows = [&](int first, int last) {
        std::array<double, max_taps> wx{}, wy{};
        for (int y = first; y < last; ++y) {
            if (interrupt(nullptr)) throw std::runtime_error("cancelled");
            uint16_t *destination[3];
            for (int c = 0; c < 3; ++c) destination[c] = reinterpret_cast<uint16_t *>(output->data[c] + size_t(y) * output->linesize[c]);
            double target_y = (origin_y + y + .5) * dy;
            for (int x = 0; x < output->width; ++x) {
                double cx = (origin_x + x + .5) * dx, cy = target_y;
                std::array<double, 6> unwarped{cx,cy,1.,0.,0.,1.};
                if (warp) unwarped = warp->invert(cx,cy);
                // Reverse the agreed Lens → Crop → Straighten → Pan → Warp chain.
                cx = box[0] + unwarped[0]*px; cy = box[1] + unwarped[1]*py;
                unwarped[2]*=px; unwarped[3]*=px; unwarped[4]*=py; unwarped[5]*=py;
                double denominator = m[6] * cx + m[7] * cy + m[8];
                double nu = m[0] * cx + m[1] * cy + m[2], nv = m[3] * cx + m[4] * cy + m[5];
                double u = nu / denominator - .5, v = nv / denominator - .5;
                double square = denominator * denominator;
                double hx = (m[0]*denominator-m[6]*nu)/square, hy = (m[1]*denominator-m[7]*nu)/square;
                double vx = (m[3]*denominator-m[6]*nv)/square, vy = (m[4]*denominator-m[7]*nv)/square;
                bool cropped = crop_x || crop_y || crop_width != width || crop_height != height;
                // Without Lens, taps must stay inside the crop; Lens maps the crop to uncropped source pixels.
                // A stabilized crop moves over the source, so its taps may use the whole source.
                const bool tap_crop = cropped && !lens && !stabilized;
                // Tap limits in input pixels (identical to the crop edges at full decode).
                const int left = tap_crop ? int(std::floor(crop_x * rx)) : 0, top = tap_crop ? int(std::floor(crop_y * ry)) : 0;
                const int right = tap_crop ? std::min(in_w, int(std::ceil((crop_x + crop_width) * rx))) - 1 : in_w - 1;
                const int bottom = tap_crop ? std::min(in_h, int(std::ceil((crop_y + crop_height) * ry))) - 1 : in_h - 1;
                if (cropped && !clamp_border && (u+.5 < crop_x || v+.5 < crop_y ||
                        u+.5 > crop_x+crop_width || v+.5 > crop_y+crop_height)) {
                    for (int c=0;c<3;++c) destination[c][x]=0;
                    continue;
                }
                if (cropped && clamp_border) {
                    u=std::clamp(u,double(crop_x),double(crop_x+crop_width-1));
                    v=std::clamp(v,double(crop_y),double(crop_y+crop_height-1));
                }
                // S'(p) = S(p + d): the crop belongs to the stabilized source, so shift after crop handling.
                u += shift[0]; v += shift[1];
                if (lens) {
                    auto corrected=lens->map(u+.5,v+.5);
                    u=corrected[0]-.5; v=corrected[1]-.5;
                    double a=corrected[2]*hx+corrected[3]*vx, b=corrected[2]*hy+corrected[3]*vy;
                    vx=corrected[4]*hx+corrected[5]*vx; vy=corrected[4]*hy+corrected[5]*vy;
                    hx=a; hy=b;
                }
                if (subject_tracking) {
                    // Matches are in stored source coordinates. Include the tracking Jacobian
                    // in the common Lanczos footprint, without an intermediate resample.
                    const auto &t=tracked;
                    double x=u+.5, y=v+.5, d=t[6]*x+t[7]*y+1.;
                    if (!(d>.01)) throw std::runtime_error("Unstable Stabilize projection");
                    double p=(t[0]*x+t[1]*y+t[2])/d, q=(t[3]*x+t[4]*y+t[5])/d;
                    double a=(t[0]-p*t[6])/d, b=(t[1]-p*t[7])/d;
                    double c=(t[3]-q*t[6])/d, e=(t[4]-q*t[7])/d;
                    double tx=a*hx+b*vx, ty=a*hy+b*vy;
                    vx=c*hx+e*vx; vy=c*hy+e*vy;
                    hx=tx; hy=ty; u=p-.5; v=q-.5;
                }
                const double fsx = std::hypot((hx*unwarped[2]+hy*unwarped[4])*dx, (hx*unwarped[3]+hy*unwarped[5])*dy);
                const double fsy = std::hypot((vx*unwarped[2]+vy*unwarped[4])*dx, (vx*unwarped[3]+vy*unwarped[5])*dy);
                double sx = std::max(1., fsx), sy = std::max(1., fsy);
                if (!std::isfinite(u) || !std::isfinite(v) || !std::isfinite(sx) || !std::isfinite(sy) ||
                    sx > (max_taps - 2) / 6. || sy > (max_taps - 2) / 6.)
                    throw std::runtime_error("Straighten minification exceeds the supported 256-tap Lanczos footprint; use a larger output or milder correction");
                // Input-pixel footprint: the full-source footprint scaled to the decoded raster.
                const double isx = std::max(1., fsx * rx), isy = std::max(1., fsy * ry);
                // Sample planes [c0,c1) at full-source (u,v); every channel shares the border and crop-tap rules.
                auto put = [&](double u, double v, int c0, int c1) {
                    const double sx = isx, sy = isy;
                    if (in_w != width || in_h != height) { u = (u + .5) * rx - .5; v = (v + .5) * ry - .5; }
                    // Black outside the source; avoid converting far-off projective coordinates to integers.
                    if (clamp_border) {
                        u = std::clamp(u, -3*sx, in_w-1+3*sx);
                        v = std::clamp(v, -3*sy, in_h-1+3*sy);
                    } else if (u + 3*sx < 0 || v + 3*sy < 0 || u - 3*sx >= in_w || v - 3*sy >= in_h) {
                        for (int c = c0; c < c1; ++c) destination[c][x] = 0;
                        return;
                    }
                    if (sx <= 1.000000001 && sy <= 1.000000001 && std::abs(u - std::round(u)) < 1e-9 && std::abs(v - std::round(v)) < 1e-9) {
                        int ix = int(std::round(u)), iy = int(std::round(v));
                        if (clamp_border) { ix = std::clamp(ix, left, right); iy = std::clamp(iy, top, bottom); }
                        for (int c = c0; c < c1; ++c)
                            destination[c][x] = ix >= left && ix <= right && iy >= top && iy <= bottom
                                ? reinterpret_cast<const uint16_t *>(input->data[c] + size_t(iy) * input->linesize[c])[ix] : 0;
                        return;
                    }
                    const LensKernel *kernel = sx <= 2.5 && sy <= 2.5 ? lens_kernel.get() : nullptr;
                    for (;;) {
                        int first_x = 0, first_y = 0;
                        int nx = weights(u, sx, wx, first_x, kernel), ny = weights(v, sy, wy, first_y, kernel);
                        if (!nx || !ny) { kernel = nullptr; continue; }
                        RGB value{};
                        const bool interior = kernel && first_x >= left && first_x + nx <= right + 1;
                        for (int j = 0; j < ny; ++j) {
                            int iy = first_y + j;
                            if (clamp_border) iy = std::clamp(iy, top, bottom);
                            if (iy < top || iy > bottom || wy[j] == 0.) continue;
                            const uint16_t *rows[3]{};
                            for (int c = c0; c < c1; ++c) rows[c] = reinterpret_cast<const uint16_t *>(input->data[c] + size_t(iy) * input->linesize[c]);
                            // A complete span needs no per-tap bounds checks. TCA
                            // samples one plane at a time; keep the same j,i order.
                            if (interior) {
                                if (c1 == c0 + 1) {
                                    const auto *pixels = rows[c0] + first_x;
                                    double total = value[c0];
                                    for (int i = 0; i < nx; ++i) total += pixels[i] * (wx[i] * wy[j]);
                                    value[c0] = total;
                                } else {
                                    for (int i = 0; i < nx; ++i) {
                                        double weight = wx[i] * wy[j];
                                        for (int c = 0; c < 3; ++c) value[c] += rows[c][first_x + i] * weight;
                                    }
                                }
                                continue;
                            }
                            for (int i = 0; i < nx; ++i) {
                                int ix = first_x + i;
                                if (clamp_border) ix = std::clamp(ix, left, right);
                                if (ix < left || ix > right) continue;
                                double weight = wx[i] * wy[j];
                                for (int c = c0; c < c1; ++c) value[c] += rows[c][ix] * weight;
                            }
                        }
                        // Allow 1e-12 per tap including binary64 and sin roundoff.
                        // The normalized L1 error is at most 16e-12*(1+4)/.5 per
                        // axis, hence < 9e-5 codes over both axes at 65535. Redo
                        // both axes with the reference kernel near every half code.
                        if (kernel && !unambiguous(value, .001)) { kernel = nullptr; continue; }
                        for (int c = c0; c < c1; ++c) destination[c][x] = uint16_t(std::clamp(value[c], 0., 65535.) + .5);
                        break;
                    }
                };
                if (!tca) { put(u, v, 0, 3); continue; }
                // GBRP planes are 0 green, 1 blue, 2 red. Red/blue reuse green's footprint: TCA scales stay
                // within [.5,2] (typically 1±0.1%), so their Jacobians differ from green's only by that factor.
                auto [blue, red] = tca->points(u, v);
                put(u, v, 0, 1);
                put(blue[0], blue[1], 1, 2);
                put(red[0], red[1], 2, 3);
            }
        }
        };
        run_row_bands(threads, output->height, rows);
    }
};

// Optional CUDA execution of SpatialMap (+ vignetting); the CPU SpatialMap stays the reference and fallback.
struct SpatialGPU {
    void *library = nullptr, *context = nullptr;
    PtmSpatialProcess process = nullptr;
    PtmSpatialDestroy destroy = nullptr;
    PtmSpatialInverse set_inverse = nullptr;
    PtmSpatialShift set_shift = nullptr;  // also marks reduced-decode input support
    std::array<double, 9> uploaded{};
    std::array<double, 2> uploaded_shift{};
    int input_width = 0, input_height = 0;
    ~SpatialGPU() {
        if (context) destroy(context);
        if (library) dlclose(library);
    }
    bool open(const SpatialMap &map, int dw, int dh, int iw, int ih, const fs::path &directory, uint64_t budget,
              std::string &message) {
        library = dlopen((directory / "timelapse-cuda.so").c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!library) { message = dlerror(); return false; }
        auto create = reinterpret_cast<PtmSpatialCreate>(dlsym(library, "ptm_gpu_spatial_create"));
        process = reinterpret_cast<PtmSpatialProcess>(dlsym(library, "ptm_gpu_spatial_process"));
        destroy = reinterpret_cast<PtmSpatialDestroy>(dlsym(library, "ptm_gpu_spatial_destroy"));
        if (!create || !process || !destroy) { message = "GPU module has no spatial support"; return false; }
        set_inverse = reinterpret_cast<PtmSpatialInverse>(dlsym(library, "ptm_gpu_spatial_inverse"));
        if (map.pieces.size() > 1 && !set_inverse) { message = "GPU module has no per-piece geometry support"; return false; }
        set_shift = reinterpret_cast<PtmSpatialShift>(dlsym(library, "ptm_gpu_spatial_shift"));
        if ((map.stabilized || iw != map.width || ih != map.height) && !set_shift) {
            message = "GPU module has no Stabilize or reduced-decode support"; return false;
        }
        uploaded = map.inverse;
        if (map.stabilized) uploaded_shift = {std::nan(""), std::nan("")};  // NaN != any shift: the first sample uploads
        input_width = iw; input_height = ih;
        PtmSpatial s{};
        s.width = map.width; s.height = map.height;
        s.input_width = iw; s.input_height = ih;
        s.crop_x = map.crop_x; s.crop_y = map.crop_y; s.crop_width = map.crop_width; s.crop_height = map.crop_height;
        s.dw = dw; s.dh = dh; s.clamp_border = map.clamp_border;
        std::copy(map.inverse.begin(), map.inverse.end(), s.inverse);
        if (map.lens) {
            s.lens_stages = int(map.lens->stages.size());
            for (int i = 0; i < s.lens_stages; ++i) std::copy(map.lens->stages[i].begin(), map.lens->stages[i].end(), s.lens[i]);
        }
        if (const auto &v = map.vignetting; v && v->strength != 0 && (v->k1 != 0 || v->k2 != 0 || v->k3 != 0)) {
            s.vignetting = 1;
            double values[7]{v->cx, v->cy, v->norm, v->k1, v->k2, v->k3, v->strength};
            std::copy(values, values + 7, s.vignette);
        }
        if (const auto &t = map.tca) {
            s.tca = 1;
            double center[4]{t->cx, t->cy, t->norm, t->radius};
            std::copy(center, center + 4, s.tca_center);
            std::copy(t->red.begin(), t->red.end(), s.red); std::copy(t->blue.begin(), t->blue.end(), s.blue);
        }
        std::vector<double> anchors;
        std::vector<int> offsets, indices;
        if (const auto &w = map.warp) {
            for (const auto &a : w->anchors) anchors.insert(anchors.end(), {a.x, a.y, a.dx, a.dy, a.left, a.right, a.up, a.down});
            for (const auto &bin : w->bins) {
                offsets.push_back(int(indices.size()));
                for (auto index : bin) indices.push_back(int(index));
            }
            offsets.push_back(int(indices.size()));
            s.warp_anchor_count = int(w->anchors.size());
            s.warp_columns = w->columns; s.warp_rows = w->rows; s.warp_contraction = w->contraction;
            s.warp_anchors = anchors.data(); s.warp_bin_offsets = offsets.data(); s.warp_bin_indices = indices.data();
        }
        char error[512]{};
        context = create(&s, budget, directory.c_str(), error, sizeof(error));
        if (!context) { message = error; return false; }
        return true;
    }
    void sample(SpatialMap &map, const AVFrame *input, AVFrame *output, const std::array<int, 4> &box) {
        if (input->width != input_width || input->height != input_height)
            throw std::runtime_error("Geometry source dimensions changed after planning");
        const double *decode = nullptr;
        const uint32_t *start = nullptr;
        int lut = -1;
        if (auto &v = map.vignetting; v && v->strength != 0 && (v->k1 != 0 || v->k2 != 0 || v->k3 != 0)) {
            v->load(input->color_trc);
            decode = v->decode.data(); start = v->start.data(); lut = v->loaded;
        }
        const uint16_t *source[3];
        uint16_t *destination[3];
        for (int c = 0; c < 3; ++c) {
            source[c] = reinterpret_cast<const uint16_t *>(input->data[c]);
            destination[c] = reinterpret_cast<uint16_t *>(output->data[c]);
        }
        char error[512]{};
        if (map.inverse != uploaded) {
            // A new piece: the kernel receives PtmSpatial by value, so the next launch uses these coefficients.
            if (set_inverse(context, map.inverse.data(), error, sizeof(error))) throw std::runtime_error(error);
            uploaded = map.inverse;
        }
        if (map.shift != uploaded_shift) {
            if (set_shift(context, map.shift.data(), error, sizeof(error))) throw std::runtime_error(error);
            uploaded_shift = map.shift;
        }
        if (process(context, source, input->linesize, box.data(), decode, start, lut, destination, output->linesize, error, sizeof(error)))
            throw std::runtime_error(error);
    }
};

// Integer source edges match pan_zoom.py; the final delivery canvas stays fixed.
struct PanZoom {
    std::array<int, 4> start{}, end{};
    int moving = 1, preview_frame = -1;
    bool smooth = true;
    bool animated = true;
    std::unique_ptr<SpatialMap> spatial;
    std::unique_ptr<SpatialGPU> gpu;
    SwsContext *scaler = nullptr;
    Frame frame;
    ~PanZoom() { sws_freeContext(scaler); }

    static std::array<int, 4> rectangle(const std::string &text, const char *label = "Pan & Zoom") {
        std::array<int, 4> result{};
        size_t offset = 0;
        for (int i = 0; i < 4; ++i) {
            auto comma = text.find(',', offset);
            if ((i < 3) != (comma != std::string::npos))
                throw std::runtime_error(std::string(label) + " rectangles require x,y,width,height");
            result[i] = integer(text.substr(offset, comma == std::string::npos ? comma : comma - offset), i < 2 ? 0 : 2, 32768);
            offset = comma + 1;
        }
        return result;
    }
    void validate(const PtmGeometry &domain) const {
        for (const auto &box : {start, end}) {
            if (box[0] < domain.x || box[1] < domain.y ||
                box[2] > domain.x + domain.cw - box[0] || box[3] > domain.y + domain.ch - box[1])
                throw std::runtime_error("Pan & Zoom rectangle is outside the effective crop or source bounds");
            if (2 * std::abs(int64_t(box[2]) * domain.ch - int64_t(box[3]) * domain.cw) > std::max(domain.cw, domain.ch))
                throw std::runtime_error("Pan & Zoom rectangle must match the canvas aspect ratio to the nearest pixel");
        }
    }
    std::array<int, 4> at(int tick) const {
        double progress = moving <= 1 ? 1.0 : std::clamp(double(tick) / (moving - 1), 0.0, 1.0);
        if (smooth) progress = progress * progress * (3 - 2 * progress);
        auto edge = [&](int first, int last) { return int(std::floor(first + (last - first) * progress + .5)); };
        int x = edge(start[0], end[0]), y = edge(start[1], end[1]);
        return {x, y, edge(start[0] + start[2], end[0] + end[2]) - x,
                      edge(start[1] + start[3], end[1] + end[3]) - y};
    }
    AVFrame *process(AVFrame *input, int tick, int width, int height, const std::array<int, 4> &region) {
        if (input->format != AV_PIX_FMT_GBRP16LE)
            throw std::runtime_error("Pan & Zoom requires planar RGB16 input");
        if (preview_frame >= 0) tick = preview_frame;
        auto box = at(tick);
        if (spatial) spatial->select(tick);
        validate_geometry({spatial ? spatial->width : input->width, spatial ? spatial->height : input->height,
                           box[0], box[1], box[2], box[3], width, height});
        av_frame_unref(frame.p);
        frame.p->format = AV_PIX_FMT_GBRP16LE;
        frame.p->width = spatial && region[2] ? region[2] : width;
        frame.p->height = spatial && region[3] ? region[3] : height;
        check(av_frame_get_buffer(frame.p, 32), "allocate Pan & Zoom frame");
        check(av_frame_copy_props(frame.p, input), "copy Pan & Zoom metadata");
        if (spatial && gpu) {
            gpu->sample(*spatial, input, frame.p, box);
            return frame.p;
        }
        if (spatial) {
            if (spatial->vignetting) spatial->vignetting->apply(input, spatial->threads);
            spatial->sample(input, frame.p, box, width, height, region[0], region[1]);
            return frame.p;
        }
        scaler = sws_getCachedContext(scaler, box[2], box[3], AV_PIX_FMT_GBRP16LE, width, height,
                                     AV_PIX_FMT_GBRP16LE, SWS_LANCZOS, nullptr, nullptr, nullptr);
        if (!scaler) throw std::runtime_error("Cannot allocate Pan & Zoom RGB16 resampler");
        const uint8_t *planes[4]{};
        for (int channel = 0; channel < 3; ++channel)
            planes[channel] = input->data[channel] + box[1] * input->linesize[channel] + box[0] * 2;
        if (sws_scale(scaler, planes, input->linesize, 0, box[3], frame.p->data, frame.p->linesize) != height)
            throw std::runtime_error("Pan & Zoom resampling failed");
        return frame.p;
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
    std::unique_ptr<photos::Sequence> photos;
    animation::Clock animation_clock;
    fs::path temporary, destination;
    int64_t byte_limit = 0;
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
        if (out.byte_limit) {
            const auto offset = ftello(out.file);
            if (offset < 0 || size < 0 || offset > out.byte_limit - size) return AVERROR(EFBIG);
        }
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
    void begin_file(bool preflight) {
        if (preflight) {
            check(avio_open_dyn_buf(&probe_io), "create preflight buffer");
            format->pb = probe_io;
        } else {
            file = std::fopen(temporary.c_str(), "wbx");
            if (!file) throw std::runtime_error("cannot exclusively create temporary output");
            owns = true;
            auto buffer = static_cast<uint8_t *>(av_malloc(65536));
            if (!buffer) throw std::bad_alloc();
            io = avio_alloc_context(buffer, 65536, 1, this, nullptr, write, seek);
            if (!io) { av_free(buffer); throw std::bad_alloc(); }
            format->pb = io;
        }
        format->flags |= AVFMT_FLAG_CUSTOM_IO;
        check(avformat_write_header(format, nullptr), preflight ? "validate container header" : "write container header");
    }
    void finish(bool durable = true) {
        if (photos) return photos->finish();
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
#ifdef SYS_renameat2
            if (::syscall(SYS_renameat2, AT_FDCWD, temporary.c_str(), AT_FDCWD,
                          destination.c_str(), 1 /* RENAME_NOREPLACE */) == 0) {
                owns = false;
                return;
            }
            if (errno != ENOSYS && errno != EINVAL && errno != EOPNOTSUPP)
                throw fs::filesystem_error("publish output", temporary, destination,
                                           std::error_code(errno, std::generic_category()));
#endif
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
        // The high byte, for cache frames and display stills alike: 8-bit sources reach RGB48 as v << 8 here, so
        // this returns them exactly; working/export precision stays 16-bit.
        for (size_t x = 0; x < row.size(); ++x)
            row[x] = source[x * 2];
        check(Output::write(&out, row.data(), row.size()), "write playback frame");
    }
}
// VA-API JPEG decode for reduced previews: the Intel GPU decodes, each worker downloads and area-scales to the
// IDCT-lowres size. Exports never use it: the hardware returns 4:2:0, which would halve a 4:2:2 photo's vertical chroma.
struct HwDecode {
    struct Scaler {
        AVFilterGraph *graph = nullptr;
        AVFilterContext *source = nullptr, *sink = nullptr;
    };
    AVBufferRef *device = nullptr;
    std::array<Scaler, 2> scalers;  // one per decode worker: each decoder owns its own surface pool
    int width, height;
    std::atomic<bool> reported{false};
    HwDecode(const std::string &node, int width, int height) : width(width), height(height) {
        // Opened once per process: the preview worker reuses it for every still and cache window.
        static AVBufferRef *opened = nullptr;
        static std::string opened_node;
        if (!opened || opened_node != node) {
            av_buffer_unref(&opened);
            check(av_hwdevice_ctx_create(&opened, AV_HWDEVICE_TYPE_VAAPI, node.c_str(), nullptr, 0), "open VA-API device");
            opened_node = node;
        }
        device = av_buffer_ref(opened);
        if (!device) throw std::bad_alloc();
    }
    ~HwDecode() {
        for (auto &scaler : scalers) avfilter_graph_free(&scaler.graph);
        av_buffer_unref(&device);
    }
    static AVPixelFormat pick(AVCodecContext *, const AVPixelFormat *formats) {
        for (; *formats != AV_PIX_FMT_NONE; ++formats)
            if (*formats == AV_PIX_FMT_VAAPI) return *formats;
        return AV_PIX_FMT_NONE;  // never a silent full-size software decode; the caller reopens with lowres
    }
    void build(Scaler &scaler, const AVFrame *frame) {
        auto &graph = scaler.graph;
        auto &source = scaler.source;
        auto &sink = scaler.sink;
        graph = avfilter_graph_alloc();
        if (!graph) throw std::bad_alloc();
        graph->nb_threads = 1;
        source = avfilter_graph_alloc_filter(graph, avfilter_get_by_name("buffer"), "source");
        sink = avfilter_graph_alloc_filter(graph, avfilter_get_by_name("buffersink"), "sink");
        AVBufferSrcParameters *parameters = av_buffersrc_parameters_alloc();
        if (!source || !sink || !parameters) { av_free(parameters); throw std::bad_alloc(); }
        parameters->format = AV_PIX_FMT_VAAPI;
        parameters->width = frame->width;
        parameters->height = frame->height;
        parameters->time_base = {1, 1};
        parameters->hw_frames_ctx = frame->hw_frames_ctx;
        parameters->color_space = frame->colorspace;
        parameters->color_range = frame->color_range;
        int result = av_buffersrc_parameters_set(source, parameters);
        av_free(parameters);
        check(result, "describe VA-API frames");
        check(avfilter_init_str(source, nullptr), "create VA-API source");
        check(avfilter_init_str(sink, nullptr), "create VA-API sink");
        // The Intel scaler ignores its quality mode and lands 1.2-3.9 levels from a box reference (an area scale of
        // the downloaded frame: 0.6, closer than the CPU's IDCT lowres at 0.75); the GPU only decodes.
        // 4:2:2 out, as the CPU lowres decode hands over: the serial colour stage then costs the same (8.2 -> 4.1 ms).
        const std::string chain = "hwdownload,format=nv12,scale=w=" + std::to_string(width) + ":h=" +
                                  std::to_string(height) + ":flags=area,format=yuv422p";
        AVFilterInOut *outputs = avfilter_inout_alloc(), *inputs = avfilter_inout_alloc();
        if (outputs && inputs) {
            outputs->name = av_strdup("in");
            outputs->filter_ctx = source;
            inputs->name = av_strdup("out");
            inputs->filter_ctx = sink;
            result = avfilter_graph_parse_ptr(graph, chain.c_str(), &inputs, &outputs, nullptr);
        } else result = AVERROR(ENOMEM);
        avfilter_inout_free(&inputs);
        avfilter_inout_free(&outputs);
        check(result, "build VA-API scaler");
        check(avfilter_graph_config(graph, nullptr), "configure VA-API scaler");
    }
    // Replaces the VA-API frame with a host NV12 frame of width x height, keeping its colour description.
    void download(AVFrame *frame, int slot) {
        const AVColorRange range = frame->color_range;
        const AVColorSpace space = frame->colorspace;
        const AVColorPrimaries primaries = frame->color_primaries;
        const AVColorTransferCharacteristic transfer = frame->color_trc;
        const AVChromaLocation siting = frame->chroma_location;
        const AVRational aspect = frame->sample_aspect_ratio;  // the CPU lowres decode keeps it; scale would round it
        auto &scaler = scalers.at(slot);
        if (!scaler.graph) build(scaler, frame);
        check(av_buffersrc_add_frame(scaler.source, frame), "submit VA-API frame");
        check(av_buffersink_get_frame(scaler.sink, frame), "download VA-API frame");
        if (frame->width != width || frame->height != height)
            throw std::runtime_error("VA-API scaler returned the wrong size");
        frame->color_range = range;
        frame->colorspace = space;
        frame->color_primaries = primaries;
        frame->color_trc = transfer;
        frame->chroma_location = siting;
        frame->sample_aspect_ratio = aspect;
        if (!reported.exchange(true)) std::cerr << "decode_device=vaapi\n";
    }
};
struct Input {
    AVFormatContext *format = nullptr;
    AVCodecContext *decoder = nullptr;
    void open_decoder(const AVCodec *codec, const AVCodecParameters *parameters, uint64_t budget, int threads,
                      int lowres = 0, AVBufferRef *device = nullptr) {
        decoder = avcodec_alloc_context3(codec);
        if (!decoder)
            throw std::bad_alloc();
        check(avcodec_parameters_to_context(decoder, parameters), "initialize decoder");
        decoder->thread_count = stage_threads(threads);
        decoder->max_pixels = (budget - 64 * 1024 * 1024) / 64;
        decoder->err_recognition = AV_EF_CRCCHECK | AV_EF_BITSTREAM | AV_EF_BUFFER;
        decoder->lowres = lowres;
        if (device) {
            decoder->hw_device_ctx = av_buffer_ref(device);
            if (!decoder->hw_device_ctx) throw std::bad_alloc();
            decoder->get_format = HwDecode::pick;
        }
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
    ImageDecoder(const AVCodec *codec, const AVCodecParameters *parameters, uint64_t budget, int lowres,
                 HwDecode *hw = nullptr, int slot = 0) {
        AVBufferRef *device = hw ? hw->device : nullptr;
        input_.open_decoder(codec, parameters, budget, 1, device ? 0 : lowres, device);
        worker_ = std::thread([this, hw, slot] {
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
                    if (hw) hw->download(frame_.p, slot);  // in the worker, so both copies overlap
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
    std::cout << "}";
    delivery::capabilities();
    video_inspect::capabilities();
    photos::capabilities();
    animation::capabilities();
    const bool can_fit = avfilter_get_by_name("scale") && avfilter_get_by_name("setsar");
    std::cout << ",\"custom_scaling\":{\"fit\":" << (can_fit ? "true" : "false")
              << ",\"limit\":" << (can_fit ? "true" : "false")
              << ",\"crop\":" << (can_fit && avfilter_get_by_name("crop") ? "true" : "false")
              << ",\"pad\":" << (can_fit && avfilter_get_by_name("pad") ? "true" : "false") << "}";
    std::cout << ",\"video_conversion\":{\"cpu_only\":true,\"quarter_turns\":"
              << (avfilter_get_by_name("transpose") && avfilter_get_by_name("hflip") &&
                  avfilter_get_by_name("vflip") ? "true" : "false") << "}";
    std::cout << ",\"combined_export\":true,\"preflight\":true,\"icc_sdr\":true,\"still_preview\":"
              << (avcodec_find_encoder_by_name("png") && av_guess_format("image2pipe", nullptr, nullptr) ? "true" : "false")
              << ",\"broadcast_rates\":[\"24000/1001\",\"30000/1001\",\"60000/1001\"],\"mov_timecode\":"
              << (av_guess_format("mov", nullptr, nullptr) && av_find_input_format("mov") ? "true" : "false")
              << ",\"numbered_png_rgb16\":"
              << (avcodec_find_encoder_by_name("png") && av_guess_format("image2pipe", nullptr, nullptr) ? "true" : "false")
              << ",\"output_region_max\":" << output_region_max << ",\"output_region_bytes\":" << output_region_bytes
              << ",\"adaptive_delivery\":true,\"output_region_backend\":\"cpu\",\"stage_thread_limit\":8"
              << ",\"preview_cache\":true,\"decode_scale\":[1,2,4,8],\"exposure_analysis\":true,\"pan_zoom\":true,\"pan_zoom_backend\":\"cpu-rgb16-lanczos\",\"straighten\":true,\"straighten_backend\":\"cpu-rgb16-projective-lanczos\",\"warp\":true,\"warp_max_controls\":256,\"lens_correction\":true,\"lens_models\":[\"poly3\",\"poly5\",\"ptlens\",\"manual-radial\"],\"lens_vignetting\":true,\"lens_tca\":true,\"geometry_max_axis_taps\":256,\"geometry_pieces\":true,\"exposure_channels\":true,\"spots\":true,\"motion_analysis\":true,\"stabilize\":true,\"stabilize_backend\":\"cpu\",\"denoise\":true,\"gpu_memory_policy\":\"cgroup-v2-required\",\"lcms_"
                 "version\":"
              << cmsGetEncodedCMMversion() << "}\n";
}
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
        if (out.encoder->flags & AV_CODEC_FLAG_PASS1)
            throw std::runtime_error("unexpected video packet during VP9 statistics pass");
        if (out.encoder->codec_id == AV_CODEC_ID_RAWVIDEO)
            delivery::check_space(out.file, uint64_t(packet.p->size) + (1u << 20));
        if (out.photos) {
            out.photos->append(packet.p);
            av_packet_unref(packet.p);
            continue;
        }
        if (out.animation_clock.frames)
            out.animation_clock.packet(packet.p, out.encoder->time_base, out.stream->time_base, out.file);
        else
            av_packet_rescale_ts(packet.p, out.encoder->time_base, out.stream->time_base);
        packet.p->stream_index = out.stream->index;
        check(av_interleaved_write_frame(out.format, packet.p), "write encoded packet");
        av_packet_unref(packet.p);
    }
}
#include "video_convert.hpp"

// Read each processing sidecar through one bounded local descriptor. Inline and
// file values then follow precisely the same parser and validation rules.
std::string plan_field(const std::string &key, const std::string &path, size_t limit) {
    struct File {
        int fd;
        ~File() { if (fd >= 0) close(fd); }
    } file{open(path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW)};
    struct stat info{};
    if (file.fd < 0 || fstat(file.fd, &info) || !S_ISREG(info.st_mode) || info.st_size <= 0 ||
        uint64_t(info.st_size) > limit)
        throw std::runtime_error(key + " requires a nonempty regular file of at most " + std::to_string(limit) + " bytes");
    std::string data(size_t(info.st_size) + 1, '\0');
    size_t read_bytes = 0;
    while (read_bytes < data.size()) {
        auto count = read(file.fd, data.data() + read_bytes, data.size() - read_bytes);
        if (count < 0 && errno == EINTR && !interrupt(nullptr)) continue;
        if (count < 0) throw std::runtime_error("cannot read " + key);
        if (!count) break;
        read_bytes += size_t(count);
    }
    if (read_bytes != size_t(info.st_size) || data.find('\0') != read_bytes)
        throw std::runtime_error(key + " changed size or contains a null byte");
    data.resize(read_bytes);
    return data;
}
} // namespace

int render(int argc, char **argv, GPU *retained = nullptr,
           const std::map<std::string, std::string> *configuration = nullptr, Combined *combined = nullptr,
           delivery::Passes *session = nullptr) {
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
        if (args.count("--convert-video")) {
            if (retained || combined || configuration)
                throw std::runtime_error("video conversion requires a separate worker");
            video_convert::run(args, options);
            return 0;
        }
        if (args.count("--inspect-video")) {
            bool verify = args.count("--verify-frames");
            if (retained || combined || configuration || !options.empty() || args.size() != (verify ? 6u : 3u) ||
                !args.count("--memory-mib") || !args.count("--timeout-ms") ||
                (verify && (!args.count("--verify-fps") || !args.count("--full-decode"))))
                throw std::runtime_error("invalid local video inspection request");
            const auto &path = args.at("--inspect-video");
            auto budget = uint64_t(integer(args.at("--memory-mib"), 64, 1048576)) << 20;
            auto timeout = integer(args.at("--timeout-ms"), 1, 3600000);
            int count = verify ? integer(args.at("--verify-frames"), 1, 10000000) : 0;
            auto fps = verify ? rate(args.at("--verify-fps")) : AVRational{};
            bool full = verify && integer(args.at("--full-decode"), 0, 1);
            int threads = stage_threads(2);
            MemoryBudget memory(budget, "cpu");
            std::signal(SIGTERM, stop);
            std::signal(SIGINT, stop);
            av_log_set_level(AV_LOG_QUIET);
            video_inspect::Movie movie(budget, timeout, interrupt);
            movie.open_local(path.c_str());
            if (!verify) movie.require_picture();
            auto report = movie.report(verify ? movie.verify(count, fps, full, threads) : "null");
            movie.unchanged(path.c_str());
            std::cout << report << "\n";
            return 0;
        }
        static const std::map<std::string, size_t> file_fields{
            {"--filter", 1 << 20}, {"--gpu-filter", 1 << 20}, {"--denoise-breaks", 1 << 20},
            {"--replace-frames", Temporal::max_repair_bytes}, {"--shutter", Temporal::max_shutter_bytes},
            {"--geometry-pieces", 120000}, {"--spots", 65536}
        };
        for (const auto &[key, limit] : file_fields) {
            const std::string file_key = key + "-file";
            if (args.count(file_key)) {
                if (args.count(key))
                    throw std::runtime_error(key + " supplied both inline and in a file");
                args[key] = plan_field(file_key, args.at(file_key), limit);
                args.erase(file_key);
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
                pair.first != "--preflight" && pair.first != "--still-preview" && pair.first != "--output-region" &&
                pair.first != "--preview-cache" && pair.first != "--cache-mib" && pair.first != "--preview-indices" &&
                pair.first != "--decode-scale" && pair.first != "--hw-decode" &&
                pair.first != "--pan-start" && pair.first != "--pan-end" && pair.first != "--pan-motion" &&
                pair.first != "--pan-moving" && pair.first != "--pan-frame" &&
                pair.first != "--geometry-inverse" && pair.first != "--geometry-source" &&
                pair.first != "--geometry-border" && pair.first != "--geometry-pieces" &&
                pair.first != "--warp-grid" && pair.first != "--warp-strength" && pair.first != "--warp-points" &&
                pair.first != "--lens-stages" && pair.first != "--lens-vignetting" && pair.first != "--lens-tca" &&
                pair.first != "--comment" && pair.first != "--encoder-input-hashes" && pair.first != "--numbered-png" &&
                pair.first != "--numbered-images" && pair.first != "--animation" &&
                pair.first != "--timecode" && pair.first != "--layout-size" &&
                pair.first != "--custom-sampler" && pair.first != "--output-colour" &&
                pair.first != "--output-range" && pair.first != "--two-pass" &&
                pair.first != "--analyze-luminance" && pair.first != "--exposure-file" && pair.first != "--exposure-start" &&
                pair.first != "--channels-output" && pair.first != "--analyze-motion" &&
                pair.first != "--motion-features" && pair.first != "--motion-template" &&
                pair.first != "--exposure-references" &&
                pair.first != "--stabilize-file" && pair.first != "--stabilize-start" && pair.first != "--stabilize-offset" &&
                pair.first != "--spots" && pair.first != "--denoise-frames" && pair.first != "--denoise-strength" &&
                pair.first != "--denoise-breaks" && pair.first != "--denoise-centre" &&
                pair.first != "--denoise-inner" && pair.first != "--temporal" && pair.first != "--trail-offset" &&
                pair.first != "--replace-frames" && pair.first != "--shutter")
                throw std::runtime_error("unknown argument: " + pair.first);
        auto value = [&](const std::string &key) -> const std::string & {
            auto it = args.find(key);
            if (it == args.end())
                throw std::runtime_error("missing argument: " + key);
            return it->second;
        };
        args.try_emplace("--comment", combined && combined->configuration.count("--comment")
            ? combined->configuration.at("--comment") : "");
        args.try_emplace("--timecode", "");
        args.try_emplace("--output-colour", "source");
        args.try_emplace("--output-range", "auto");
        args.try_emplace("--two-pass", "0");
        const auto comment = value("--comment");
        if (comment.size() > 65536) throw std::runtime_error("render comment exceeds 64 KiB");
        const uint8_t *text = reinterpret_cast<const uint8_t *>(comment.data());
        const uint8_t *end = text + comment.size();
        while (text < end) {
            int32_t codepoint;
            if (av_utf8_decode(&codepoint,&text,end,0) < 0)
                throw std::runtime_error("render comment must be valid UTF-8");
        }
        if (retained) {
            for (const auto &[key, setting] : *configuration)
                if (value(key) != setting) throw std::runtime_error("preview worker configuration changed");
            // Plain still previews too (Pan & Zoom, geometry and Denoise are refused below in worker mode).
            const bool still = args.count("--still-preview") && value("--still-preview") == "1" &&
                               !args.count("--preview-cache") &&
                               integer(value("--frames"), 1, 1) == 1;
            if ((!still && (value("--preview-cache") != "1" || integer(value("--frames"), 1, 24) < 1)) ||
                args.count("--preflight") || args.count("--analyze-luminance"))
                throw std::runtime_error("preview worker accepts only bounded cache windows and still previews");
        }
        bool preflight = args.count("--preflight") && integer(value("--preflight"), 0, 1);
        bool preview = args.count("--still-preview") && integer(value("--still-preview"), 0, 1);
        bool cache = args.count("--preview-cache") && integer(value("--preview-cache"), 0, 1);
        // A still written as one 8-bit display-cache frame: no PNG encode here and no PNG decode in the app.
        const bool display = cache || (preview && value("--encoder") == "ptm-display");
        bool analyze_luma = args.count("--analyze-luminance") && integer(value("--analyze-luminance"), 0, 1);
        bool analyze_motion = args.count("--analyze-motion") && integer(value("--analyze-motion"), 0, 1);
        bool analyze = analyze_luma || analyze_motion;
        const bool numbered_png = args.count("--numbered-png");
        const bool numbered_images = args.count("--numbered-images");
        const int photo_count = numbered_png || numbered_images ?
            integer(value(numbered_png ? "--numbered-png" : "--numbered-images"), 1, 10000000) : 0;
        if (photo_count && (combined || preview || cache || analyze || retained || value("--overwrite") != "0" ||
                            (numbered_png && numbered_images)))
            throw std::runtime_error("numbered photos require a new folder and one photo format");
        const auto *photo = photo_count ? &photos::validate(numbered_png, value("--encoder"), value("--pixel-format"), options) : nullptr;
        const int animation_count = args.count("--animation") ? integer(value("--animation"), 2, 10000000) : 0;
        if (animation_count && (combined || preview || cache || analyze || retained || photo_count ||
                                value("--overwrite") != "0" || !comment.empty()))
            throw std::runtime_error("animation requires a new file, one clip and output ticks");
        delivery::Passes single;
        auto &passes = session ? *session : single;
        int pass_frames = integer(value("--two-pass"), 0, 50000);
        const auto colour = value("--output-colour"), range = value("--output-range");
        if ((pass_frames || colour != "source" || range != "auto") &&
            (preview || cache || analyze || retained || photo_count || animation_count))
            throw std::runtime_error("movie controls require a movie export");
        if (colour != "source" && colour != "tag-srgb" && colour != "tag-bt709" && colour != "convert-bt709")
            throw std::runtime_error("unsupported movie colour transform");
        if (range != "auto" && ((range != "limited" && range != "full") ||
            (value("--encoder") != "libx264" && value("--encoder") != "libx265") ||
            (value("--pixel-format") != "yuv420p" && value("--pixel-format") != "yuv420p10le")))
            throw std::runtime_error("unsupported movie range");
        if (pass_frames && (!session || value("--encoder") != "libvpx-vp9" ||
            std::none_of(options.begin(), options.end(), [](const auto &option) {
                return option.first == "b" && option.second != "0";
            }))) throw std::runtime_error("two passes require VP9 with a target bitrate");
        if (passes.frames && passes.frames != pass_frames) throw std::runtime_error("two-pass frame count changed");
        passes.frames = pass_frames;
        const bool trace_samples = args.count("--encoder-input-hashes") && integer(value("--encoder-input-hashes"), 0, 1);
        if (trace_samples && (combined || preview || cache || preflight || analyze || photo_count || animation_count))
            throw std::runtime_error("encoder input hashes require a separate movie render");
        if (analyze_luma && analyze_motion) throw std::runtime_error("luminance and motion analysis are separate passes");
        const bool feature_pass = args.count("--motion-features");
        const bool reference_pass = feature_pass && value("--motion-features")=="reference";
        std::vector<subject::Box> tracking_areas, tracking_masks;
        if (feature_pass || args.count("--motion-template")) {
            if (!analyze_motion || !feature_pass || bool(args.count("--motion-template"))==reference_pass)
                throw std::runtime_error("Subject tracking requires standalone motion analysis");
            if (reference_pass) {
                integer(value("--frames"),1,1);
            } else {
                const auto &text=value("--motion-features");
                auto bar=text.find('|');
                if (text.size()>256 || bar==std::string::npos)
                    throw std::runtime_error("Invalid tracking areas");
                integer(text.substr(0,bar),0,9999999); // reference row, also included in the analysis key
                tracking_areas.emplace_back(); // existing Stabilize area
                for (size_t pos=bar+1; pos<text.size();) {
                    auto end=text.find(';',pos);
                    if (text[pos]!='+' && text[pos]!='-') throw std::runtime_error("Invalid tracking area");
                    auto &areas=text[pos]=='+' ? tracking_areas : tracking_masks;
                    if (areas.size()>=4) throw std::runtime_error("Choose at most four areas and four exclusions");
                    areas.push_back(PanZoom::rectangle(text.substr(pos+1,end-pos-1),"Stabilize"));
                    pos=end==std::string::npos ? text.size() : end+1;
                }
            }
        }
        if (args.count("--channels-output") && !analyze_luma)
            throw std::runtime_error("channel analysis requires --analyze-luminance");
        std::vector<std::array<int, 4>> references;
        if (args.count("--exposure-references")) {
            const auto &areas = value("--exposure-references");
            if (!analyze_luma || args.count("--channels-output") || areas.size() > 96 ||
                (areas != "primary" && areas.rfind("primary;", 0) != 0))
                throw std::runtime_error("weighted references require standalone luminance analysis");
            references.emplace_back(); // Primary uses the existing crop, including its whole-frame default.
            for (size_t offset = 7; offset < areas.size();) {
                if (references.size() >= 4) throw std::runtime_error("choose up to four Deflicker references");
                size_t next = areas.find(';', offset + 1);
                references.push_back(PanZoom::rectangle(areas.substr(offset + 1, next - offset - 1), "Deflicker"));
                offset = next;
            }
        }
        bool correct = args.count("--exposure-file");
        std::vector<spots::Spot> spot_list;
        if (args.count("--spots")) spot_list = spots::parse(value("--spots"));
        int denoise_frames = 0, denoise_centre = -1;
        double denoise_strength = 0;
        if (args.count("--denoise-frames") || args.count("--denoise-strength") || args.count("--denoise-breaks") ||
            args.count("--denoise-centre")) {
            denoise_frames = integer(value("--denoise-frames"), 3, 7);
            if (!(denoise_frames & 1)) throw std::runtime_error("Denoise uses 3, 5 or 7 frames");
            size_t end = 0;
            const auto &text = value("--denoise-strength");
            try { denoise_strength = std::stod(text, &end); } catch (const std::exception &) { end = 0; }
            if (text.empty() || end != text.size() || !std::isfinite(denoise_strength) || denoise_strength < 0 || denoise_strength > 1)
                throw std::runtime_error("Denoise strength must be between zero and one");
            if (analyze || cache || retained)
                throw std::runtime_error("Denoise requires an export or still-preview pass");
            if (args.count("--denoise-centre") && (!preview || args.count("--denoise-breaks")))
                throw std::runtime_error("Denoise centre is a still-preview option without breaks");
            if (preview && !args.count("--denoise-centre"))
                throw std::runtime_error("Denoise still preview requires --denoise-centre");
        }
        const bool stabilizing = args.count("--stabilize-file") || args.count("--stabilize-start") || args.count("--stabilize-offset");
        if (stabilizing) {
            if (args.count("--stabilize-offset") == bool(args.count("--stabilize-file")) ||
                args.count("--stabilize-file") != args.count("--stabilize-start"))
                throw std::runtime_error("Stabilize requires --stabilize-file with --stabilize-start, or --stabilize-offset");
            if (args.count("--stabilize-offset") && !preview)
                throw std::runtime_error("Stabilize offset is a still-preview option");
            if (!args.count("--geometry-inverse"))
                throw std::runtime_error("Stabilize requires --geometry-inverse and --geometry-source");
            if (value("--backend") == "hip")
                throw std::runtime_error("Stabilize runs on the CPU or CUDA; use --backend cpu, cuda or auto");
        }
        std::unique_ptr<PanZoom> motion;
        bool animated = args.count("--pan-start") || args.count("--pan-end") || args.count("--pan-motion") ||
                        args.count("--pan-moving") || args.count("--pan-frame");
        bool warping = args.count("--warp-grid") || args.count("--warp-strength") || args.count("--warp-points");
        bool lensing=args.count("--lens-stages");
        if (!lensing && (args.count("--lens-vignetting") || args.count("--lens-tca")))
            throw std::runtime_error("Lens vignetting and colour fringing correction require --lens-stages");
        if (animated || warping || lensing || args.count("--geometry-inverse") || args.count("--geometry-source") || args.count("--geometry-border")) {
            const bool geometric = warping || lensing || args.count("--geometry-inverse") || args.count("--geometry-source") || args.count("--geometry-border");
            const auto &requested = value("--backend");
            if (analyze || retained || (cache && !geometric) ||
                (requested != "cpu" && requested != "auto" && !(geometric && requested == "cuda")))
                throw std::runtime_error("Pan & Zoom requires CPU export or still-preview processing; geometry also accepts CUDA");
            // Cache windows are source frames: animation progress is an output tick no window knows.
            if (cache && animated)
                throw std::runtime_error("Pan & Zoom animation is not available in playback cache windows");
            motion = std::make_unique<PanZoom>();
            motion->animated = animated;
            if (animated) {
                motion->start = PanZoom::rectangle(value("--pan-start"));
                motion->end = PanZoom::rectangle(value("--pan-end"));
                motion->moving = integer(value("--pan-moving"), 1, 10000000);
                auto easing = value("--pan-motion");
                if (easing != "linear" && easing != "ease_in_out")
                    throw std::runtime_error("Unknown Pan & Zoom motion");
                motion->smooth = easing == "ease_in_out";
            }
            if (warping || lensing || args.count("--geometry-inverse") || args.count("--geometry-source") || args.count("--geometry-border"))
                motion->spatial = std::make_unique<SpatialMap>(value("--geometry-inverse"), value("--geometry-source"), value("--geometry-border"),
                    integer(value("--crop-x"),0,32768),integer(value("--crop-y"),0,32768),
                    integer(value("--crop-width"),0,32768),integer(value("--crop-height"),0,32768));
            if (args.count("--geometry-pieces")) {
                if (!motion->spatial) throw std::runtime_error("Geometry pieces require --geometry-inverse");
                motion->spatial->schedule(value("--geometry-pieces"));
            }
            if (stabilizing) {
                motion->spatial->stabilized = true;
                if (args.count("--stabilize-offset")) {
                    const auto &offset=value("--stabilize-offset");
                    if (std::count(offset.begin(),offset.end(),',')==8) {
                        motion->spatial->tracked=motion->spatial->parse(offset);
                        subject::validate(motion->spatial->tracked,motion->spatial->width,motion->spatial->height);
                        motion->spatial->subject_tracking=true;
                    } else {
                        auto shift = WarpMap::numbers(offset, 2);
                        if (std::abs(shift[0]) > 32768 || std::abs(shift[1]) > 32768)
                            throw std::runtime_error("Stabilize offset exceeds the source bounds");
                        motion->spatial->shift = {shift[0], shift[1]};
                    }
                }
            }
            if (warping)
                motion->spatial->warp = std::make_unique<WarpMap>(motion->spatial->crop_width, motion->spatial->crop_height,
                    value("--warp-grid"), value("--warp-strength"), value("--warp-points"));
            if (lensing) {
                motion->spatial->lens=std::make_unique<LensMap>(value("--lens-stages"));
                motion->spatial->clamp_border=false;
                if (args.count("--lens-vignetting"))
                    motion->spatial->vignetting=std::make_unique<LensVignetting>(value("--lens-vignetting"),
                        motion->spatial->width, motion->spatial->height);
                if (args.count("--lens-tca"))
                    motion->spatial->tca=std::make_unique<LensTCA>(value("--lens-tca"), motion->spatial->width, motion->spatial->height);
            }
            if (args.count("--pan-frame")) {
                if (!preview) throw std::runtime_error("Pan & Zoom frame selection requires still-preview mode");
                motion->preview_frame = integer(value("--pan-frame"), 0, 9999999);
            }
        }
        if (combined) {
            if (preview || cache || analyze || retained)
                throw std::runtime_error("combined output accepts export clips only");
            for (const std::string key : {"--backend", "--memory-mib", "--vram-mib", "--gpu-dir", "--output",
                "--temporary", "--overwrite", "--encoder", "--pixel-format", "--output-fps", "--comment",
                "--timecode", "--output-colour", "--output-range", "--two-pass"}) {
                auto [it, inserted] = combined->configuration.emplace(key, value(key));
                if (!inserted && it->second != value(key))
                    throw std::runtime_error("combined export configuration changed: " + key);
            }
            if (combined->output.encoder && combined->options != options)
                throw std::runtime_error("combined encoder options must match");
            combined->options = options;
        }
        const int decode_scale = args.count("--decode-scale") ? integer(value("--decode-scale"), 1, 8) : 1;
        std::array<int, 4> output_region{};
        const bool inspect_output = args.count("--output-region");
        if (inspect_output) {
            if (!preview || retained || display || analyze || preflight || decode_scale != 1 ||
                value("--backend") != "cpu" || value("--encoder") != "png" || value("--pixel-format") != "rgb48be")
                throw std::runtime_error("output region requires standalone full-decode CPU RGB48 PNG still preview");
            output_region = PanZoom::rectangle(value("--output-region"), "Output region");
            if (output_region[2] > output_region_max || output_region[3] > output_region_max)
                throw std::runtime_error("output region cannot exceed " + std::to_string(output_region_max) + " pixels per side");
        }
        const bool custom_sampler = args.count("--custom-sampler") && integer(value("--custom-sampler"), 1, 1);
        if (custom_sampler && (analyze || (!motion && value("--backend") != "cpu")))
            throw std::runtime_error("custom resampling requires CPU processing");
        const bool layout = args.count("--layout-size") || custom_sampler;
        std::array<int, 4> canvas_size{};
        if (args.count("--layout-size")) {
            canvas_size = PanZoom::rectangle("0,0," + value("--layout-size"), "Canvas");
            if (canvas_size[2] % 2 || canvas_size[3] % 2 || analyze || (!motion && value("--backend") != "cpu"))
                throw std::runtime_error("layout requires an even canvas and CPU framing");
        }
        // A final pad or centre crop changes the pixel origin. Inspect the
        // rectangle after that operation, in the same coordinates as export.
        const bool spatial_tile = inspect_output && motion && motion->spatial && !layout;
        if (args.count("--decode-scale") && (decode_scale & (decode_scale - 1)))
            throw std::runtime_error("decode scale must be 1, 2, 4 or 8");
        if (args.count("--decode-scale") && !preview && !cache)
            throw std::runtime_error("decode scale requires still-preview or playback cache mode");
        if (args.count("--hw-decode") && decode_scale < 2)
            throw std::runtime_error("hardware decode requires a decode scale of 2, 4 or 8");
        // Crop, Pan & Zoom and geometry are expressed in full-source pixels; only the geometry sampler maps them
        // onto a reduced decode (pass an identity --geometry-inverse for a plain crop).
        if (decode_scale > 1 && !(motion && motion->spatial) &&
            (motion || value("--crop-x") != "0" || value("--crop-y") != "0" ||
             value("--crop-width") != "0" || value("--crop-height") != "0"))
            throw std::runtime_error("decode scale with a crop or Pan & Zoom requires --geometry-inverse");
        if (correct != bool(args.count("--exposure-start")))
            throw std::runtime_error("exposure file and start must be supplied together");
        if (analyze && (preview || cache || preflight || correct || value("--backend") != "cpu"))
            throw std::runtime_error("luminance and motion analysis require a standalone CPU source pass");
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
        Temporal temporal;
        int inner = denoise_frames;
        if (args.count("--temporal")) temporal.parse(value("--temporal"), denoise_frames);
        if (args.count("--replace-frames")) temporal.replace(value("--replace-frames"), frames);
        if (args.count("--denoise-inner")) {
            inner = integer(value("--denoise-inner"), 3, denoise_frames);
            if (!(inner & 1)) throw std::runtime_error("Denoise requires an odd window");
        }
        if (args.count("--shutter")) temporal.shutter = value("--shutter");
        if ((temporal.active() && !denoise_frames) || (args.count("--denoise-inner") && !temporal.active()))
            throw std::runtime_error("Temporal effects need a bounded decode window");
        if (args.count("--trail-offset")) {
            if (!preview || !temporal.period) throw std::runtime_error("Trail offset requires a still preview");
            temporal.offset = integer(value("--trail-offset"), 0, temporal.period-1);
        }
        const int max_window = denoise_frames + temporal.period + (temporal.repairs.empty() ? 0 : 2);
        if (args.count("--denoise-centre"))
            denoise_centre = integer(value("--denoise-centre"), 0, max_window - 1);
        if (denoise_centre >= frames || (denoise_centre >= 0 && frames > max_window))
            throw std::runtime_error("Denoise centre must lie inside a preview window bounded by its filters, repairs and trail history");
        if (preview && ((denoise_centre < 0 && frames != 1) || (value("--backend") != "cpu" && value("--backend") != "cuda" && value("--backend") != "hip") || (value("--encoder") != "png" && value("--encoder") != "ptm-display") ||
                        value("--pixel-format") != "rgb48be"))
            throw std::runtime_error("still preview requires one frame, an explicit backend and 16-bit RGB PNG or display output");
        integer(value("--start"), 0, 2147483647);
        auto input_fps = rate(value("--input-fps")), output_fps = rate(value("--output-fps"));
        const auto &timecode = value("--timecode");
        if (!timecode.empty()) {
            if (photo_count || preview || cache || analyze || fs::path(value("--output")).extension() != ".mov")
                throw std::runtime_error("timecode is supported for MOV exports only");
            validate_timecode(timecode, output_fps);
        }
        AVRational input_tb = av_inv_q(input_fps);
        if (std::getenv("TIMELAPSE_THREADS"))
            std::cerr << "stage_thread_limit=" << stage_threads(8) << "\n";
        uint64_t budget = uint64_t(integer(value("--memory-mib"), 64, 1048576)) * 1024 * 1024;
        av_max_alloc(size_t(std::min<uint64_t>(budget, SIZE_MAX)));
        uint64_t gpu_budget = uint64_t(integer(value("--vram-mib"), 1, 1048576)) * 1024 * 1024;
        std::string backend = value("--backend");
        // Geometry may run on the optional CUDA spatial module; every other stage of a motion job stays CPU.
        const std::string spatial_request = motion && motion->spatial && backend != "cpu" ? backend : "cpu";
        if (motion) backend = "cpu";
        if (backend != "cpu" && backend != "auto" && backend != "cuda" && backend != "hip")
            throw std::runtime_error("unknown processing backend");
        const bool hardware_encoder = value("--encoder") == "h264_nvenc" || value("--encoder") == "hevc_nvenc";
        const auto memory_backend = hardware_encoder || spatial_request != "cpu" ? "cuda" : backend;
        if (memory_backend != "cpu")
            require_gpu_memory_cgroup(budget);
        std::unique_ptr<MemoryBudget> memory;
        if (!retained && !combined) memory = std::make_unique<MemoryBudget>(budget, memory_backend);
        exposure::Curve exposure_curve;
        if (correct)
            exposure_curve.open(value("--exposure-file"), integer(value("--exposure-start"), 0, 10000000), frames);
        subject::Curve stabilize_curve;
        if (args.count("--stabilize-file")) {
            stabilize_curve.open(value("--stabilize-file"), integer(value("--stabilize-start"), 0, 10000000),
                                 frames,motion->spatial->width,motion->spatial->height);
            motion->spatial->subject_tracking=stabilize_curve.advanced();
        }
        if (stabilizing && motion->spatial->subject_tracking && spatial_request!="cpu")
            throw std::runtime_error("Subject tracking requires the CPU spatial sampler");
        std::vector<int> denoise_breaks;
        if (args.count("--denoise-breaks")) denoise_breaks = denoise::breaks(value("--denoise-breaks"), frames);
        temporal.validate(frames, denoise_breaks);
        Output channels;
        if (args.count("--channels-output")) {
            channels.destination = fs::absolute(value("--channels-output")).lexically_normal();
            channels.temporary = fs::absolute(value("--temporary")).lexically_normal();
            channels.temporary += ".rgb";
            channels.overwrite = integer(value("--overwrite"), 0, 1) != 0;
            if (channels.destination.parent_path() != fs::absolute(value("--output")).lexically_normal().parent_path() ||
                channels.destination == fs::absolute(value("--output")).lexically_normal() || fs::is_directory(channels.destination))
                throw std::runtime_error("channel analysis must be a separate file beside the luminance analysis");
            if (!channels.overwrite && fs::exists(channels.destination)) throw std::runtime_error("channel output exists");
        }
#ifdef PTM_SANITIZED
        std::cerr << "memory_enforcement=rss-watchdog-only-sanitizer\n";
#else
        std::cerr << "memory_enforcement=" << (memory_backend == "cpu" ? "address-space" : "data-segment")
                  << "+rss-watchdog budget=" << budget << "\n";
#endif
        // Display output has no encoder; PNG stands in so the RGB48 format checks below still apply.
        const AVCodec *codec = avcodec_find_encoder_by_name(display ? "png" : value("--encoder").c_str());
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
        if (inspect_output) out.byte_limit = output_region_bytes;
        out.destination = fs::absolute(value("--output")).lexically_normal();
        out.temporary = fs::absolute(value("--temporary")).lexically_normal();
        const auto *animated_output = animation_count ? &animation::validate(value("--encoder"), value("--pixel-format"),
                                                                           out.destination, options, output_fps) : nullptr;
        if (animated_output) {
            out.animation_clock.frames = animation_count;
            // The RIFF size stored in a WebP header has only 32 bits.
            if (animated_output->id == "animated-webp") out.byte_limit = UINT32_MAX;
        } else if (!preview && !cache && !analyze && !photo_count) {
            delivery::validate(value("--encoder"), value("--pixel-format"), out.destination, options);
        } else if (!photo_count && !options.empty() && (options.size() != 1 || options.front().first != "compression_level" ||
                                        options.front().second.size() != 1 ||
                                        options.front().second.find_first_not_of("0123456789") != std::string::npos)) {
            throw std::runtime_error("unsupported preview encoder option");
        }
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
        if (preview && denoise_centre < 0)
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
        // Denoise keeps its window, one output and one conversion frame; motion keeps its transforms.
        uint64_t retained_bytes = denoise_frames ? (uint64_t(denoise_frames) + 2) * parameters->width * parameters->height * 6 : 0;
        if (temporal.active()) retained_bytes += 1024 * 1024;
        // A pending replacement can need both the preceding original and the following photo.
        if (!temporal.repairs.empty()) retained_bytes += uint64_t(parameters->width) * parameters->height * 12;
        if (temporal.period) retained_bytes += uint64_t(parameters->width) * parameters->height * 6;
        if (analyze_motion) retained_bytes += feature_pass ? subject::bytes() : motion::bytes(parameters->width, parameters->height);
        int denoise_threads = 1;
        {
            const uint64_t base = uint64_t(parameters->width) * parameters->height * 64 + 64 * 1024 * 1024 + retained_bytes;
            if (base > budget) throw std::runtime_error("Denoise window or motion analysis exceeds the configured working-memory budget");
            const int maximum = denoise_frames ? stage_threads(std::clamp(std::thread::hardware_concurrency(), 1u, 8u)) : 1;
            while (denoise_threads < maximum && base + uint64_t(denoise_threads) * 8 * 1024 * 1024 <= budget)
                ++denoise_threads;
            if (denoise_frames) retained_bytes += uint64_t(denoise_threads - 1) * 8 * 1024 * 1024;
            if (denoise_frames) std::cerr << "denoise_threads=" << denoise_threads << "\n";
        }
        auto input_description = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(parameters->format));
        bool parallel_decode = (cache || analyze) && selected_frames > 1 && stage_threads(2) == 2 &&
                                decoder->id == AV_CODEC_ID_MJPEG &&
                                input_description && input_description->comp[0].depth == 8;
        // MJPEG IDCT scaling; other codecs decode at full size and rely on the scale filter.
        const int lowres = decoder->id == AV_CODEC_ID_MJPEG
            ? std::min(av_log2(unsigned(decode_scale)), int(decoder->max_lowres)) : 0;
        const int full_width = parameters->width, full_height = parameters->height;
        std::unique_ptr<HwDecode> hw;
        if (args.count("--hw-decode")) {
            std::string reason;
            const AVCodecHWConfig *config = nullptr;
            for (int i = 0; decoder->id == AV_CODEC_ID_MJPEG && (config = avcodec_get_hw_config(decoder, i)); ++i)
                if (config->device_type == AV_HWDEVICE_TYPE_VAAPI &&
                    config->methods & AV_CODEC_HW_CONFIG_METHOD_HW_DEVICE_CTX) break;
            if (!config) reason = "no VA-API JPEG decoder in this build";
            else try {
                hw = std::make_unique<HwDecode>(value("--hw-decode"), AV_CEIL_RSHIFT(full_width, lowres),
                                                AV_CEIL_RSHIFT(full_height, lowres));
            } catch (const std::exception &error) { reason = error.what(); }
            if (!hw) std::cerr << "decode_device=cpu reason=" << reason << "\n";
        }
        // The hardware decodes at full size and scales on the GPU; lowres stays the size contract.
        auto open_sequential = [&] { in.open_decoder(decoder, parameters, budget, hw ? 1 : 2, hw ? 0 : lowres,
                                                     hw ? hw->device : nullptr); };
        if (!parallel_decode)
            open_sequential();
        if (args.count("--decode-scale"))
            std::cerr << "decode_lowres=" << lowres << "\n";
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
        Frame decoded, filtered, converted, gpu_frame, exposure_frame, motion_input;
        Graph cpu, pre, post, exposure_graph;
        std::unique_ptr<exposure::Pixels> exposure_pixels;
        if (analyze_luma || correct) exposure_pixels = std::make_unique<exposure::Pixels>();
        // Spots, exposure gains, Denoise and analysis share one RGB48 source frame.
        const bool rgb_stage = analyze || correct || !spot_list.empty() || denoise_frames;
        std::unique_ptr<motion::Analyzer> motion_analyzer;
        std::unique_ptr<subject::Tracker> subject_tracker;
        ManagedColor color;
        int source_format = -1, source_width = 0, source_height = 0;
        GPU local_gpu;
        GPU &gpu = retained ? *retained : local_gpu;
        Pool pool;
        Graph *active = nullptr;
        PtmGeometry geometry{};
        bool initialized = false;
        bool linearize = false;
        int input_count = 0, output_count = 0, last_output_input = -1;
        int motion_count = 0;
        int sample_width = 0, sample_height = 0;
        AVRational motion_aspect{1, 1};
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
                // prepare() already checks each photo. Retime and end holds can
                // emit many more ticks from that photo, including during flush.
                if (last_output_input == input_count) {
                    delivery_yield::checkpoint();
                    if (interrupt(nullptr))
                        throw std::runtime_error("cancelled");
                }
                last_output_input = input_count;
                if (inspect_output && output_count)
                    throw std::runtime_error("output inspection must produce one region");
                if (inspect_output && !spatial_tile)
                    extract_output_region(filtered.p, output_region);
                if (display) {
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
                if (trace_samples && output_count < delivery::hash_limit)
                    delivery::trace_samples(filtered.p);
                if (passes.frames && (combined ? combined->frames : 0) + output_count >= passes.frames)
                    throw std::runtime_error("two-pass output exceeds the planned duration");
                if (colour != "source") {
                    filtered.p->color_primaries = out.encoder->color_primaries;
                    filtered.p->color_trc = out.encoder->color_trc;
                }
                if (photo_count || animation_count) {
                    if (filtered.p->format != pixel_format || output_count >= photo_count + animation_count)
                        throw std::runtime_error("unexpected photo format or output count");
                    if (linearize) photos::linearize(filtered.p, interrupt);
                    if (photo && photo->id == "jpeg") filtered.p->quality = out.encoder->global_quality;
                    // Keep the processed colour declaration. Strip the camera profile,
                    // orientation, location and other metadata from the derivative.
                    while (filtered.p->nb_side_data)
                        av_frame_remove_side_data(filtered.p, filtered.p->side_data[0]->type);
                    av_dict_free(&filtered.p->metadata);
                    filtered.p->color_primaries = out.encoder->color_primaries;
                    filtered.p->color_trc = out.encoder->color_trc;
                    if (photo && photo->id == "tiff") out.photos->remember_tiff(filtered.p);
                }
                check(avcodec_send_frame(out.encoder, filtered.p), "send encoder frame");
                av_frame_unref(filtered.p);
                packets();
                if (++output_count > 10000000)
                    throw std::runtime_error("output frame limit exceeded");
            }
        };
        auto drain_motion = [&]() {
            for (;;) {
                if (interrupt(nullptr)) throw std::runtime_error("cancelled");
                int result = av_buffersink_get_frame(cpu.sink, motion_input.p);
                if (result == AVERROR(EAGAIN) || result == AVERROR_EOF) break;
                check(result, "receive timed Pan & Zoom frame");
                if (motion_count >= 10000000) throw std::runtime_error("Pan & Zoom output frame limit exceeded");
                if (args.count("--stabilize-file")) {
                    auto tag = av_dict_get(motion_input.p->metadata, "ptm_decode_index", nullptr, 0);
                    if (!tag) throw std::runtime_error("Stabilize lost the frame's decode index");
                    const int decoded_index = integer(tag->value, 0, frames - 1);
                    // Selected cache frames are numbered in decode order; the offsets are per source frame.
                    uint32_t row=uint32_t(preview_indices.empty() ? decoded_index : preview_indices.at(decoded_index));
                    if (stabilize_curve.advanced()) motion->spatial->tracked=stabilize_curve.read(row);
                    else {
                        auto shift=stabilize_curve.translation.read(row);
                        motion->spatial->shift = {shift[0], shift[1]};
                    }
                }
                AVFrame *sampled = motion->process(motion_input.p, motion_count, sample_width, sample_height,
                                                  spatial_tile ? output_region : std::array<int, 4>{});
                sampled->pts = motion_count;
                sampled->sample_aspect_ratio = motion_aspect;
                check(av_buffersrc_add_frame_flags(post.source, sampled, AV_BUFFERSRC_FLAG_KEEP_REF),
                      "submit Pan & Zoom frame");
                av_frame_unref(motion_input.p);
                ++motion_count;
                drain();
            }
        };
        struct PreparedFrame {
            Frame frame;
            int depth;
            bool managed;
            std::unique_ptr<std::array<uint16_t, 65536>> lookup;
        };
        // The GPU applies one shared LUT after any CPU stage; per-channel curves, Denoise (which must follow
        // the gains) and geometry jobs (which never open the GPU context) apply exposure on the CPU.
        const bool gpu_exposure = correct && !motion && !denoise_frames && exposure_curve.channels() == 1 &&
                                  (value("--backend") == "cuda" || value("--backend") == "hip");
        auto prepare = [&](int index) {
            delivery_yield::checkpoint();
            if (cancelled || memory_exceeded.load())
                throw std::runtime_error("cancelled");
            if (decoded.p->flags & AV_FRAME_FLAG_CORRUPT)
                throw std::runtime_error("corrupt source frame");
            if (hw && decoded.p->format == AV_PIX_FMT_VAAPI)  // sequential path; HwDecode::pick refuses software
                hw->download(decoded.p, 0);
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
            // Travels through colour management, retime and format filters to the geometry stage.
            check(av_dict_set_int(&decoded.p->metadata, "ptm_decode_index", index, 0), "tag decode index");
            // Saved crops use the stored raster; do not forward an unapplied display rotation.
            av_frame_remove_side_data(decoded.p, AV_FRAME_DATA_DISPLAYMATRIX);
            AVFrame *working = color.apply(decoded.p, stage_threads(2));
            // Record colour management before the deflicker frame replaces the working pointer.
            const bool managed = working != decoded.p;
            if ((photo_count || animation_count) && !managed)
                color.verify_opaque(decoded.p, "Numbered photos require opaque source images");
            auto ready = std::make_unique<PreparedFrame>();
            if (rgb_stage) {
                if (exposure_pixels) exposure::validate_color(working);
                else if (description->flags & AV_PIX_FMT_FLAG_ALPHA)
                    throw std::runtime_error("Spots, Denoise and motion analysis do not yet support alpha images");
                if (!exposure_graph.graph)
                    exposure_graph.init(working, input_tb, input_fps, "format=rgb48be");
                check(av_buffersrc_add_frame_flags(exposure_graph.source, working, AV_BUFFERSRC_FLAG_KEEP_REF),
                      "convert deflicker input");
                check(av_buffersink_get_frame(exposure_graph.sink, exposure_frame.p), "receive deflicker input");
                working = exposure_frame.p;
                if (preflight && temporal.active())
                    LinearTransfer::linear(working->color_trc, .5);
                if (!spot_list.empty())
                    spots::heal(working, spot_list, double(working->width) / full_width, double(working->height) / full_height);
                if (correct) {
                    int source_index = preview_indices.empty() ? index : preview_indices.at(index);
                    auto stops = exposure_curve.read(source_index);
                    if (gpu_exposure) {
                        ready->lookup = std::make_unique<std::array<uint16_t, 65536>>();
                        exposure_pixels->lookup(*ready->lookup, stops[0], working->color_trc == AVCOL_TRC_LINEAR);
                    } else exposure_pixels->apply(working, stops);
                }
            }
            ready->depth = description->comp[0].depth;
            ready->managed = managed;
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
                    if (analyze_motion && !feature_pass)
                        motion_analyzer = std::make_unique<motion::Analyzer>(geometry.cw, geometry.ch);
                    auto create = [&](Output &file, const char *magic, uint32_t stride) {
                        file.file = std::fopen(file.temporary.c_str(), "wbx");
                        if (!file.file) throw std::runtime_error("cannot exclusively create analysis output");
                        file.owns = true;
                        std::array<uint8_t, 16> header{};
                        std::memcpy(header.data(), magic, 8);
                        exposure::put32(header.data()+8, frames); exposure::put32(header.data()+12, stride);
                        check(Output::write(&file, header.data(), header.size()), "write analysis header");
                    };
                    if (reference_pass) {
                        create(out,"PTMGRID1",subject::Raster(geometry.sw,geometry.sh).size());
                    } else if (feature_pass) {
                        tracking_areas.front()={geometry.x,geometry.y,geometry.cw,geometry.ch};
                        subject_tracker=std::make_unique<subject::Tracker>(geometry.sw,geometry.sh,
                            value("--motion-template"),tracking_areas,tracking_masks);
                        create(out,"PTMFEAT1",subject::stride);
                    } else if (!references.empty()) {
                        references.front() = {geometry.x, geometry.y, geometry.cw, geometry.ch};
                        create(out, "PTMREFS1", uint32_t(references.size()) * exposure::Reference::stride);
                    } else create(out, analyze_motion ? "PTMMOTN1" : "PTMLUMA1", analyze_motion ? 24 : 16);
                    if (channels.destination != fs::path()) create(channels, "PTMRGB01", 32);
                    initialized = true;
                }
                if (reference_pass) {
                    auto grid=subject::Raster(geometry.sw,geometry.sh).reduce(working);
                    check(Output::write(&out,grid.data(),int(grid.size())), "write motion reference");
                } else if (feature_pass) {
                    auto matches=subject_tracker->measure(working);
                    check(Output::write(&out,matches.data(),matches.size()), "write motion feature matches");
                } else if (analyze_motion) {
                    auto shift = motion_analyzer->add(working, geometry.x, geometry.y, geometry.cw, geometry.ch);
                    uint8_t bytes[24];
                    for (int i = 0; i < 3; ++i) exposure::put_double(bytes + 8 * i, shift[i]);
                    check(Output::write(&out, bytes, sizeof(bytes)), "write motion measurement");
                } else if (!references.empty()) {
                    for (const auto &box : references) {
                        exposure::Reference detail;
                        auto measurement = exposure_pixels->measure(working, box[0], box[1], box[2], box[3], &detail);
                        auto bytes = detail.record(measurement);
                        check(Output::write(&out, bytes.data(), bytes.size()), "write Deflicker reference");
                    }
                } else {
                    auto measurement = exposure_pixels->measure(working, geometry.x, geometry.y, geometry.cw, geometry.ch);
                    uint8_t bytes[32];
                    exposure::put_double(bytes, measurement[0]); exposure::put_double(bytes+8, measurement[1]);
                    check(Output::write(&out, bytes, 16), "write luminance measurement");
                    if (channels.file) {
                        for (int c = 0; c < 3; ++c) exposure::put_double(bytes + 8 * c, measurement[2 + c]);
                        exposure::put_double(bytes + 24, measurement[1]);
                        check(Output::write(&channels, bytes, 32), "write channel measurement");
                    }
                }
                ++input_count; ++output_count;
                std::cout << "frame=" << (combined ? combined->inputs + input_count : input_count) << "\n" << std::flush;
                return;
            }
            bool alpha = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(working->format))->flags &
                         AV_PIX_FMT_FLAG_ALPHA;
            if (colour == "convert-bt709" && (working->color_primaries != AVCOL_PRI_BT709 ||
                working->color_trc != AVCOL_TRC_IEC61966_2_1))
                throw std::runtime_error("Rec. 709 conversion requires sRGB or a supported embedded ICC profile");
            auto primaries = colour == "source" ? working->color_primaries : AVCOL_PRI_BT709;
            auto transfer = colour == "source" ? working->color_trc :
                (colour == "tag-srgb" ? AVCOL_TRC_IEC61966_2_1 : AVCOL_TRC_BT709);
            if (!initialized) {
                const auto space_for = [&](bool rgb_path) {
                    if (photo && photo->id == "jpeg") return AVCOL_SPC_SMPTE170M;
                    // Keep direct JPEG YCbCr. After an sRGB correction specify the new RGB-to-YUV matrix.
                    const bool srgb = working->color_primaries == AVCOL_PRI_BT709 &&
                                      working->color_trc == AVCOL_TRC_IEC61966_2_1;
                    if (!ready.managed && colour != "convert-bt709" && range == "auto" && !(srgb && rgb_path))
                        return AVCOL_SPC_UNSPECIFIED;
                    return av_pix_fmt_desc_get(pixel_format)->flags & AV_PIX_FMT_FLAG_RGB
                               ? AVCOL_SPC_RGB : AVCOL_SPC_BT709;
                };
                const auto source_flags = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(working->format))->flags;
                const auto output_space = space_for(motion || (source_flags & AV_PIX_FMT_FLAG_RGB) ||
                                                    value("--filter").find("format=gbrp16le,") != std::string::npos);
                // Geometry plans in full-source pixels; its sampler reads a reduced decode directly.
                const bool full_plan = motion && motion->spatial && lowres;
                geometry = {full_plan ? full_width : working->width,
                            full_plan ? full_height : working->height,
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
                if (motion) {
                    if (!motion->animated) motion->start = motion->end = {geometry.x, geometry.y, geometry.cw, geometry.ch};
                    if (motion->spatial && (motion->spatial->width != geometry.sw || motion->spatial->height != geometry.sh))
                        throw std::runtime_error("Geometry source dimensions changed after planning");
                    motion->validate(geometry);
                }
                cpu.init(working, input_tb, input_fps, value("--filter"), motion ? nullptr : codec,
                         motion ? AVCOL_SPC_RGB : output_space,
                         cache && correct ? std::clamp(std::thread::hardware_concurrency(), 2u, 6u) : 2);
                geometry.dw = av_buffersink_get_w(cpu.sink);
                geometry.dh = av_buffersink_get_h(cpu.sink);
                if (motion) {
                    // Resolve delivery dimensions on the fixed canvas, then combine both scales in one RGB16 pass.
                    Frame canvas;
                    check(av_frame_copy_props(canvas.p, working), "copy Pan & Zoom canvas metadata");
                    canvas.p->format = AV_PIX_FMT_GBRP16LE;
                    canvas.p->width = geometry.cw; canvas.p->height = geometry.ch;
                    canvas.p->colorspace = AVCOL_SPC_RGB;
                    canvas.p->color_range = AVCOL_RANGE_JPEG;
                    if (layout) {
                        // Sample once in edited canvas coordinates, then crop
                        // or pad. Stretching a motion box to the final size here
                        // would bypass the requested aspect policy entirely.
                        sample_width = geometry.cw;
                        sample_height = geometry.ch;
                        canvas.p->sample_aspect_ratio = motion_aspect;
                        post.init(canvas.p, av_inv_q(output_fps), output_fps, value("--gpu-filter"), codec, output_space);
                        geometry.dw = av_buffersink_get_w(post.sink);
                        geometry.dh = av_buffersink_get_h(post.sink);
                    } else {
                        Graph sizing;
                        sizing.init(canvas.p, av_inv_q(output_fps), output_fps, value("--gpu-filter"), codec, output_space);
                        sample_width = geometry.dw = av_buffersink_get_w(sizing.sink);
                        sample_height = geometry.dh = av_buffersink_get_h(sizing.sink);
                        motion_aspect = av_buffersink_get_sample_aspect_ratio(sizing.sink);
                        canvas.p->width = spatial_tile ? output_region[2] : geometry.dw;
                        canvas.p->height = spatial_tile ? output_region[3] : geometry.dh;
                        canvas.p->sample_aspect_ratio = motion_aspect;
                        post.init(canvas.p, av_inv_q(output_fps), output_fps,
                                  "format=" + value("--pixel-format"), codec, output_space);
                    }
                }
                validate_geometry(geometry);
                if (args.count("--layout-size") && !cache && (!preview || inspect_output) &&
                    (geometry.dw != canvas_size[2] || geometry.dh != canvas_size[3]))
                    throw std::runtime_error("rendered layout differs from the requested canvas");
                if (codec->id == AV_CODEC_ID_DNXHD && (geometry.dw < 256 || geometry.dh < 120))
                    throw std::runtime_error("DNxHR output dimensions must be at least 256 × 120");
                if (value("--encoder") == "libx264")
                    delivery::validate_level(delivery::Options(options.begin(), options.end()), geometry.dw, geometry.dh, output_fps);
                const auto *pixel_layout = av_pix_fmt_desc_get(pixel_format);
                if ((pixel_layout->log2_chroma_w && geometry.dw % 2) ||
                    (pixel_layout->log2_chroma_h && geometry.dh % 2))
                    throw std::runtime_error("output dimensions are incompatible with encoder chroma subsampling");
                if (inspect_output && (output_region[0] > geometry.dw - output_region[2] ||
                                       output_region[1] > geometry.dh - output_region[3]))
                    throw std::runtime_error("output region outside the processed canvas");
                if (motion && motion->spatial)
                    motion->spatial->validate_footprint(motion->start, motion->end, sample_width, sample_height);
                // Reject impossible geometry before allocating the remaining processing buffers.
                uint64_t estimated = uint64_t(geometry.sw) * geometry.sh * 64 +
                                     uint64_t(geometry.dw) * geometry.dh * 64 + 64 * 1024 * 1024 + retained_bytes;
                estimated += delivery::encoder_scratch(codec, geometry.dw, geometry.dh);
                if (pass_frames) estimated += uint64_t(pass_frames + 1) * 2048;
                if (layout) {
                    if (motion) estimated += uint64_t(sample_width) * sample_height * 8;
                    if (cache || preview) estimated += uint64_t(canvas_size[2]) * canvas_size[3] * 16;
                }
                if (animated_output) {
                    uint64_t pixels = uint64_t(geometry.dw) * geometry.dh;
                    if (pixels > (uint64_t(INT32_MAX) - (1 << 20)) / 13)
                        throw std::runtime_error("animation frame exceeds the packet limit");
                    if (animated_output->id == "animated-webp" && (geometry.dw > 16383 || geometry.dh > 16383))
                        throw std::runtime_error("animated WebP exceeds the 16383 pixel limit");
                    // Encoder scratch, previous image and one pending muxer packet.
                    estimated += pixels * (animated_output->id == "gif" ? 16 : 64);
                }
                if (numbered_images) {
                    if (photo->id == "webp" && (geometry.dw > 16383 || geometry.dh > 16383))
                        throw std::runtime_error("WebP photos cannot exceed 16383 pixels on either side");
                    if (photo->id == "exr") {
                        if (working->color_primaries != AVCOL_PRI_BT709 ||
                            (working->color_trc != AVCOL_TRC_IEC61966_2_1 && working->color_trc != AVCOL_TRC_LINEAR))
                            throw std::runtime_error("OpenEXR requires tagged sRGB, managed ICC or linear BT.709 input");
                        linearize = working->color_trc == AVCOL_TRC_IEC61966_2_1;
                    }
                    // Bound complete encoded packets, optional float scanlines and a verified decode.
                    uint64_t pixels = uint64_t(geometry.dw) * geometry.dh;
                    if (pixels > (uint64_t(INT32_MAX) - (1 << 20)) / (photo->id == "exr" ? 20 : 13))
                        throw std::runtime_error("photo dimensions exceed the encoder packet limit");
                    estimated += pixels * (photo->id == "exr" ? 96 : photo->id == "webp" ? 48 : 16);
                }
                if (inspect_output && !spatial_tile)
                    estimated += uint64_t(output_region[2] * 6 + 64) * (output_region[3] + 32);
                if (estimated > budget)
                    throw std::runtime_error("processing geometry exceeds configured working-memory budget");
                int encoder_threads = stage_threads(numbered_images || animation_count ? 1 : 2);
                if (!combined && std::string(codec->name) == "prores_ks") {
                    const int maximum = stage_threads(std::clamp(std::thread::hardware_concurrency(), 2u, 6u));
                    // Reserve extra frame/scratch space and thread stacks before adding encoder workers.
                    const uint64_t extra = uint64_t(geometry.dw) * geometry.dh * 16 + 8 * 1024 * 1024;
                    while (encoder_threads < maximum && extra <= budget - estimated) {
                        estimated += extra;
                        ++encoder_threads;
                    }
                }
                if (motion && motion->spatial) {
                    // Geometry resampling is the CPU hot path (lens ~6 s/frame on 12 MP single-threaded).
                    const int maximum = stage_threads(std::clamp(std::thread::hardware_concurrency(), 1u, 8u));
                    const uint64_t stack = 8 * 1024 * 1024;
                    while (motion->spatial->threads < maximum && stack <= budget - estimated) {
                        estimated += stack;
                        ++motion->spatial->threads;
                    }
                    std::cerr << "geometry_threads=" << motion->spatial->threads << "\n";
                    if (spatial_request != "cpu") {
                        std::string message;
                        auto device = std::make_unique<SpatialGPU>();
                        if (device->open(*motion->spatial, sample_width, sample_height, working->width, working->height,
                                         value("--gpu-dir"), gpu_budget, message))
                            motion->gpu = std::move(device);
                        else if (spatial_request == "cuda")
                            throw std::runtime_error("requested GPU backend unavailable: " + message);
                        else
                            std::cerr << "cuda: " << message << "\n";
                    }
                    if ((cache || preview) && !motion->gpu) {
                        auto &spatial = *motion->spatial;
                        const bool binary64 = std::numeric_limits<double>::is_iec559 &&
                                              std::numeric_limits<double>::digits == 53 && std::fegetround() == FE_TONEAREST;
                        const uint64_t kernel = sizeof(SpatialMap::LensKernel);
                        if (binary64 && (spatial.lens || spatial.tca) && !spatial.warp && !spatial.subject_tracking &&
                            spatial.inverse[8] == 1. && kernel <= budget - estimated) {
                            estimated += kernel;
                            spatial.lens_kernel = std::make_unique<SpatialMap::LensKernel>();
                            std::cerr << "geometry_lens_kernel_bytes=" << kernel << "\n";
                        }
                        const uint64_t bytes = spatial.table_bytes(spatial_tile ? output_region[2] : sample_width);
                        if (bytes && bytes <= budget - estimated) {
                            estimated += bytes;
                            motion->spatial->axis_tables = true;
                            std::cerr << "geometry_table_bytes=" << bytes << "\n";
                            const uint64_t rows = sizeof(SpatialMap::RowCache) * motion->spatial->threads;
                            if (binary64 && rows <= budget - estimated) {
                                estimated += rows;
                                motion->spatial->reuse_rows = true;
                                std::cerr << "geometry_row_cache_bytes=" << rows << "\n";
                            }
                        }
                    }
                    std::cerr << "spatial_backend=" << (motion->gpu ? "cuda" : "cpu") << "\n";
                }
                std::cerr << "working_memory_estimate=" << estimated << " budget=" << budget
                          << " source_depth=" << ready.depth
                          << " managed_srgb=" << ready.managed << "\n";
                active = motion ? &post : &cpu;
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
                                  space_for(true));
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
                // Callers map preview pixels to the full stored source, not the reduced decode raster.
                PtmGeometry reported = geometry;
                if (lowres) {
                    if (working->width != AV_CEIL_RSHIFT(full_width, lowres) || working->height != AV_CEIL_RSHIFT(full_height, lowres))
                        throw std::runtime_error("reduced decode produced unexpected dimensions");
                    reported.sw = full_width; reported.sh = full_height;
                }
                std::cerr << "processing_backend=" << backend << " output=" << geometry.dw << "x"
                          << geometry.dh << " source_size=" << reported.sw << "x" << reported.sh << "\n";
                if (display) {
                    open_display_cache(out, reported, selected_frames, cache ? cache_limit : UINT64_MAX);
                } else if (combined && out.encoder) {
                    if (out.encoder->width != geometry.dw || out.encoder->height != geometry.dh ||
                        out.encoder->pix_fmt != pixel_format ||
                        av_cmp_q(out.encoder->sample_aspect_ratio, av_buffersink_get_sample_aspect_ratio(active->sink)) ||
                        out.encoder->color_primaries != primaries ||
                        out.encoder->color_trc != transfer ||
                        out.encoder->colorspace != av_buffersink_get_colorspace(active->sink) ||
                        out.encoder->color_range != av_buffersink_get_color_range(active->sink))
                        throw std::runtime_error("combined clips require matching output dimensions, sample aspect and color metadata; adjust framing/resolution or use separate files");
                    initialized = true;
                    if (preflight) return;
                } else {
                    out.encoder = avcodec_alloc_context3(codec);
                    if (!out.encoder)
                        throw std::bad_alloc();
                    out.encoder->width = inspect_output ? output_region[2] : geometry.dw;
                    out.encoder->height = inspect_output ? output_region[3] : geometry.dh;
                    out.encoder->pix_fmt = pixel_format;
                    out.encoder->time_base = av_inv_q(output_fps);
                    out.encoder->framerate = output_fps;
                    std::cerr << "encoder_threads=" << encoder_threads << "\n";
                    out.encoder->sample_aspect_ratio = av_buffersink_get_sample_aspect_ratio(active->sink);
                    out.encoder->color_primaries = primaries;
                    out.encoder->color_trc = transfer;
                    out.encoder->colorspace = av_buffersink_get_colorspace(active->sink);
                    delivery::configure_encoder(out.encoder, encoder_threads);
                    out.encoder->color_range = av_buffersink_get_color_range(active->sink);
                    if (range != "auto" && out.encoder->color_range != (range == "limited" ? AVCOL_RANGE_MPEG : AVCOL_RANGE_JPEG))
                        throw std::runtime_error("requested colour range does not match the output filter");
                    if (pass_frames && !preflight) passes.start(out.encoder);
                    if (photo && photo->id == "jpeg") {
                        out.encoder->flags |= AV_CODEC_FLAG_QSCALE;
                        out.encoder->global_quality = 2 * FF_QP2LAMBDA;
                        out.encoder->color_range = AVCOL_RANGE_JPEG;
                    }
                    if (photo && photo->id == "exr") {
                        out.encoder->color_trc = AVCOL_TRC_LINEAR;
                        if (!out.encoder->sample_aspect_ratio.num) out.encoder->sample_aspect_ratio = {1, 1};
                    }
                    const char *muxer = animated_output ? animated_output->extension.c_str() + 1 :
                                        preview || photo_count ? "image2pipe" : nullptr;
                    check(avformat_alloc_output_context2(&out.format, nullptr, muxer, out.destination.c_str()),
                          "create output format");
                    if (animated_output)
                        check(av_opt_set_int(out.format->priv_data, animated_output->id == "apng" ? "plays" : "loop", 0, 0),
                              "configure infinite animation looping");
                    out.format->interrupt_callback = {interrupt, nullptr};
                    if (out.format->oformat->flags & AVFMT_GLOBALHEADER)
                        out.encoder->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
                    AVDictionary *settings = nullptr;
                    for (const auto &[name, value] : options)
                        if (av_dict_set(&settings, name.c_str(), value.c_str(), 0) < 0) {
                            av_dict_free(&settings);
                            throw std::bad_alloc();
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
                    if (!comment.empty()) check(av_dict_set(&out.format->metadata,"comment",comment.c_str(),0),"set render comment");
                    if (!timecode.empty())
                        check(av_dict_set(&out.stream->metadata, "timecode", timecode.c_str(), 0), "set MOV timecode");
                    if (preflight) {
                        out.begin_file(true);
                        initialized = true;
                        return;
                    }
                    if (photo_count) {
                        out.photos = std::make_unique<photos::Sequence>(out.temporary, out.destination, *photo, photo_count, interrupt);
                        out.photos->open_checks(out.encoder, budget);
                    } else if (!passes.first()) {
                        out.begin_file(false);
                    }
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
            if (motion) drain_motion();
            else drain();
            std::cout << "frame=" << passes.progress((combined ? combined->inputs : 0) + input_count) << "\n" << std::flush;
        };
        // Denoise holds the centred window (never across an end or a break) and emits each frame once its
        // last neighbour is prepared. A still preview decodes its window and emits only --denoise-centre.
        const bool denoising = denoise_frames && !preflight;
        std::deque<std::unique_ptr<PreparedFrame>> window;
        int window_first = 0, next_out = 0, decoded_count = 0;
        auto allocate_like = [](AVFrame *output, const AVFrame *centre) {
            output->format = AV_PIX_FMT_RGB48BE;
            output->width = centre->width; output->height = centre->height;
            check(av_frame_get_buffer(output, 32), "allocate temporal frame");
            check(av_frame_copy_props(output, centre), "copy temporal metadata");
        };
        auto process_bands = [&](int height, auto rows) {
            auto band = [&](int first, int last) {
                for (int y = first; y < last; y += 16) {
                    if (interrupt(nullptr)) throw std::runtime_error("cancelled");
                    rows(y, std::min(y + 16, last));
                }
            };
            run_row_bands(denoise_threads, height, band);
        };
        auto emit = [&](bool flush) {
            const int radius = denoise_frames / 2;
            while (next_out < window_first + int(window.size())) {
                auto boundary = std::upper_bound(denoise_breaks.begin(), denoise_breaks.end(), next_out);
                int low = boundary == denoise_breaks.begin() ? 0 : *(boundary - 1);
                int high = boundary == denoise_breaks.end() ? selected_frames : *boundary;
                const int available = window_first + int(window.size()) - 1;
                int last = std::min(next_out + radius, high - 1);
                if (last > available) { if (!flush) return; last = available; }
                const int first = std::max(next_out - radius, low);
                while (window_first < first) { window.pop_front(); ++window_first; }
                bool selected = denoise_centre < 0 || next_out == denoise_centre;
                if (selected || (temporal.period && next_out < denoise_centre)) {
                    std::vector<const AVFrame *> frames_in;
                    for (int k = first; k <= last; ++k) frames_in.push_back(window[k - window_first]->frame.p);
                    const auto &centre = *window[next_out - window_first];
                    auto result = std::make_unique<PreparedFrame>();
                    result->depth = centre.depth; result->managed = centre.managed;
                    AVFrame *output = result->frame.p;
                    allocate_like(output, centre.frame.p);
                    temporal.prepare(frames_in, output);
                    int left = std::max(first, next_out - inner/2), right = std::min(last, next_out + inner/2);
                    std::vector<const AVFrame *> denoise_in(frames_in.begin() + left-first, frames_in.begin() + right-first+1);
                    process_bands(output->height, [&](int a, int b) {
                        if (denoise_strength > 0) {
                            denoise::rows(denoise_in, size_t(next_out - left), denoise_strength, output, a, b);
                        } else {
                            for (int y = a; y < b; ++y)
                                std::memcpy(output->data[0] + size_t(y) * output->linesize[0],
                                            centre.frame.p->data[0] + size_t(y) * centre.frame.p->linesize[0],
                                            size_t(output->width) * 6);
                        }
                        if (temporal.filtering()) temporal.rows(frames_in, next_out-first, next_out, low, output, a, b);
                    });
                    if (selected) process(*result);
                }
                ++next_out;
            }
        };
        // Resolve once, before a photo enters any neighbour window. Keep its original for a
        // subsequent replacement, so a pair of adjacent repairs cannot feed back on each other.
        Frame previous;
        std::unique_ptr<PreparedFrame> pending_repair;
        auto enqueue = [&](int index, std::unique_ptr<PreparedFrame> ready, const AVFrame *next) {
            if (!temporal.repairs.empty()) {
                AVFrame *frame = ready->frame.p;
                // With repairs alone, check adjacent transfers without retaining a denoise window.
                const bool repairs_only = !denoise_strength && !temporal.filtering();
                if (repairs_only) {
                    const bool first = !index || std::binary_search(denoise_breaks.begin(), denoise_breaks.end(), index);
                    temporal.prepare({first ? frame : previous.p}, frame);
                }
                auto repair = temporal.repairs.find(index);
                if (repair != temporal.repairs.end()) {
                    Frame replacement;
                    allocate_like(replacement.p, frame);
                    const AVFrame *left = repair->second > 0 ? next : previous.p;
                    const AVFrame *right = repair->second < 0 ? previous.p : next;
                    temporal.prepare({left, right}, replacement.p);
                    process_bands(frame->height, [&](int a, int b) {
                        temporal.repair_rows(left, right, replacement.p, a, b);
                    });
                    av_frame_unref(previous.p);
                    av_frame_move_ref(previous.p, frame);
                    av_frame_move_ref(frame, replacement.p);
                } else {
                    av_frame_unref(previous.p);
                    check(av_frame_ref(previous.p, frame), "retain original photo for replacement");
                }
                if (repairs_only) {
                    if (denoise_centre < 0 || index == denoise_centre) process(*ready);
                    return;
                }
            }
            window.push_back(std::move(ready));
            emit(false);
        };
        auto deliver = [&](std::unique_ptr<PreparedFrame> ready) {
            const int index = decoded_count++;
            if (!denoising) { process(*ready); return; }
            if (pending_repair) enqueue(index-1, std::move(pending_repair), ready->frame.p);
            auto repair = temporal.repairs.find(index);
            if (repair != temporal.repairs.end() && repair->second >= 0)
                pending_repair = std::move(ready);
            else
                enqueue(index, std::move(ready), nullptr);
        };
        if (parallel_decode && hw) {
            // The first frame decides before both hardware workers start; a JPEG the hardware refuses (progressive,
            // unusual sampling) falls back to the CPU workers. Image2 rewinds to its first file.
            open_sequential();
            check(read_packet(), "read source packet");
            int probe = avcodec_send_packet(in.decoder, packet.p);
            if (probe >= 0) probe = avcodec_receive_frame(in.decoder, decoded.p);
            av_frame_unref(decoded.p);
            av_packet_unref(packet.p);
            avcodec_free_context(&in.decoder);
            if (probe < 0) {
                char error[AV_ERROR_MAX_STRING_SIZE];
                av_strerror(probe, error, sizeof(error));
                std::cerr << "decode_device=cpu reason=" << error << "\n";
                hw.reset();
            }
            check(av_seek_frame(in.format, stream, 0, AVSEEK_FLAG_BACKWARD), "rewind sequence");
            source_packets = 0;
        }
        if (parallel_decode) {
            std::array<std::unique_ptr<ImageDecoder>, 2> workers;
            for (int slot = 0; slot < 2; ++slot)
                workers[slot] = std::make_unique<ImageDecoder>(decoder, parameters, budget, lowres, hw.get(), slot);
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
            decoded_count = input_count;
        } else {
            bool eof = false;
            while (decoded_count < selected_frames && !interrupt(nullptr)) {
                if (!eof) {
                    int result = read_packet();
                    if (result == AVERROR_EOF) {
                        eof = true;
                        check(avcodec_send_packet(in.decoder, nullptr), "drain decoder");
                    } else {
                        check(result, "read source packet");
                        int sent = avcodec_send_packet(in.decoder, packet.p);
                        // A JPEG the hardware cannot decode (progressive, unusual sampling) is found on the first
                        // frame; reopen the CPU lowres decoder. A later failure fails the job, and the app retries.
                        if (sent < 0 && hw && !hw->reported && decoded_count == 0) {
                            char error[AV_ERROR_MAX_STRING_SIZE];
                            av_strerror(sent, error, sizeof(error));
                            std::cerr << "decode_device=cpu reason=" << error << "\n";
                            avcodec_free_context(&in.decoder);
                            hw.reset();
                            open_sequential();
                            sent = avcodec_send_packet(in.decoder, packet.p);
                        }
                        check(sent, "send decoder packet");
                        av_packet_unref(packet.p);
                    }
                }
                for (;;) {
                    int result = avcodec_receive_frame(in.decoder, decoded.p);
                    if (result == AVERROR(EAGAIN) || result == AVERROR_EOF)
                        break;
                    check(result, "decode image");
                    deliver(prepare(decoded_count));
                    if (preflight && initialized) {
                        std::cout << "preflight=ok\n";
                        return 0;
                    }
                    if (decoded_count == selected_frames)
                        break;
                }
                if (eof)
                    break;
            }
        }
        if (cancelled || memory_exceeded.load())
            throw std::runtime_error("cancelled");
        if (decoded_count != selected_frames)
            throw std::runtime_error("sequence ended before selected frame count");
        if (denoising) emit(true);
        if (analyze) {
            if (channels.file) channels.finish();
            out.finish();
            std::cout << "progress=end\n";
            return 0;
        }
        check(av_buffersrc_close(motion ? cpu.source : active->source, input_count, AV_BUFFERSRC_FLAG_PUSH), "close filter input");
        if (motion) {
            drain_motion();
            check(av_buffersrc_close(post.source, motion_count, AV_BUFFERSRC_FLAG_PUSH), "close Pan & Zoom output");
        }
        drain();
        if (!display && !combined) {
            check(avcodec_send_frame(out.encoder, nullptr), "drain encoder");
            packets();
        }
        if (cache && output_count != selected_frames)
            throw std::runtime_error("playback cache frame count mismatch");
        if (preview && output_count != 1)
            throw std::runtime_error("still preview must produce exactly one frame");
        if (animation_count && (output_count != animation_count || out.animation_clock.emitted != animation_count))
            throw std::runtime_error("animation did not encode every requested tick");
        if (output_count == 0)
            throw std::runtime_error("render produced no output frames");
        if (combined) {
            combined->frames += output_count;
            combined->inputs += input_count;
            return 0;
        }
        if (passes.collected(out.encoder, output_count, input_count)) return 0;
        // Session caches are disposable; persistent output still requires fsync.
        out.finish(!display);
        std::cerr << "encoded_frames=" << output_count << "\n";
        std::cout << "progress=end\n";
        return 0;
    } catch (const std::exception &e) {
        std::cerr << (memory_exceeded.load() ? "worker memory budget exceeded" : e.what()) << "\n";
        return cancelled ? 130 : 1;
    }
}

int combine(int argc, char **argv, delivery::Passes &passes) {
    try {
        std::map<std::string, std::string> config;
        for (int i = 1; i < argc; ++i) {
            std::string key = argv[i];
            if (key == "--ptm-native=1") continue;
            if ((key != "--combined" && key != "--backend" && key != "--memory-mib" && key != "--vram-mib" &&
                 key != "--gpu-dir" && key != "--output" && key != "--temporary" && key != "--overwrite" && key != "--encoder" && key != "--preflight" && key != "--comment") ||
                i + 1 >= argc || config.count(key)) throw std::runtime_error("invalid combined export configuration");
            config[key] = argv[++i];
        }
        const auto manifest = config.at("--combined");
        bool preflight = config.count("--preflight") && integer(config.at("--preflight"), 0, 1);
        config.erase("--combined"); config.erase("--preflight");
        if (config.size() != 7u + config.count("--encoder") + config.count("--comment")) throw std::runtime_error("incomplete combined export configuration");
        auto backend = config.at("--backend");
        if (backend != "cpu" && backend != "cuda" && backend != "hip" && backend != "auto")
            throw std::runtime_error("invalid combined backend");
        auto budget = uint64_t(integer(config.at("--memory-mib"), 64, 1048576)) * 1024 * 1024;
        const bool hardware_encoder = config.count("--encoder") &&
            (config.at("--encoder") == "h264_nvenc" || config.at("--encoder") == "hevc_nvenc");
        const auto memory_backend = hardware_encoder ? "cuda" : backend;
        if (memory_backend != "cpu") require_gpu_memory_cgroup(budget);
        MemoryBudget memory(budget, memory_backend);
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
            int result = render(int(arguments.size()), arguments.data(), nullptr, nullptr, &combined, &passes);
            if (result) return result;
        }
        if (!clips || !combined.output.encoder) throw std::runtime_error("combined export has no clips");
        if (preflight) { std::cout << "preflight=ok\n"; return 0; }
        Packet packet;
        check(avcodec_send_frame(combined.output.encoder, nullptr), "drain combined encoder");
        write_packets(combined.output, packet);
        if (passes.collected(combined.output.encoder, combined.frames, combined.inputs)) return 0;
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
    if (argc < 2 || std::string(argv[1]) != "--preview-worker") {
        delivery::Passes passes;
        auto run = [&] {
            return argc > 1 && std::string(argv[1]) == "--combined" ? combine(argc, argv, passes)
                : render(argc, argv, nullptr, nullptr, nullptr, &passes);
        };
        int result = run();
        if (result || passes.stats.empty()) return result;
        if (cancelled || memory_exceeded.load()) return 130;
        return run();
    }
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
            // stderr is drained on another thread: this marker tells the client the request's log is complete.
            std::cerr << "worker_log_end=" << result << "\n" << std::flush;
            std::cout << "worker_result=" << result << "\n" << std::flush;
            if (result) return result;
        }
    } catch (const std::exception &e) {
        std::cerr << e.what() << "\n";
        return cancelled ? 130 : 1;
    }
}
