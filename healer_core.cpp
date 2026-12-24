// Fast helper for Godot Auto-Healer. Prints JSON.
//   healer_core ls <folder>            list sub-folders
//   healer_core context <file> <line>  show the lines around an error
// Build: g++ -std=c++17 -O2 healer_core.cpp -o healer_core
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>
namespace fs = std::filesystem;

static std::string q(const std::string& s) {  // JSON string
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += c; }
        else if (c < 32) { char b[8]; std::snprintf(b, sizeof b, "\\u%04x", c); o += b; }
        else o += c;
    }
    return o + "\"";
}

static bool is_project(const fs::path& p) {
    std::error_code ec;
    return fs::is_regular_file(p / "project.godot", ec);
}

int main(int argc, char** argv) {
    std::string cmd = argc > 1 ? argv[1] : "";
    if (cmd == "ls" && argc == 3) {
        std::error_code ec;
        fs::path p = fs::canonical(argv[2], ec);
        if (ec) return 1;
        std::vector<std::pair<std::string, fs::path>> dirs;
        for (fs::directory_iterator it(p, ec), end; !ec && it != end; it.increment(ec)) {
            std::string name = it->path().filename().string();
            std::error_code e2;
            if (!name.empty() && name[0] != '.' && it->is_directory(e2))
                dirs.push_back({name, it->path()});
        }
        std::sort(dirs.begin(), dirs.end());
        std::cout << "{\"path\":" << q(p.string()) << ",\"parent\":" << q(p.parent_path().string())
                  << ",\"is_project\":" << (is_project(p) ? "true" : "false") << ",\"dirs\":[";
        for (size_t i = 0; i < dirs.size() && i < 500; ++i)
            std::cout << (i ? "," : "") << "{\"name\":" << q(dirs[i].first)
                      << ",\"project\":" << (is_project(dirs[i].second) ? "true" : "false") << "}";
        std::cout << "]}";
        return 0;
    }
    if (cmd == "context" && argc == 4) {
        std::ifstream f(argv[2]);
        if (!f) return 1;
        long want = std::atol(argv[3]), n = 0;
        std::string line, out;
        while (n < want + 3 && std::getline(f, line))
            if (++n >= want - 3) out += std::to_string(n) + ": " + line.substr(0, 200) + "\n";
        std::cout << "{\"text\":" << q(out) << "}";
        return 0;
    }
    return 2;
}
