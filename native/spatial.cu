// CUDA port of renderer.cpp SpatialMap::sample with LensVignetting/LensTCA/LensMap/WarpMap.
// Expressions keep the CPU's operation order; build with --fmad=false to match -ffp-contract=off.
// PtmSpatial arrives by value with its warp pointers replaced by device addresses.
#include "resample.hpp"

// Error codes; cuda_backend.cpp maps them to the CPU exception texts.
enum { LENS_UNSTABLE = 1, WARP_JACOBIAN, WARP_CONVERGENCE, FOOTPRINT, INVALID_FOOTPRINT, INVALID_WEIGHTS, VIGNETTING };
constexpr int max_taps = 256, cached_taps = 32;

__device__ void fail(int *error, int code) { atomicCAS(error, 0, code); }
__device__ double clampd(double v, double lo, double hi) { return v < lo ? lo : hi < v ? hi : v; }
__device__ int clampi(int v, int lo, int hi) { return v < lo ? lo : hi < v ? hi : v; }

extern "C" __global__ void vignette(uint16_t *planes, PtmSpatial s, const double *decode, const uint32_t *start,
                                    int *error) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x, y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= s.input_width || y >= s.input_height)
        return;
    // LensVignetting::apply: input pixel centres map onto the full-source raster.
    const double fx = double(s.width) / s.input_width, fy = double(s.height) / s.input_height;
    const double cx = s.vignette[0], cy = s.vignette[1], norm = s.vignette[2], k1 = s.vignette[3],
                 k2 = s.vignette[4], k3 = s.vignette[5], strength = s.vignette[6];
    const double scale = norm * norm, dy = (y + .5) * fy - cy, dx = (x + .5) * fx - cx, sq = (dx * dx + dy * dy) * scale;
    const double denominator = 1 + sq * (k1 + sq * (k2 + sq * k3));
    if (!(denominator > 0)) {
        fail(error, VIGNETTING);
        return;
    }
    const double gain = strength == 1 ? 1 / denominator : pow(denominator, -strength);
    if (gain == 1)
        return;
    for (int c = 0; c < 3; ++c) {
        uint16_t &pixel = planes[(size_t(c) * s.input_height + y) * s.input_width + x];
        const double target = decode[pixel] * gain;
        // LensVignetting::encode: bucketed lower_bound, then nearest code (ties go up).
        if (target <= 0) { pixel = 0; continue; }
        if (target >= decode[65535]) { pixel = 65535; continue; }
        size_t j = size_t(target * 65536);
        if (j > 65535) j = 65535;
        size_t lo = start[j], hi = start[j + 1] < 65535 ? start[j + 1] + 1 : 65536;
        while (lo < hi) {
            size_t mid = lo + (hi - lo) / 2;
            if (decode[mid] < target) lo = mid + 1; else hi = mid;
        }
        pixel = lo == 0 ? 0 : uint16_t(target - decode[lo - 1] < decode[lo] - target ? lo - 1 : lo);
    }
}

__device__ int cell(double position, int size, int count) {
    return int(clampd(floor(position / size * count), 0., double(count - 1)));
}

__device__ void evaluate(const PtmSpatial &s, double x, double y, double *result) {
    for (int i = 0; i < 6; ++i) result[i] = 0;
    const int width = s.crop_width, height = s.crop_height;
    if (x <= 0 || x >= width || y <= 0 || y >= height) return;
    const int bin = cell(y, height, s.warp_rows) * s.warp_columns + cell(x, width, s.warp_columns);
    for (int k = s.warp_bin_offsets[bin]; k < s.warp_bin_offsets[bin + 1]; ++k) {
        const double *a = s.warp_anchors + size_t(s.warp_bin_indices[k]) * 8;  // x,y,dx,dy,left,right,up,down
        double rx = x < a[0] ? a[4] : a[5], ry = y < a[1] ? a[6] : a[7];
        double u = (x - a[0]) / rx, v = (y - a[1]) / ry, remaining = 1 - u * u - v * v;
        if (remaining <= 0) continue;
        double weight = remaining * remaining * remaining;
        double gx = -6 * u * remaining * remaining / rx, gy = -6 * v * remaining * remaining / ry;
        result[0] += a[2] * weight; result[1] += a[3] * weight;
        result[2] += a[2] * gx; result[3] += a[2] * gy;
        result[4] += a[3] * gx; result[5] += a[3] * gy;
    }
}

__device__ bool invert(const PtmSpatial &s, double tx, double ty, double *out, int *error) {
    double x = tx, y = ty, field[6];
    for (int iteration = 0; iteration < 48; ++iteration) {
        evaluate(s, x, y, field);
        if (hypot(x + field[0] - tx, y + field[1] - ty) <= 1e-7) {
            double a = 1 + field[2], b = field[3], c = field[4], d = 1 + field[5], determinant = a * d - b * c;
            if (!isfinite(determinant) || determinant < .25 - 1e-10) {
                fail(error, WARP_JACOBIAN);
                return false;
            }
            out[0] = x; out[1] = y;
            out[2] = d / determinant; out[3] = -b / determinant; out[4] = -c / determinant; out[5] = a / determinant;
            return true;
        }
        x = tx - field[0]; y = ty - field[1];
    }
    fail(error, WARP_CONVERGENCE);
    return false;
}

__device__ bool lens_map(const PtmSpatial &s, double x, double y, double *out, int *error) {
    double j0 = 1., j1 = 0., j2 = 0., j3 = 1.;
    for (int k = 0; k < s.lens_stages; ++k) {
        const double *stage = s.lens[k];
        double dx = x - stage[0], dy = y - stage[1], r = hypot(dx, dy) * stage[2];
        double scale = stage[7], derivative = 0.;
        for (int degree = 3; degree >= 0; --degree) {
            derivative = derivative * r + scale;
            scale = scale * r + stage[3 + degree];
        }
        double radial = scale + r * derivative;
        if (!isfinite(scale) || !isfinite(radial) || scale <= .05 || radial <= .05 || scale > 16 || radial > 16) {
            fail(error, LENS_UNSTABLE);
            return false;
        }
        double factor = r > 0 ? derivative * stage[2] * stage[2] / r : 0.;
        double a = scale + factor * dx * dx, b = factor * dx * dy, d = scale + factor * dy * dy;
        double n0 = a * j0 + b * j2, n1 = a * j1 + b * j3, n2 = b * j0 + d * j2, n3 = b * j1 + d * j3;
        j0 = n0; j1 = n1; j2 = n2; j3 = n3;
        x = stage[0] + dx * scale; y = stage[1] + dy * scale;
    }
    out[0] = x; out[1] = y; out[2] = j0; out[3] = j1; out[4] = j2; out[5] = j3;
    return true;
}

// FP64 runs at 1/32 rate on consumer GPUs: coordinates stay double, Lanczos weights and tap sums are
// single precision (relative error ~1e-7, i.e. below 0.01 of a 16-bit code; parity tests allow 1 LSB).
__device__ float lanczos(float distance) {
    constexpr float pi = 3.14159265358979323846f;
    distance = fabsf(distance);
    if (distance < 1e-6f) return 1.f;
    if (distance >= 3.f) return 0.f;
    return sinpif(distance) * sinpif(distance / 3.f) / (pi * pi * distance * distance / 3.f);
}

// SpatialMap::weights without the array: returns count and the unnormalised sum.
__device__ int footprint(double center, double scale, int &first, float &sum, int *error) {
    if (!isfinite(center) || !isfinite(scale) || scale > (max_taps - 2) / 6.) {
        fail(error, FOOTPRINT);
        return 0;
    }
    first = int(ceil(center - 3 * scale));
    int count = int(floor(center + 3 * scale)) - first + 1;
    if (count < 1 || count > max_taps) {
        fail(error, INVALID_FOOTPRINT);
        return 0;
    }
    sum = 0;
    const float offset = float(center - first), inverse = float(1 / scale);
    for (int i = 0; i < count; ++i) sum += lanczos((offset - i) * inverse);
    if (fabsf(sum) < 1e-12f) {
        fail(error, INVALID_WEIGHTS);
        return 0;
    }
    return count;
}

struct Sampler {
    const PtmSpatial &s;
    const uint16_t *input;
    uint16_t *output;
    int x, y, left, right, top, bottom;
    double sx, sy, rx, ry;  // input-pixel footprint; input/full-source scale
    int *error;

    __device__ void store(int c, uint16_t value) const { output[(size_t(c) * s.dh + y) * s.dw + x] = value; }
    __device__ uint16_t at(int c, int iy, int ix) const { return input[(size_t(c) * s.input_height + iy) * s.input_width + ix]; }

    // SpatialMap::sample's put(): planes [c0,c1) at full-source (u,v), sampled in input pixels.
    __device__ bool put(double u, double v, int c0, int c1) const {
        if (s.input_width != s.width || s.input_height != s.height) { u = (u + .5) * rx - .5; v = (v + .5) * ry - .5; }
        if (s.clamp_border) {
            u = clampd(u, -3 * sx, s.input_width - 1 + 3 * sx);
            v = clampd(v, -3 * sy, s.input_height - 1 + 3 * sy);
        } else if (u + 3 * sx < 0 || v + 3 * sy < 0 || u - 3 * sx >= s.input_width || v - 3 * sy >= s.input_height) {
            for (int c = c0; c < c1; ++c) store(c, 0);
            return true;
        }
        if (sx <= 1.000000001 && sy <= 1.000000001 && fabs(u - round(u)) < 1e-9 && fabs(v - round(v)) < 1e-9) {
            int ix = int(round(u)), iy = int(round(v));
            if (s.clamp_border) { ix = clampi(ix, left, right); iy = clampi(iy, top, bottom); }
            for (int c = c0; c < c1; ++c)
                store(c, ix >= left && ix <= right && iy >= top && iy <= bottom ? at(c, iy, ix) : 0);
            return true;
        }
        int first_x = 0, first_y = 0;
        float sum_x = 0, sum_y = 0;
        const int nx = footprint(u, sx, first_x, sum_x, error);
        if (!nx) return false;
        const int ny = footprint(v, sy, first_y, sum_y, error);
        if (!ny) return false;
        const float ox = float(u - first_x), ix_scale = float(1 / sx), oy = float(v - first_y), iy_scale = float(1 / sy);
        // Normalised weights are recomputed identically when the footprint exceeds the cache.
        float wx[cached_taps];
        for (int i = 0; i < nx && i < cached_taps; ++i) wx[i] = lanczos((ox - i) * ix_scale) / sum_x;
        // Float within a row, double across rows: bounded rounding even at 256x256-tap minification.
        double value[3]{};
        for (int j = 0; j < ny; ++j) {
            int iy = first_y + j;
            if (s.clamp_border) iy = clampi(iy, top, bottom);
            if (iy < top || iy > bottom) continue;
            const float wy = lanczos((oy - j) * iy_scale) / sum_y;
            if (wy == 0.f) continue;
            float row[3]{};
            for (int i = 0; i < nx; ++i) {
                int ix = first_x + i;
                if (s.clamp_border) ix = clampi(ix, left, right);
                if (ix < left || ix > right) continue;
                const float weight = (i < cached_taps ? wx[i] : lanczos((ox - i) * ix_scale) / sum_x) * wy;
                for (int c = c0; c < c1; ++c) row[c] += at(c, iy, ix) * weight;
            }
            for (int c = c0; c < c1; ++c) value[c] += row[c];
        }
        for (int c = c0; c < c1; ++c) store(c, uint16_t(clampd(value[c], 0., 65535.) + .5));
        return true;
    }
};

__device__ void tca_point(const PtmSpatial &s, const double *k, double u, double v, double &ou, double &ov) {
    const double cx = s.tca_center[0], cy = s.tca_center[1], norm = s.tca_center[2], radius = s.tca_center[3];
    const double dx = u + .5 - cx, dy = v + .5 - cy;
    const double r = fmin(hypot(dx, dy) * norm, radius);
    const double scale = k[0] + r * (k[1] + r * k[2]);
    if (scale == 1) { ou = u; ov = v; return; }
    ou = cx + dx * scale - .5; ov = cy + dy * scale - .5;
}

// shift_x/shift_y/stabilized: Stabilize state (SpatialMap::shift/stabilized), set by ptm_gpu_spatial_shift.
extern "C" __global__ void sample(const uint16_t *input, uint16_t *output, PtmSpatial s, int bx, int by, int bw,
                                  int bh, double shift_x, double shift_y, int stabilized, int *error) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x, y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= s.dw || y >= s.dh)
        return;
    const double *m = s.inverse;
    const double dx = double(s.crop_width) / s.dw, dy = double(s.crop_height) / s.dh;
    const double px = double(bw) / s.crop_width, py = double(bh) / s.crop_height;
    double cx = (x + .5) * dx, cy = (y + .5) * dy;
    double unwarped[6]{cx, cy, 1., 0., 0., 1.};
    if (s.warp_anchor_count && !invert(s, cx, cy, unwarped, error)) return;
    cx = bx + unwarped[0] * px; cy = by + unwarped[1] * py;
    unwarped[2] *= px; unwarped[3] *= px; unwarped[4] *= py; unwarped[5] *= py;
    double denominator = m[6] * cx + m[7] * cy + m[8];
    double nu = m[0] * cx + m[1] * cy + m[2], nv = m[3] * cx + m[4] * cy + m[5];
    double u = nu / denominator - .5, v = nv / denominator - .5;
    double square = denominator * denominator;
    double hx = (m[0] * denominator - m[6] * nu) / square, hy = (m[1] * denominator - m[7] * nu) / square;
    double vx = (m[3] * denominator - m[6] * nv) / square, vy = (m[4] * denominator - m[7] * nv) / square;
    const bool cropped = s.crop_x || s.crop_y || s.crop_width != s.width || s.crop_height != s.height;
    const bool lens = s.lens_stages > 0, tap_crop = cropped && !lens && !stabilized;
    const int in_w = s.input_width, in_h = s.input_height;
    const double rx = double(in_w) / s.width, ry = double(in_h) / s.height;
    Sampler p{s, input, output, x, y, 0, 0, 0, 0, 0, 0, rx, ry, error};
    // Tap limits in input pixels (identical to the crop edges at full decode).
    p.left = tap_crop ? int(floor(s.crop_x * rx)) : 0; p.top = tap_crop ? int(floor(s.crop_y * ry)) : 0;
    p.right = tap_crop ? min(in_w, int(ceil((s.crop_x + s.crop_width) * rx))) - 1 : in_w - 1;
    p.bottom = tap_crop ? min(in_h, int(ceil((s.crop_y + s.crop_height) * ry))) - 1 : in_h - 1;
    if (cropped && !s.clamp_border && (u + .5 < s.crop_x || v + .5 < s.crop_y ||
            u + .5 > s.crop_x + s.crop_width || v + .5 > s.crop_y + s.crop_height)) {
        for (int c = 0; c < 3; ++c) p.store(c, 0);
        return;
    }
    if (cropped && s.clamp_border) {
        u = clampd(u, double(s.crop_x), double(s.crop_x + s.crop_width - 1));
        v = clampd(v, double(s.crop_y), double(s.crop_y + s.crop_height - 1));
    }
    // S'(p) = S(p + d): the crop belongs to the stabilized source, so shift after crop handling.
    u += shift_x; v += shift_y;
    if (lens) {
        double corrected[6];
        if (!lens_map(s, u + .5, v + .5, corrected, error)) return;
        u = corrected[0] - .5; v = corrected[1] - .5;
        double a = corrected[2] * hx + corrected[3] * vx, b = corrected[2] * hy + corrected[3] * vy;
        vx = corrected[4] * hx + corrected[5] * vx; vy = corrected[4] * hy + corrected[5] * vy;
        hx = a; hy = b;
    }
    const double fsx = hypot((hx * unwarped[2] + hy * unwarped[4]) * dx, (hx * unwarped[3] + hy * unwarped[5]) * dy);
    const double fsy = hypot((vx * unwarped[2] + vy * unwarped[4]) * dx, (vx * unwarped[3] + vy * unwarped[5]) * dy);
    const double sx = fmax(1., fsx), sy = fmax(1., fsy);
    if (!isfinite(u) || !isfinite(v) || !isfinite(sx) || !isfinite(sy) ||
        sx > (max_taps - 2) / 6. || sy > (max_taps - 2) / 6.) {
        fail(error, FOOTPRINT);
        return;
    }
    // Input-pixel footprint: the full-source footprint scaled to the decoded raster.
    p.sx = fmax(1., fsx * rx); p.sy = fmax(1., fsy * ry);
    if (!s.tca) {
        p.put(u, v, 0, 3);
        return;
    }
    // GBRP planes: 0 green, 1 blue, 2 red; red/blue reuse green's footprint as on the CPU.
    double bu, bv, ru, rv;
    tca_point(s, s.blue, u, v, bu, bv);
    tca_point(s, s.red, u, v, ru, rv);
    p.put(u, v, 0, 1) && p.put(bu, bv, 1, 2) && p.put(ru, rv, 2, 3);
}
