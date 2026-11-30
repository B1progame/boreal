#pragma once
// Pure helpers that mirror Java Edition's /tick command semantics (1.20.3+).
#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>
namespace boreal {
// <time>: float with optional unit t (default), s = 20 ticks, d = 24000 ticks. Rounded to nearest tick, minimum 1.
inline int parseJavaTime(std::string_view in, int maxTicks = 2000000) {
    if (in.empty()) throw std::invalid_argument("time");
    double mult = 1;
    switch (in.back()) {
        case 't': in.remove_suffix(1); break;
        case 's': in.remove_suffix(1); mult = 20; break;
        case 'd': in.remove_suffix(1); mult = 24000; break;
        default: break;
    }
    if (in.empty()) throw std::invalid_argument("time");
    bool digit = false, dot = false;
    for (char c : in) {
        if (c >= '0' && c <= '9') digit = true;
        else if (c == '.' && !dot) dot = true;
        else throw std::invalid_argument("time");
    }
    if (!digit) throw std::invalid_argument("time");
    const double n = std::floor(std::stod(std::string(in)) * mult + 0.5);
    if (!std::isfinite(n) || n < 1 || n > maxTicks) throw std::invalid_argument("time");
    return static_cast<int>(n);
}
// <rate>: single-precision float, 1.0 .. 10000.0 inclusive.
inline float parseJavaRate(std::string_view in) {
    if (in.empty()) throw std::invalid_argument("rate");
    bool digit = false, dot = false;
    for (char c : in) {
        if (c >= '0' && c <= '9') digit = true;
        else if (c == '.' && !dot) dot = true;
        else throw std::invalid_argument("rate");
    }
    if (!digit) throw std::invalid_argument("rate");
    const float r = std::stof(std::string(in));
    if (!std::isfinite(r) || r < 1.0f || r > 10000.0f) throw std::invalid_argument("rate");
    return r;
}
// Nearest-rank percentile of a sample (milliseconds). p in [0,1].
inline double percentile(std::vector<double> v, double p) {
    if (v.empty()) return 0.0;
    std::sort(v.begin(), v.end());
    const auto idx = static_cast<std::size_t>(std::clamp(std::ceil(p * v.size()) - 1.0, 0.0, static_cast<double>(v.size() - 1)));
    return v[idx];
}
}
