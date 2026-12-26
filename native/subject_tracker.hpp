#pragma once
// Direct matches against a fixed reference avoid integrating a hand, a camera bump
// or a failed match into the rest of the sequence. Only sparse evidence leaves the worker.
#include "exposure.hpp"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <vector>

namespace subject {
using Box = std::array<int, 4>;
using Matrix = std::array<double, 9>;
constexpr int max_side = 1536;
constexpr int capacity = 120;
constexpr int stride = capacity * 5 * sizeof(double);
constexpr int radius = 5;

inline void validate(const Matrix &m, int width, int height) {
    for (double coefficient : m)
        if (!std::isfinite(coefficient) || std::abs(coefficient)>65536)
            throw std::runtime_error("Invalid Stabilize transform value");
    const double det=m[0]*(m[4]*m[8]-m[5]*m[7])-m[1]*(m[3]*m[8]-m[5]*m[6])+m[2]*(m[3]*m[7]-m[4]*m[6]);
    if (m[8]!=1 || det<.05 || det>20)
        throw std::runtime_error("Unstable Stabilize transform");
    for (double x : {0., double(width)}) for (double y : {0., double(height)}) {
        const double denominator=m[6]*x+m[7]*y+m[8];
        if (denominator < .25 || denominator > 4)
            throw std::runtime_error("Stabilize projection crosses the source frame");
    }
}

class Curve {
    std::ifstream input;
    uint32_t first=0;
    int w=0, h=0;

    Matrix next() {
        uint8_t bytes[72];
        if (!input.read(reinterpret_cast<char *>(bytes), sizeof(bytes)))
            throw std::runtime_error("Incomplete Stabilize transform");
        Matrix result;
        for (size_t j=0; j<result.size(); ++j) result[j]=exposure::get_double(bytes+8*j);
        validate(result, w, h);
        return result;
    }

  public:
    exposure::Curve translation;
    bool advanced() const { return input.is_open(); }

    void open(const std::filesystem::path &path, uint32_t start, uint32_t frames, int width, int height) {
        if (!std::filesystem::is_regular_file(path))
            throw std::runtime_error("Stabilize file must be regular");
        input.open(path, std::ios::binary);
        uint8_t header[16];
        if (!input.read(reinterpret_cast<char *>(header), sizeof(header)))
            throw std::runtime_error("Invalid stabilize header");
        if (!std::memcmp(header,"PTMSTAB1",8)) {
            input.close();
            translation.open(path,start,frames,true);
            return;
        }
        first=start; w=width; h=height;
        uint32_t count=exposure::get32(header+8);
        if (std::memcmp(header,"PTMSTAB2",8) || exposure::get32(header+12)!=72 ||
                count>exposure::max_frames || uint64_t(start)+frames>count ||
                std::filesystem::file_size(path)!=16+uint64_t(count)*72)
            throw std::runtime_error("Invalid stabilize header or frame count");
        input.seekg(16+uint64_t(start)*72);
        for (uint32_t i=0; i<frames; ++i) next();
    }

    Matrix read(uint32_t index) {
        input.clear();
        input.seekg(16+(uint64_t(first)+index)*72);
        return next();
    }
};

struct Level {
    int w, h;
    std::vector<float> values;
    Level(int width, int height) : w(width), h(height), values(size_t(w)*h) {}
    float at(int x, int y) const { return values[size_t(y)*w+x]; }
    float at(double x, double y) const {
        int i = int(x), j = int(y);
        double a = x-i, b = y-j;
        return float((1-b)*((1-a)*at(i,j) + a*at(i+1,j)) + b*((1-a)*at(i,j+1) + a*at(i+1,j+1)));
    }
    bool inside(double x, double y, int margin) const {
        return x >= margin && y >= margin && x < w-margin && y < h-margin;
    }
};
using Pyramid = std::vector<Level>;

inline Pyramid pyramid(Level input) {
    Pyramid levels;
    levels.emplace_back(std::move(input));
    while (std::min(levels.back().w, levels.back().h) >= 48 && levels.size() < 5) {
        const auto &last = levels.back();
        Level smaller(last.w/2, last.h/2);
        for (int y=0; y<smaller.h; ++y)
            for (int x=0; x<smaller.w; ++x)
                smaller.values[size_t(y)*smaller.w+x] = .25f*(last.at(2*x,2*y)+last.at(2*x+1,2*y)+
                    last.at(2*x,2*y+1)+last.at(2*x+1,2*y+1));
        levels.emplace_back(std::move(smaller));
    }
    return levels;
}

struct Raster {
    int width, height, pitch, w, h, ox, oy;
    Raster(int width, int height) : width(width), height(height),
        pitch((std::max(width,height)+max_side-1)/max_side), w(width/pitch), h(height/pitch),
        ox((width - w*pitch)/2), oy((height - h*pitch)/2) {
        if (w < 24 || h < 24) throw std::runtime_error("Subject tracking needs at least 24 pixels on each reduced axis");
    }
    uint32_t size() const { return 8 + w*h*2; }

    std::vector<uint8_t> reduce(const AVFrame *frame) const {
        if (frame->format != AV_PIX_FMT_RGB48BE || frame->width != width || frame->height != height)
            throw std::runtime_error("Subject tracking source dimensions or format changed");
        std::vector<uint8_t> output(size());
        exposure::put32(output.data(), width);
        exposure::put32(output.data()+4, height);
        for (int y=0; y<h; ++y) {
            for (int x=0; x<w; ++x) {
                uint64_t value = 0;
                for (int j=0; j<pitch; ++j) {
                    const uint8_t *p = frame->data[0] + size_t(oy + y*pitch + j)*frame->linesize[0] + (ox + x*pitch)*6;
                    for (int i=0; i<pitch; ++i, p+=6)
                        value += 27*((p[0]<<8) | p[1]) + 92*((p[2]<<8) | p[3]) + 9*((p[4]<<8) | p[5]);
                }
                const uint16_t code = uint16_t(value / (128*pitch*pitch));
                output[8+2*(y*w+x)] = uint8_t(code);
                output[9+2*(y*w+x)] = uint8_t(code >> 8);
            }
        }
        return output;
    }

    Pyramid load(const std::vector<uint8_t> &data) const {
        if (data.size() != size() || exposure::get32(data.data()) != uint32_t(width) ||
                exposure::get32(data.data()+4) != uint32_t(height))
            throw std::runtime_error("Subject tracking reference does not match the source");
        Level level(w,h);
        for (int i=0; i<w*h; ++i)
            level.values[i] = float(data[8+2*i] | (data[9+2*i]<<8)) / 257.f;
        return pyramid(std::move(level));
    }
};

inline uint64_t bytes() {
    // Two float pyramids (< 4/3 frames each), reduction scratch and reference transport.
    return uint64_t(max_side)*max_side*16 + 1024*1024;
}

struct Point { int x, y; };

inline double corner(const Level &level, int x, int y) {
    double a=0, b=0, d=0;
    for (int j=y-2; j<=y+2; ++j) for (int i=x-2; i<=x+2; ++i) {
        const double gx=level.at(i+1,j)-level.at(i-1,j), gy=level.at(i,j+1)-level.at(i,j-1);
        a+=gx*gx; b+=gx*gy; d+=gy*gy;
    }
    return (a+d-std::hypot(a-d, 2*b)) / 2;
}

inline double score(const Level &a, const Level &b, int x, int y, int u, int v) {
    if (!b.inside(u,v,radius)) return -2;
    constexpr int n = (2*radius+1)*(2*radius+1);
    double aa=0, ab=0, bb=0, sa=0, sb=0;
    for (int j=-radius; j<=radius; ++j) for (int i=-radius; i<=radius; ++i) {
        const double p=a.at(x+i,y+j), q=b.at(u+i,v+j);
        sa+=p; sb+=q; aa+=p*p; ab+=p*q; bb+=q*q;
    }
    aa-=sa*sa/n; bb-=sb*sb/n;
    return aa > n*.1 && bb > n*.1 ? (ab-sa*sb/n)/std::sqrt(aa*bb) : -2;
}

// Refine an integer correlation peak using the local image gradients, removing
// brightness and contrast differences from the residual before each iteration.
inline double refine(const Level &a, const Level &b, int x, int y, double &u, double &v) {
    constexpr int n = (2*radius+1)*(2*radius+1);
    for (int k=0; k<=6; ++k) {
        if (!b.inside(u,v,radius+2)) return -2;
        double aa=0, ab=0, bb=0, sa=0, sb=0;
        double xx=0, xy=0, yy=0, ax=0, ay=0, bx=0, by=0, sx=0, sy=0;
        for (int j=-radius; j<=radius; ++j) for (int i=-radius; i<=radius; ++i) {
            double p=a.at(x+i,y+j), q=b.at(u+i,v+j);
            const double gx=.5*(b.at(u+i+1,v+j)-b.at(u+i-1,v+j));
            const double gy=.5*(b.at(u+i,v+j+1)-b.at(u+i,v+j-1));
            sa+=p; sb+=q; aa+=p*p; ab+=p*q; bb+=q*q;
            xx+=gx*gx; xy+=gx*gy; yy+=gy*gy;
            sx+=gx; sy+=gy; ax+=p*gx; ay+=p*gy; bx+=q*gx; by+=q*gy;
        }
        aa-=sa*sa/n; bb-=sb*sb/n; ab-=sa*sb/n;
        double det=xx*yy-xy*xy;
        if (aa < n*.1 || bb < n*.1 || det < 1e-5 || ab <= 0) return -2;
        double ratio=std::sqrt(bb/aa);
        double dx=(ax-sa*sx/n)*ratio-(bx-sb*sx/n), dy=(ay-sa*sy/n)*ratio-(by-sb*sy/n);
        double du=(yy*dx-xy*dy)/det, dv=(xx*dy-xy*dx)/det;
        if (k==6 || du*du+dv*dv < 1e-5) return ab/std::sqrt(aa*bb);
        u+=std::clamp(du,-.35,.35); v+=std::clamp(dv,-.35,.35);
    }
    return -2;
}

class Tracker {
    Raster raster;
    Pyramid reference;
    std::vector<Point> features;
    std::vector<Box> masks;

    bool excluded(double x, double y) const {
        int margin = radius * raster.pitch;
        for (const auto &box : masks)
            if (x >= box[0]-margin && x < box[0]+box[2]+margin &&
                    y >= box[1]-margin && y < box[1]+box[3]+margin) return true;
        return false;
    }

    void select(const Box &box, int nx, int ny) {
        const auto &a=reference[0];
        auto left = [&](int i) { return (box[0] + i*box[2]/nx - raster.ox) / raster.pitch; };
        auto top = [&](int j) { return (box[1] + j*box[3]/ny - raster.oy) / raster.pitch; };
        const int border=radius+2;
        for (int j=0; j<ny; ++j) for (int i=0; i<nx; ++i) {
            double best=20.;
            Point choice{};
            int y0=std::max(top(j),top(0)+border), y1=std::min(top(j+1),top(ny)-border);
            int x0=std::max(left(i),left(0)+border), x1=std::min(left(i+1),left(nx)-border);
            for (int y=y0; y<y1; y+=2) for (int x=x0; x<x1; x+=2) {
                if (!a.inside(x,y,border) || excluded(source_x(x), source_y(y))) continue;
                double strength=corner(a,x,y);
                if (strength > best) { best=strength; choice={x,y}; }
            }
            if (best<=20.) continue;
            bool duplicate=false;
            for (Point p : features)
                if (std::abs(p.x-choice.x)<5 && std::abs(p.y-choice.y)<5) { duplicate=true; break; }
            if (!duplicate && features.size()<capacity) features.push_back(choice);
        }
    }

    double source_x(double x) const { return raster.ox + (x+.5)*raster.pitch; }
    double source_y(double y) const { return raster.oy + (y+.5)*raster.pitch; }

  public:
    Tracker(int width, int height, const std::filesystem::path &path, const std::vector<Box> &areas,
            std::vector<Box> exclusions) : raster(width,height), masks(std::move(exclusions)) {
        auto check = [&](const Box &box) {
            if (box[0]<0 || box[1]<0 || box[2]<16 || box[3]<16 || box[0]+box[2]>width || box[1]+box[3]>height)
                throw std::runtime_error("Stabilize tracking area is outside the photograph");
        };
        for (auto box : masks) check(box);
        if (!std::filesystem::is_regular_file(path) || std::filesystem::file_size(path) != 16+raster.size())
            throw std::runtime_error("Invalid motion reference file");
        std::ifstream input(path,std::ios::binary);
        uint8_t header[16];
        std::vector<uint8_t> data(raster.size());
        if (!input.read(reinterpret_cast<char *>(header),16) || std::memcmp(header,"PTMGRID1",8) ||
                exposure::get32(header+8)!=1 || exposure::get32(header+12)!=raster.size() ||
                !input.read(reinterpret_cast<char *>(data.data()), data.size()))
            throw std::runtime_error("Invalid motion reference");
        reference=raster.load(data);
        for (auto box : areas) {
            check(box);
            int columns = areas.size()==1 ? 12 : areas.size()==2 ? 10 : areas.size()==3 ? 8 : 6;
            select(box, columns, capacity / (columns*int(areas.size())));
        }
        if (features.size()<6)
            throw std::runtime_error("Too few stable detail points. Enlarge the tracking area or use Translation");
    }

    std::array<uint8_t, stride> measure(const AVFrame *frame) const {
        auto current=raster.load(raster.reduce(frame));
        std::array<uint8_t, stride> result{};
        for (size_t i=0; i<features.size(); ++i) {
            const auto p=features[i];
            int dx=0, dy=0, last=-1;
            double quality=-2;
            for (int k=int(current.size())-1; k>=0; --k) {
                const auto &a=reference[k], &b=current[k];
                int x=p.x>>k, y=p.y>>k;
                if (!a.inside(x,y,radius)) continue;
                int search = last==-1 ? 6 : 2;
                if (last!=-1) { dx*=2; dy*=2; }
                int best_x=dx, best_y=dy;
                quality=score(a,b,x,y,x,y);
                if (quality>=.999999) { dx=dy=0; last=k; continue; }
                best_x=best_y=0;
                for (int v=dy-search; v<=dy+search; ++v) for (int u=dx-search; u<=dx+search; ++u) {
                    double corr=score(a,b,x,y,x+u,y+v);
                    if (corr>quality) { best_x=u; best_y=v; quality=corr; }
                }
                dx=best_x; dy=best_y; last=k;
            }
            double u=p.x+dx, v=p.y+dy;
            if (quality>.25) quality=refine(reference[0],current[0],p.x,p.y,u,v);
            if (quality<.63 || excluded(source_x(u),source_y(v))) continue;
            double values[] = {source_x(p.x), source_y(p.y), source_x(u), source_y(v), std::min(1.,quality)};
            for (int c=0; c<5; ++c) exposure::put_double(result.data()+40*i+8*c, values[c]);
        }
        return result;
    }
};
} // namespace subject
