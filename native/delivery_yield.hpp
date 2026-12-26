#pragma once
#include <chrono>
#include <cstdlib>
#include <limits>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>

namespace delivery_yield {
// One inherited byte. The GUI can request a short yield only between frames.
// A missing descriptor, including all CLI and preview workers, costs no I/O.
inline void checkpoint() {
    static const int fd = [] {
        const char *text = std::getenv("TIMELAPSE_YIELD_FD");
        if (!text || !*text) return -1;
        char *end = nullptr;
        const long value = std::strtol(text, &end, 10);
        if (*end || value < 3 || value > std::numeric_limits<int>::max()) return -1;
        struct stat st{};
        if (fstat(static_cast<int>(value), &st) || !S_ISREG(st.st_mode) || st.st_size != 1) return -1;
        return static_cast<int>(value);
    }();
    if (fd < 0) return;
    unsigned char state = 0;
    if (pread(fd, &state, 1, 0) != 1) return;
    if (state == 1 || state == 2)
        std::this_thread::sleep_for(std::chrono::milliseconds(state == 1 ? 18 : 54));
}
}
