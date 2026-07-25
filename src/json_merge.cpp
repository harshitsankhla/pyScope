#include <fstream>
#include <iostream>
#include <regex>
#include <sstream>
#include <string>

// Inject or replace "peak_rss_bytes" in a TraceLens JSON report.
// Minimal string-based merge to avoid a JSON library dependency.
bool merge_peak_rss(const std::string& report_path, uint64_t peak_rss) {
  std::ifstream in(report_path);
  if (!in) {
    return false;
  }
  std::stringstream buffer;
  buffer << in.rdbuf();
  std::string text = buffer.str();
  in.close();

  std::regex re("\"peak_rss_bytes\"\\s*:\\s*(null|\\d+)");
  std::string replacement = "\"peak_rss_bytes\": " + std::to_string(peak_rss);
  if (std::regex_search(text, re)) {
    text = std::regex_replace(text, re, replacement);
  } else {
    // insert into summary if possible
    std::regex summary_re("(\"summary\"\\s*:\\s*\\{)");
    if (std::regex_search(text, summary_re)) {
      text = std::regex_replace(text, summary_re, "$1\n    \"peak_rss_bytes\": " + std::to_string(peak_rss) + ",");
    } else {
      return false;
    }
  }

  std::ofstream out(report_path);
  if (!out) {
    return false;
  }
  out << text;
  if (!text.empty() && text.back() != '\n') {
    out << '\n';
  }
  return true;
}
