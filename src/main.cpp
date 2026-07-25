#include "process_monitor.hpp"

#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <string>
#include <vector>

#include <unistd.h>

namespace fs = std::filesystem;

static void usage(const char* argv0) {
  std::cerr
      << "TraceLens — profile program execution and emit JSON\n\n"
      << "Usage:\n"
      << "  " << argv0 << " run [options] -- <command> [args...]\n\n"
      << "Options:\n"
      << "  --mode fast|detailed     Fidelity mode (default: fast)\n"
      << "  --output PATH            Write JSON report to PATH\n"
      << "  --python PATH            Python interpreter (default: python3)\n"
      << "  --project-root PATH      App code root (default: entry script directory)\n"
      << "  --exclude-dir LIST      Comma-separated dirs under project root to\n"
      << "                          treat as non-app (e.g. test_scripts,tests)\n"
      << "  -h, --help               Show help\n\n"
      << "Examples:\n"
      << "  " << argv0 << " run --mode detailed --output report.json -- python3 app/main.py\n"
      << "  " << argv0 << " run --project-root app --exclude-dir tests -- python3 -m app.main\n";
}

static std::string detect_python_package_root(const fs::path& exe_path) {
  std::vector<fs::path> candidates = {
      exe_path.parent_path() / "python",
      exe_path.parent_path().parent_path() / "python",
      fs::current_path() / "python",
      exe_path.parent_path().parent_path(),
  };
  for (const auto& c : candidates) {
    if (fs::exists(c / "tracelens" / "runner.py")) {
      return c.string();
    }
  }
  return {};
}

static bool is_python_invoker(const std::string& cmd) {
  fs::path p(cmd);
  std::string base = p.filename().string();
  return base == "python" || base == "python3" || base.rfind("python3.", 0) == 0 ||
         base.rfind("python2.", 0) == 0;
}

static void append_runner_common(std::vector<std::string>& child_argv,
                                 const std::string& mode,
                                 const std::string& output,
                                 const std::string& metrics_path,
                                 const std::string& project_root,
                                 const std::string& exclude_dir) {
  child_argv.push_back("-m");
  child_argv.push_back("tracelens.runner");
  child_argv.push_back("--mode");
  child_argv.push_back(mode);
  if (!output.empty()) {
    child_argv.push_back("--output");
    child_argv.push_back(output);
  }
  child_argv.push_back("--metrics-file");
  child_argv.push_back(metrics_path);
  if (!project_root.empty()) {
    child_argv.push_back("--project-root");
    child_argv.push_back(project_root);
  }
  if (!exclude_dir.empty()) {
    child_argv.push_back("--exclude-dir");
    child_argv.push_back(exclude_dir);
  }
}

int main(int argc, char** argv) {
  if (argc < 2) {
    usage(argv[0]);
    return 2;
  }

  std::string sub = argv[1];
  if (sub == "-h" || sub == "--help" || sub == "help") {
    usage(argv[0]);
    return 0;
  }
  if (sub != "run") {
    std::cerr << "tracelens: unknown command '" << sub << "' (try 'run')\n";
    usage(argv[0]);
    return 2;
  }

  std::string mode = "fast";
  std::string output;
  std::string python = "python3";
  std::string project_root;
  std::string exclude_dir;
  std::vector<std::string> command;

  int i = 2;
  for (; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--") {
      ++i;
      break;
    }
    if (a == "--mode" && i + 1 < argc) {
      mode = argv[++i];
      if (mode != "fast" && mode != "detailed") {
        std::cerr << "tracelens: --mode must be fast or detailed\n";
        return 2;
      }
    } else if (a == "--output" && i + 1 < argc) {
      output = argv[++i];
    } else if (a == "--python" && i + 1 < argc) {
      python = argv[++i];
    } else if (a == "--project-root" && i + 1 < argc) {
      project_root = argv[++i];
    } else if (a == "--exclude-dir" && i + 1 < argc) {
      exclude_dir = argv[++i];
    } else if (a == "-h" || a == "--help") {
      usage(argv[0]);
      return 0;
    } else {
      std::cerr << "tracelens: unknown option: " << a << "\n";
      usage(argv[0]);
      return 2;
    }
  }
  for (; i < argc; ++i) {
    command.emplace_back(argv[i]);
  }
  if (command.empty()) {
    std::cerr << "tracelens: missing command after --\n";
    usage(argv[0]);
    return 2;
  }

  fs::path exe_path;
  try {
    exe_path = fs::canonical(argv[0]);
  } catch (...) {
    exe_path = fs::absolute(argv[0]);
  }
  std::string pkg_root = detect_python_package_root(exe_path);
  if (pkg_root.empty()) {
    if (const char* env = std::getenv("TRACELENS_PYTHONPATH")) {
      pkg_root = env;
    }
  }
  if (pkg_root.empty() || !fs::exists(fs::path(pkg_root) / "tracelens" / "runner.py")) {
    std::cerr << "tracelens: could not find python/tracelens package near binary.\n"
              << "Set TRACELENS_PYTHONPATH to the directory containing the tracelens package.\n";
    return 2;
  }

  std::string metrics_path = output.empty()
                                 ? std::string("/tmp/tracelens_metrics_") + std::to_string(getpid()) + ".json"
                                 : output + ".native_metrics.json";

  std::vector<std::string> child_argv;
  if (is_python_invoker(command[0]) && command.size() >= 2) {
    size_t idx = 1;
    bool module_mode = false;
    std::string module_name;
    while (idx < command.size() && !command[idx].empty() && command[idx][0] == '-' &&
           command[idx] != "-") {
      if (command[idx] == "-c") {
        std::cerr << "tracelens: python -c is not supported; pass a script or -m module.\n";
        return 2;
      }
      if (command[idx] == "-m") {
        if (idx + 1 >= command.size()) {
          std::cerr << "tracelens: -m requires a module name\n";
          return 2;
        }
        module_mode = true;
        module_name = command[idx + 1];
        idx += 2;
        break;
      }
      // skip interpreter flags like -u -O -B
      ++idx;
    }

    child_argv.push_back(command[0]);
    append_runner_common(child_argv, mode, output, metrics_path, project_root, exclude_dir);

    if (module_mode) {
      child_argv.push_back("--module");
      child_argv.push_back(module_name);
      child_argv.push_back("--");
      for (size_t j = idx; j < command.size(); ++j) {
        child_argv.push_back(command[j]);
      }
    } else {
      if (idx >= command.size()) {
        std::cerr << "tracelens: no script path found in command\n";
        return 2;
      }
      std::string script = command[idx];
      child_argv.push_back(script);
      child_argv.push_back("--");
      for (size_t j = idx + 1; j < command.size(); ++j) {
        child_argv.push_back(command[j]);
      }
    }
  } else if (command.size() >= 1 && command[0].size() > 3 &&
             command[0].substr(command[0].size() - 3) == ".py") {
    std::string script = command[0];
    child_argv.push_back(python);
    append_runner_common(child_argv, mode, output, metrics_path, project_root, exclude_dir);
    child_argv.push_back(script);
    child_argv.push_back("--");
    for (size_t j = 1; j < command.size(); ++j) {
      child_argv.push_back(command[j]);
    }
  } else {
    std::cerr << "tracelens: supports Python scripts and python -m modules. Example:\n"
              << "  tracelens run -- python3 myscript.py\n"
              << "  tracelens run --project-root app -- python3 -m app.main\n";
    return 2;
  }

  std::string pythonpath = pkg_root;
  if (const char* existing = std::getenv("PYTHONPATH")) {
    pythonpath += ":";
    pythonpath += existing;
  }
  setenv("PYTHONPATH", pythonpath.c_str(), 1);
  setenv("TRACELENS_MODE", mode.c_str(), 1);
  if (!output.empty()) {
    setenv("TRACELENS_OUTPUT", output.c_str(), 1);
  }
  setenv("TRACELENS_METRICS_FILE", metrics_path.c_str(), 1);
  if (!project_root.empty()) {
    setenv("TRACELENS_PROJECT_ROOT", project_root.c_str(), 1);
  }
  if (!exclude_dir.empty()) {
    setenv("TRACELENS_EXCLUDE_DIR", exclude_dir.c_str(), 1);
  }

  MonitorResult mon = run_and_monitor(child_argv, metrics_path, 50);

  if (!output.empty() && mon.peak_rss_bytes > 0) {
    if (!merge_peak_rss(output, mon.peak_rss_bytes)) {
      std::cerr << "tracelens: warning: could not merge peak RSS into report\n";
    }
  }

  if (!metrics_path.empty() && !std::getenv("TRACELENS_KEEP_METRICS")) {
    std::error_code ec;
    fs::remove(metrics_path, ec);
  }
  return mon.exit_code < 0 ? 1 : mon.exit_code;
}
