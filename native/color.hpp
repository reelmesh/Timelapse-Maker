#pragma once
#include <cstring>
#include <stdexcept>
#include <vector>
#include <thread>
#include <lcms2.h>
extern "C" {
#include <libavutil/frame.h>
#include <libavutil/dict.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>
}

// Profile interpretation belongs before geometry, in the same path for CPU and GPU.
class ManagedColor {
    cmsHPROFILE input_ = nullptr, output_ = nullptr;
    cmsHTRANSFORM transform_ = nullptr;
    SwsContext *unpack_ = nullptr;
    AVFrame *packed_ = av_frame_alloc(), *result_ = av_frame_alloc();
    std::vector<uint8_t> profile_;
    std::vector<uint16_t> alpha_row_;
    bool inspected_ = false, gray_ = false;
    bool unprofiled_inspected_ = false;
    AVColorPrimaries primaries_ = AVCOL_PRI_UNSPECIFIED;
    AVColorTransferCharacteristic transfer_ = AVCOL_TRC_UNSPECIFIED;

    static void buffer(AVFrame *frame, int format, int width, int height) {
        frame->format = format;
        frame->width = width;
        frame->height = height;
        if ((!frame->buf[0] && av_frame_get_buffer(frame, 32) < 0) || av_frame_make_writable(frame) < 0)
            throw std::runtime_error("managed-color buffer allocation failed; check memory budget");
    }

  public:
    void verify_opaque(const AVFrame *source, const char *error) {
        const auto *description = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(source->format));
        if (!(description->flags & AV_PIX_FMT_FLAG_ALPHA)) return;
        bool palette = description->flags & AV_PIX_FMT_FLAG_PAL;
        int component = palette ? 0 : description->nb_components - 1;
        int depth = palette ? 8 : description->comp[component].depth;
        if (depth < 1 || depth > 16)
            throw std::runtime_error("unsupported alpha layout");
        uint16_t opaque = (1U << depth) - 1;
        alpha_row_.resize(source->width);
        const uint8_t *planes[4] = {source->data[0], source->data[1], source->data[2], source->data[3]};
        for (int y = 0; y < source->height; ++y) {
            av_read_image_line(alpha_row_.data(), planes, source->linesize, description, 0, y, component,
                               source->width, 0);
            for (auto sample : alpha_row_) {
                if (palette) {
                    uint32_t entry;
                    std::memcpy(&entry, source->data[1] + sample * 4, sizeof(entry));
                    sample = entry >> 24;
                }
                if (sample != opaque) throw std::runtime_error(error);
            }
        }
    }

    ~ManagedColor() {
        if (transform_)
            cmsDeleteTransform(transform_);
        if (input_)
            cmsCloseProfile(input_);
        if (output_)
            cmsCloseProfile(output_);
        sws_freeContext(unpack_);
        av_frame_free(&packed_);
        av_frame_free(&result_);
    }
    AVFrame *apply(AVFrame *source, int threads = 2) {
        auto description = av_pix_fmt_desc_get(static_cast<AVPixelFormat>(source->format));
        auto side = av_frame_get_side_data(source, AV_FRAME_DATA_ICC_PROFILE);
        size_t size = side ? side->size : 0;
        if (size > 16 * 1024 * 1024)
            throw std::runtime_error("ICC profile exceeds the 16 MiB limit");
        if (inspected_ &&
            (profile_.size() != size || (size && std::memcmp(profile_.data(), side->data, size))))
            throw std::runtime_error(
                "ICC profile changed within sequence; use clips with a consistent source profile");
        if (!inspected_) {
            inspected_ = true;
            if (size) {
                profile_.assign(side->data, side->data + size);
                input_ = cmsOpenProfileFromMem(profile_.data(), static_cast<cmsUInt32Number>(size));
                if (!input_)
                    throw std::runtime_error("invalid embedded ICC profile");
                auto space = cmsGetColorSpace(input_);
                auto kind = cmsGetDeviceClass(input_);
                auto version = cmsGetEncodedICCversion(input_) >> 24;
                if ((space != cmsSigRgbData && space != cmsSigGrayData) ||
                    (kind != cmsSigInputClass && kind != cmsSigDisplayClass &&
                     kind != cmsSigColorSpaceClass) ||
                    (version != 2 && version != 4))
                    throw std::runtime_error(
                        "unsupported ICC profile; expected a conventional RGB or grayscale SDR profile");
                gray_ = space == cmsSigGrayData;
                bool source_gray = !(description->flags & (AV_PIX_FMT_FLAG_RGB | AV_PIX_FMT_FLAG_PAL)) &&
                                   description->nb_components < 3;
                if (gray_ != source_gray)
                    throw std::runtime_error("ICC profile color space does not match decoded image channels");
                output_ = cmsCreate_sRGBProfile();
                if (!output_)
                    throw std::runtime_error("cannot create working sRGB profile");
                transform_ = cmsCreateTransform(input_, gray_ ? TYPE_GRAY_16 : TYPE_RGB_16, output_,
                                                TYPE_RGB_16, INTENT_RELATIVE_COLORIMETRIC,
                                                cmsFLAGS_BLACKPOINTCOMPENSATION | cmsFLAGS_NOOPTIMIZE);
                if (!transform_)
                    throw std::runtime_error("cannot create ICC-to-sRGB transform");
            }
        }
        if (!transform_) {
            // FFmpeg exposes EXIF separately; sRGB primaries/transfer do not replace the JPEG YCbCr matrix.
            auto declaration = av_dict_get(source->metadata, "ExifIFD/ColorSpace", nullptr, AV_DICT_MATCH_CASE);
            const char *value = declaration ? declaration->value : "";
            value += std::strspn(value, " ");
            bool srgb = *value == '1' && value[1 + std::strspn(value + 1, " ")] == '\0';
            if (srgb) {
                if ((source->color_primaries != AVCOL_PRI_UNSPECIFIED && source->color_primaries != AVCOL_PRI_BT709) ||
                    (source->color_trc != AVCOL_TRC_UNSPECIFIED && source->color_trc != AVCOL_TRC_IEC61966_2_1))
                    throw std::runtime_error("EXIF sRGB conflicts with decoded color metadata");
                source->color_primaries = AVCOL_PRI_BT709;
                source->color_trc = AVCOL_TRC_IEC61966_2_1;
            }
            if (unprofiled_inspected_ &&
                (primaries_ != source->color_primaries || transfer_ != source->color_trc))
                throw std::runtime_error("source color metadata changed within sequence; use clips with consistent color declarations");
            primaries_ = source->color_primaries;
            transfer_ = source->color_trc;
            unprofiled_inspected_ = true;
            return source;
        }
        if (!packed_ || !result_)
            throw std::bad_alloc();
        verify_opaque(source, "ICC input with transparency is not yet qualified");
        auto packed_format = gray_ ? AV_PIX_FMT_GRAY16 : AV_PIX_FMT_RGB48;
        buffer(packed_, packed_format, source->width, source->height);
        buffer(result_, AV_PIX_FMT_RGB48, source->width, source->height);
        if (gray_) {
            // Swscale can reinterpret grayscale range or shift 8-bit alpha layouts without replication.
            int depth = description->comp[0].depth;
            if (depth < 1 || depth > 16)
                throw std::runtime_error("unsupported ICC grayscale sample depth");
            uint32_t maximum = (1U << depth) - 1;
            const uint8_t *planes[4] = {source->data[0], source->data[1], source->data[2], source->data[3]};
            for (int y = 0; y < source->height; ++y) {
                auto row = reinterpret_cast<uint16_t *>(packed_->data[0] + size_t(y) * packed_->linesize[0]);
                av_read_image_line(row, planes, source->linesize, description, 0, y, 0, source->width, 0);
                if (depth != 16)
                    for (int x = 0; x < source->width; ++x)
                        row[x] = (uint32_t(row[x]) * 65535 + maximum / 2) / maximum;
            }
        } else {
            unpack_ = sws_getCachedContext(unpack_, source->width, source->height,
                                           static_cast<AVPixelFormat>(source->format), source->width,
                                           source->height, packed_format, SWS_BICUBIC, nullptr, nullptr, nullptr);
            if (!unpack_)
                throw std::runtime_error("cannot allocate ICC input conversion");
            auto matrix = source->colorspace == AVCOL_SPC_UNSPECIFIED ? SWS_CS_DEFAULT : source->colorspace;
            if (matrix == AVCOL_SPC_SMPTE170M || matrix == AVCOL_SPC_RGB)
                matrix = SWS_CS_ITU601;
            if (matrix != SWS_CS_ITU709 && matrix != SWS_CS_FCC && matrix != SWS_CS_ITU601 &&
                matrix != SWS_CS_SMPTE240M && matrix != SWS_CS_BT2020)
                throw std::runtime_error("unsupported source color matrix for managed ICC conversion");
            auto coefficients = sws_getCoefficients(matrix);
            bool full =
                source->color_range == AVCOL_RANGE_JPEG || std::strncmp(description->name, "yuvj", 4) == 0;
            if (sws_setColorspaceDetails(unpack_, coefficients, full, coefficients, 1, 0, 1 << 16, 1 << 16) < 0 ||
                sws_scale(unpack_, source->data, source->linesize, 0, source->height, packed_->data,
                          packed_->linesize) != source->height)
                throw std::runtime_error("ICC input pixel conversion failed");
        }
        auto rows = [&](int first, int count) {
            cmsDoTransformLineStride(transform_, packed_->data[0] + size_t(first) * packed_->linesize[0],
                                     result_->data[0] + size_t(first) * result_->linesize[0], source->width, count,
                                     packed_->linesize[0], result_->linesize[0], 0, 0);
        };
        if (threads > 1 && uint64_t(source->width) * source->height >= 262144) {
            // LittleCMS keeps its pixel cache per call; disjoint rows share the immutable transform.
            int half = source->height / 2;
            std::thread worker([&] { rows(0, half); });
            rows(half, source->height - half);
            worker.join();
        } else {
            rows(0, source->height);
        }
        // Do not propagate the original profile after converting its pixels.
        result_->pts = source->pts;
        result_->duration = source->duration;
        result_->sample_aspect_ratio = source->sample_aspect_ratio;
        result_->color_primaries = AVCOL_PRI_BT709;
        result_->color_trc = AVCOL_TRC_IEC61966_2_1;
        result_->colorspace = AVCOL_SPC_RGB;
        result_->color_range = AVCOL_RANGE_JPEG;
        return result_;
    }
};
