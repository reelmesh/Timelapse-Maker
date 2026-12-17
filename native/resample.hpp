#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <stdexcept>
#include <vector>

#define PTM_WEIGHT_DEFINED
struct Weight {
    int index;
    float value;
};
struct Axis {
    std::vector<int> offsets;
    std::vector<Weight> weights;
    Axis(int source, int destination, int origin = 0) {
        if (source < 1 || destination < 1 || source > 32768 || destination > 32768 || origin < 0 ||
            origin > std::numeric_limits<int>::max() - source + 1)
            throw std::runtime_error("invalid resampling dimensions");
        constexpr double pi = 3.14159265358979323846;
        const double ratio = double(source) / destination, widening = std::max(1.0, ratio);
        auto lanczos = [&](double value) {
            value = std::abs(value);
            if (value < 1e-12)
                return 1.0;
            if (value >= 3.0)
                return 0.0;
            return std::sin(pi * value) * std::sin(pi * value / 3) / (pi * pi * value * value / 3);
        };
        for (int x = 0; x < destination; ++x) {
            offsets.push_back(int(weights.size()));
            if (source == destination) {
                weights.push_back({origin + x, 1});
                continue;
            }
            const double center = (x + .5) * ratio - .5;
            const int first = int(std::ceil(center - 3 * widening)),
                      last = int(std::floor(center + 3 * widening));
            double total = 0;
            for (int i = first; i <= last; ++i)
                total += lanczos((center - i) / widening);
            if (std::abs(total) < 1e-12)
                throw std::runtime_error("invalid resampling weights");
            for (int i = first; i <= last; ++i) {
                float value = float(lanczos((center - i) / widening) / total);
                if (value != 0)
                    weights.push_back({origin + std::clamp(i, 0, source - 1), value});
            }
        }
        offsets.push_back(int(weights.size()));
    }
};

// Stable plugin boundary: planar native-endian 16-bit G/B/R, byte strides.
struct PtmGeometry {
    int sw, sh, x, y, cw, ch, dw, dh;
};
using PtmCreate = void *(*)(const PtmGeometry *, uint64_t, const char *, char *, int);
using PtmProcess = int (*)(void *, const uint16_t *const *, const int *, uint16_t *const *, const int *,
                           char *, int);
using PtmDestroy = void (*)(void *);
using PtmProcessExposure = int (*)(void *, const uint8_t *, int, const uint16_t *, uint16_t *const *,
                                   const int *, char *, int);

// Optional spatial plugin boundary (renderer SpatialMap + LensVignetting/LensTCA/WarpMap, flattened).
// All coordinates follow renderer.cpp exactly; pointers are only read during ptm_gpu_spatial_create.
struct PtmSpatial {
    int width, height;                                // source raster
    int crop_x, crop_y, crop_width, crop_height;      // effective crop (full raster when uncropped)
    int dw, dh;                                       // output size
    int clamp_border;                                 // 1 clamp, 0 black
    double inverse[9];                                // SpatialMap::inverse
    int lens_stages;                                  // 0..2; LensMap::stages rows
    double lens[2][8];
    int vignetting;                                   // LensVignetting cx,cy,norm,k1,k2,k3,strength
    double vignette[7];
    int tca;                                          // LensTCA cx,cy,norm,radius; red/blue v,c,b
    double tca_center[4], red[3], blue[3];
    int warp_anchor_count;                            // 0 = no warp; WarpMap over crop_width x crop_height
    int warp_columns, warp_rows;
    double warp_contraction;
    const double *warp_anchors;                       // anchor_count x {x,y,dx,dy,left,right,up,down}
    const int *warp_bin_offsets;                      // columns*rows+1 prefix offsets into warp_bin_indices
    const int *warp_bin_indices;                      // anchor indices per bin, in WarpMap::bins order
    // Appended (modules without ptm_gpu_spatial_shift ignore them): the decoded raster the kernel reads.
    // Equal to width x height, or a JPEG reduced decode ceil(width/2^k) x ceil(height/2^k). Every coordinate
    // above stays in full-source pixels; only the final tap lookup maps (u+.5)*input_width/width-.5.
    int input_width, input_height;
};
using PtmSpatialCreate = void *(*)(const PtmSpatial *, uint64_t, const char *, char *, int);
// box = Pan & Zoom source rectangle; decode (65536 doubles) / start (65537) are the LensVignetting
// tables, required iff vignetting; lut_id changes whenever the tables change (re-upload).
using PtmSpatialProcess = int (*)(void *, const uint16_t *const *, const int *, const int *, const double *,
                                  const uint32_t *, int, uint16_t *const *, const int *, char *, int);
using PtmSpatialDestroy = void (*)(void *);
// Replaces the 9 inverse coefficients for later ptm_gpu_spatial_process calls (Transform pieces).
using PtmSpatialInverse = int (*)(void *, const double *, char *, int);
// Stabilize: full-source translation (dx, dy) added after crop handling and before Lens, for later process calls.
using PtmSpatialShift = int (*)(void *, const double *, char *, int);
inline void validate_geometry(const PtmGeometry &g) {
    if (g.sw < 2 || g.sh < 2 || g.sw > 32768 || g.sh > 32768 || g.dw < 2 || g.dh < 2 || g.dw > 32768 ||
        g.dh > 32768 || g.x < 0 || g.y < 0 || g.cw < 2 || g.ch < 2 || g.x > g.sw - g.cw || g.y > g.sh - g.ch)
        throw std::runtime_error("crop or output dimensions outside image bounds");
}
