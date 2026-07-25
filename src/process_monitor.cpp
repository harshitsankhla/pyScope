#include "process_monitor.hpp"

#include <chrono>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <thread>

#include <sys/wait.h>
#include <unistd.h>

#if defined(__APPLE__)
#include <libproc.h>
#elif defined(__linux__)
#include <string>
#endif

uint64_t process_rss_bytes(int pid) {
#if defined(__APPLE__)
  proc_taskinfo ti{};
  int ret = proc_pidinfo(pid, PROC_PIDTASKINFO, 0, &ti, sizeof(ti));
  if (ret <= 0) {
    return 0;
  }
  return static_cast<uint64_t>(ti.pti_resident_size);
#elif defined(__linux__)
  std::string path = "/proc/" + std::to_string(pid) + "/status";
  std::ifstream in(path);
  if (!in) {
    return 0;
  }
  std::string key;
  while (in >> key) {
    if (key == "VmRSS:") {
      uint64_t kb = 0;
      in >> kb;
      return kb * 1024ULL;
    }
    std::string rest;
    std::getline(in, rest);
  }
  return 0;
#else
  (void)pid;
  return 0;
#endif
}

static void write_metrics(const std::string& path, uint64_t peak_rss) {
  if (path.empty()) {
    return;
  }
  std::ofstream out(path);
  if (!out) {
    return;
  }
  out << "{\n  \"peak_rss_bytes\": " << peak_rss << "\n}\n";
}

MonitorResult run_and_monitor(const std::vector<std::string>& argv,
                              const std::string& metrics_path,
                              int poll_ms) {
  MonitorResult result;
  if (argv.empty()) {
    return result;
  }

  pid_t pid = fork();
  if (pid < 0) {
    std::perror("fork");
    return result;
  }

  if (pid == 0) {
    std::vector<char*> cargv;
    cargv.reserve(argv.size() + 1);
    for (const auto& s : argv) {
      cargv.push_back(const_cast<char*>(s.c_str()));
    }
    cargv.push_back(nullptr);
    execvp(cargv[0], cargv.data());
    std::perror("execvp");
    _exit(127);
  }

  uint64_t peak = 0;
  int status = 0;
  while (true) {
    uint64_t rss = process_rss_bytes(static_cast<int>(pid));
    if (rss > peak) {
      peak = rss;
    }
    pid_t r = waitpid(pid, &status, WNOHANG);
    if (r == pid) {
      break;
    }
    if (r < 0) {
      std::perror("waitpid");
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(poll_ms));
  }

  result.peak_rss_bytes = peak;
  write_metrics(metrics_path, peak);

  if (WIFEXITED(status)) {
    result.exit_code = WEXITSTATUS(status);
  } else if (WIFSIGNALED(status)) {
    result.exit_code = 128 + WTERMSIG(status);
  }
  return result;
}
