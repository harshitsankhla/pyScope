#pragma once

#include <cstdint>
#include <string>
#include <vector>

struct MonitorResult {
  int exit_code = -1;
  uint64_t peak_rss_bytes = 0;
};

// Poll a child process for peak RSS until it exits.
MonitorResult run_and_monitor(const std::vector<std::string>& argv,
                              const std::string& metrics_path,
                              int poll_ms = 50);

uint64_t process_rss_bytes(int pid);
bool merge_peak_rss(const std::string& report_path, uint64_t peak_rss);
