#pragma once
#include <algorithm>
#include <cmath>
namespace boreal {
// This synchronizes movement abilities, NOT the native player tick pipeline.
inline float playerFactor(float rate, bool enabled, bool frozen, bool sprint, bool window, bool draining) {
    if (!enabled || frozen || sprint || window || draining || !std::isfinite(rate)) return 1.0f;
    return std::clamp(rate / 20.0f, 0.005f, 10.0f);
}
inline float scaledSpeed(float base, float factor) {
    if (factor == 1.0f) return base;
    return std::clamp(base * factor, 0.0f, std::max(1.0f, base));
}
inline bool sameSpeed(float a, float b) { return std::abs(a-b) <= 0.000001f; }
}
