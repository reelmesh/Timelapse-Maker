#include "../../native/resample.hpp"
#include <cstddef>
#include <iostream>
#include <string>
#include <type_traits>

static_assert(sizeof(int) == 4 && sizeof(float) == 4 && sizeof(uint16_t) == 2);
static_assert(std::is_standard_layout_v<Weight> && sizeof(Weight) == 8 && offsetof(Weight, value) == 4);
static_assert(std::is_standard_layout_v<PtmGeometry> && sizeof(PtmGeometry) == 32);

void require(bool condition, const char *message) {
    if (!condition)
        throw std::runtime_error(message);
}
template <class F> void rejects(F operation) {
    try {
        operation();
    } catch (const std::runtime_error &) {
        return;
    }
    throw std::runtime_error("invalid input was accepted");
}
void identity() {
    Axis axis(32768, 32768);
    require(axis.offsets.size() == 32769 && axis.weights.size() == 32768, "identity storage");
    for (int i = 0; i < 32768; ++i)
        require(axis.offsets[i] == i && axis.weights[i].index == i && axis.weights[i].value == 1,
                "identity changed a sample");
    Axis crop(17, 17, 9);
    for (int i = 0; i < 17; ++i)
        require(crop.weights[i].index == i + 9 && crop.weights[i].value == 1, "crop origin lost");
    Axis last(1, 1, std::numeric_limits<int>::max());
    require(last.weights[0].index == std::numeric_limits<int>::max(), "last representable index");
}
void resampling() {
    for (auto sizes : {std::pair{1, 17}, {17, 1}, {17, 103}, {128, 8}, {32768, 2}, {2, 32768}}) {
        const int source = sizes.first, destination = sizes.second, origin = 9;
        Axis axis(source, destination, origin);
        require(axis.offsets.size() == size_t(destination + 1), "offset count");
        require(axis.offsets.front() == 0 && size_t(axis.offsets.back()) == axis.weights.size(),
                "offset bounds");
        for (int x = 0; x < destination; ++x) {
            double total = 0;
            require(axis.offsets[x] < axis.offsets[x + 1], "empty footprint");
            for (int i = axis.offsets[x]; i < axis.offsets[x + 1]; ++i) {
                const auto weight = axis.weights[i];
                require(weight.index >= origin && weight.index < origin + source, "out-of-bounds sample");
                require(std::isfinite(weight.value), "nonfinite weight");
                total += weight.value;
            }
            require(std::abs(total - 1) < 2e-6, "constant image would change brightness");
        }
    }
}
void invalid() {
    for (int value : {0, -1, 32769, std::numeric_limits<int>::max()}) {
        rejects([&] { Axis axis(value, 2); });
        rejects([&] { Axis axis(2, value); });
    }
    rejects([] { Axis axis(2, 2, -1); });
    rejects([] { Axis axis(2, 2, std::numeric_limits<int>::max()); });
    rejects([] { Axis axis(17, 5, std::numeric_limits<int>::max() - 8); });
    validate_geometry({32768, 32768, 0, 0, 32768, 32768, 2, 2});
    for (auto geometry : {PtmGeometry{10, 10, 9, 0, 2, 2, 2, 2},
                          {10, 10, 0, 9, 2, 2, 2, 2},
                          {10, 10, -1, 0, 2, 2, 2, 2},
                          {10, 10, 0, 0, 0, 2, 2, 2},
                          {10, 10, 0, 0, 2, 2, 32769, 2}})
        rejects([&] { validate_geometry(geometry); });
}
int main(int argc, char **argv) {
    try {
        require(argc == 2, "expected identity, resampling or invalid");
        const std::string mode = argv[1];
        if (mode == "identity")
            identity();
        else if (mode == "resampling")
            resampling();
        else if (mode == "invalid")
            invalid();
        else
            throw std::runtime_error("unknown check");
        std::cout << mode << " passed\n";
        return 0;
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
