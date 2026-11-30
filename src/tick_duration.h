#pragma once
#include <cmath>
#include <stdexcept>
#include <string>
#include <string_view>

namespace boreal {
// This preview intentionally retains a 10,000-tick safety cap.
inline int parseTicks(std::string_view input) {
    if (input.empty()) throw std::invalid_argument("duration");
    double multiplier = 1;
    switch (input.back()) {
        case 't': input.remove_suffix(1); break;
        case 's': input.remove_suffix(1); multiplier = 20; break;
        case 'd': input.remove_suffix(1); multiplier = 24000; break;
        default: break;
    }
    if (input.empty()) throw std::invalid_argument("duration");
    bool digit = false, dot = false;
    for (char c : input) {
        if (c >= '0' && c <= '9') digit = true;
        else if (c == '.' && !dot) dot = true;
        else throw std::invalid_argument("duration");
    }
    if (!digit) throw std::invalid_argument("duration");
    const double n = std::stod(std::string(input)) * multiplier;
    if (!std::isfinite(n) || n < 0.5 || n >= 10000.5) throw std::invalid_argument("duration");
    return static_cast<int>(std::floor(n + 0.5));
}
}
