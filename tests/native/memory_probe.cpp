#include "../../native/memory.hpp"
#include <cerrno>
#include <csignal>
#include <cstring>
#include <sys/mman.h>

int main(int argc, char **argv) {
    if (argc < 2)
        return 2;
    std::string mode = argv[1];
    for (int i = 2; i + 1 < argc; ++i) {
        if (std::string(argv[i]) != "--temporary")
            continue;
        FILE *file = std::fopen(argv[++i], "wbx");
        if (!file)
            return 2;
        std::fputs("incomplete output", file);
        std::fclose(file);
    }
    if (mode.rfind("cgroup-", 0) == 0) {
        try {
            require_gpu_memory_cgroup(128ULL * 1024 * 1024);
        } catch (const std::exception &error) {
            std::fprintf(stderr, "%s\n", error.what());
            return 1;
        }
        if (mode == "cgroup-verify")
            return 0;
        if (mode == "cgroup-wait") {
            std::signal(SIGTERM, SIG_IGN);
            std::puts("frame=1");
            std::fflush(stdout);
            std::this_thread::sleep_for(std::chrono::seconds(5));
            return 3;
        }
    }
    MemoryBudget budget(128ULL * 1024 * 1024, mode == "cpu" ? "cpu" : "cuda");
    size_t bytes = 256ULL * 1024 * 1024;
    bool rss = mode == "rss" || mode == "cgroup-oom";
    void *data =
        mmap(nullptr, bytes, PROT_READ | PROT_WRITE, MAP_ANONYMOUS | (rss ? MAP_SHARED : MAP_PRIVATE), -1, 0);
    if (!rss)
        return data == MAP_FAILED && errno == ENOMEM ? 0 : 1;
    if (data == MAP_FAILED)
        return 2;
    std::memset(data, 1, bytes);
    // Deliberately ignore the stop flag: the real watchdog must terminate this worker.
    std::this_thread::sleep_for(std::chrono::seconds(5));
    return 3;
}
