#include "tick_duration.h"
#include <cassert>
#include <iostream>
int main() {
    using boreal::parseTicks;
    assert(parseTicks("1") == 1);
    assert(parseTicks("2") == 2);
    assert(parseTicks("10") == 10);
    assert(parseTicks("1000") == 1000);
    assert(parseTicks("20t") == 20);
    assert(parseTicks("5s") == 100);
    assert(parseTicks("0.5s") == 10);
    assert(parseTicks("0.25d") == 6000);
    assert(parseTicks("10000") == 10000);
    for (const char *v : {"", "stop", "0", "-1", "1d", "10001", "nan", "1e2", "1.2.3", " 1", "1x"}) {
        bool failed = false;
        try { (void)parseTicks(v); } catch (const std::exception &) { failed = true; }
        assert(failed);
    }
    std::cout << "Duration-parser checks passed.\n";
}
