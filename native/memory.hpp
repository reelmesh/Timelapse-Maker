#pragma once
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <fcntl.h>
#include <fstream>
#include <mutex>
#include <stdexcept>
#include <string>
#include <sys/resource.h>
#include <sys/vfs.h>
#include <linux/magic.h>
#include <thread>
#include <unistd.h>

inline std::atomic<bool> memory_exceeded{false};

inline void require_gpu_memory_cgroup(uint64_t budget) {
    struct statfs filesystem{};
    if (statfs("/sys/fs/cgroup", &filesystem) || filesystem.f_type != CGROUP2_SUPER_MAGIC)
        throw std::runtime_error("GPU processing/encoding requires a verified cgroup memory limit on the kernel cgroup2 filesystem");
    std::ifstream membership("/proc/self/cgroup");
    std::string line;
    while (std::getline(membership, line)) {
        if (line.rfind("0::/", 0) != 0)
            continue;
        const auto directory = "/sys/fs/cgroup" + line.substr(3);
        uint64_t maximum = 0, swap = 0, group = 0;
        if ((std::ifstream(directory + "/memory.max") >> maximum) && maximum && maximum <= budget &&
            (std::ifstream(directory + "/memory.swap.max") >> swap) && swap == 0 &&
            (std::ifstream(directory + "/memory.oom.group") >> group) && group == 1) {
            std::fprintf(stderr, "memory_cgroup=v2 max=%llu swap=0 oom_group=1\n",
                         static_cast<unsigned long long>(maximum));
            return;
        }
        break;
    }
    throw std::runtime_error(
        "GPU processing/encoding requires a verified cgroup memory limit; launch through the application runner "
        "on a systemd user session, or select CPU processing and a software encoder");
}

// Linux worker limits; the parent owns temporary-file cleanup after a forced exit.
class MemoryBudget {
    int statm_ = -1;
    uint64_t page_ = 0, budget_ = 0;
    std::mutex mutex_;
    std::condition_variable wake_;
    bool stopped_ = false;
    std::thread watcher_;

    uint64_t usage(bool resident) const {
        char text[128]{};
        unsigned long long pages = 0, rss = 0;
        auto size = pread(statm_, text, sizeof(text) - 1, 0);
        if (size <= 0 || std::sscanf(text, "%llu %llu", &pages, &rss) != 2)
            throw std::runtime_error("cannot read worker memory usage");
        return (resident ? rss : pages) * page_;
    }

  public:
    MemoryBudget(uint64_t bytes, const std::string &backend) : budget_(bytes) {
        page_ = sysconf(_SC_PAGESIZE);
        statm_ = open("/proc/self/statm", O_RDONLY | O_CLOEXEC);
        if (statm_ < 0)
            throw std::runtime_error("cannot enforce worker memory budget");
        try {
#ifndef PTM_SANITIZED
            bool cpu = backend == "cpu";
            if (cpu && usage(false) > budget_)
                throw std::runtime_error("memory budget is smaller than worker startup address space");
            struct rlimit limit;
            int resource = cpu ? RLIMIT_AS : RLIMIT_DATA;
            if (getrlimit(resource, &limit))
                throw std::runtime_error("cannot read memory limit");
            limit.rlim_cur = std::min<rlim_t>(limit.rlim_cur, budget_);
            if (setrlimit(resource, &limit))
                throw std::runtime_error("cannot enforce memory budget");
#endif
            usage(true);
            watcher_ = std::thread([this] {
                std::unique_lock<std::mutex> lock(mutex_);
                while (!wake_.wait_for(lock, std::chrono::milliseconds(50), [this] { return stopped_; })) {
                    bool failed = false;
                    try {
                        failed = usage(true) > budget_;
                    } catch (...) {
                        failed = true;
                    }
                    if (!failed)
                        continue;
                    memory_exceeded.store(true);
                    const char message[] = "worker memory budget exceeded or accounting unavailable\n";
                    (void)write(STDERR_FILENO, message, sizeof(message) - 1);
                    if (!wake_.wait_for(lock, std::chrono::seconds(2), [this] { return stopped_; }))
                        std::_Exit(137);
                    return;
                }
            });
        } catch (...) {
            close(statm_);
            throw;
        }
    }
    ~MemoryBudget() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            stopped_ = true;
        }
        wake_.notify_one();
        if (watcher_.joinable())
            watcher_.join();
        close(statm_);
    }
};
