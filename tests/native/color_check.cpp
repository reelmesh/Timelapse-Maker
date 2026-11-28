#include "../../native/color.hpp"
#include <iostream>

static void require(bool condition) {
    if (!condition) throw std::runtime_error("EXIF color assertion failed");
}

int main() {
    AVFrame *frame = av_frame_alloc();
    try {
        require(frame);
        frame->format = AV_PIX_FMT_YUVJ420P;
        frame->colorspace = AVCOL_SPC_BT470BG;
        frame->color_range = AVCOL_RANGE_JPEG;
        for (const char *value : {"1", "      1", "1   ", "", " ", "10", "01", "1x", "1 1", "65535", "2"}) {
            frame->color_primaries = AVCOL_PRI_UNSPECIFIED;
            frame->color_trc = AVCOL_TRC_UNSPECIFIED;
            require(av_dict_set(&frame->metadata, "ExifIFD/ColorSpace", value, 0) >= 0);
            ManagedColor color;
            require(color.apply(frame) == frame);
            bool srgb = !std::strcmp(value, "1") || !std::strcmp(value, "      1") || !std::strcmp(value, "1   ");
            require(frame->color_primaries == (srgb ? AVCOL_PRI_BT709 : AVCOL_PRI_UNSPECIFIED));
            require(frame->color_trc == (srgb ? AVCOL_TRC_IEC61966_2_1 : AVCOL_TRC_UNSPECIFIED));
            require(frame->colorspace == AVCOL_SPC_BT470BG && frame->color_range == AVCOL_RANGE_JPEG);
            require(color.apply(frame) == frame);
        }
        require(av_dict_set(&frame->metadata, "ExifIFD/ColorSpace", "1", 0) >= 0);
        for (bool conflict_primaries : {false, true}) {
            frame->color_primaries = conflict_primaries ? AVCOL_PRI_BT2020 : AVCOL_PRI_BT709;
            frame->color_trc = conflict_primaries ? AVCOL_TRC_IEC61966_2_1 : AVCOL_TRC_BT709;
            ManagedColor color;
            bool rejected = false;
            try { color.apply(frame); }
            catch (const std::runtime_error &error) {
                rejected = std::strstr(error.what(), "EXIF sRGB conflicts") != nullptr;
            }
            require(rejected);
        }
        av_dict_free(&frame->metadata);
        frame->color_primaries = AVCOL_PRI_BT2020;
        frame->color_trc = AVCOL_TRC_BT709;
        ManagedColor unidentified;
        require(unidentified.apply(frame) == frame);
        require(frame->color_primaries == AVCOL_PRI_BT2020 && frame->color_trc == AVCOL_TRC_BT709);
        av_frame_free(&frame);
        std::cout << "EXIF declaration, conflicts and pixel-format metadata checks passed\n";
        return 0;
    } catch (const std::exception &error) {
        av_frame_free(&frame);
        std::cerr << error.what() << '\n';
        return 1;
    }
}
