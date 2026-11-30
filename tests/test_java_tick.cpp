#include "java_tick.h"
#include <cassert>
#include <iostream>
int main() {
    using namespace boreal;
    assert(parseJavaTime("1") == 1 && parseJavaTime("10") == 10 && parseJavaTime("20t") == 20);
    assert(parseJavaTime("5s") == 100 && parseJavaTime("1d") == 24000 && parseJavaTime(".5d") == 12000);
    assert(parseJavaTime("0.5") == 1);      // rounds to nearest, min 1
    assert(parseJavaTime("1.4") == 1 && parseJavaTime("1.6") == 2);
    assert(parseJavaTime("24000") == 24000);
    for (const char *v : {"", "stop", "0", "0.4", "-1", "nan", "1e2", "1.2.3", " 1", "1x", "s", "d", "3000000"}) {
        bool bad = false; try { (void)parseJavaTime(v); } catch (const std::exception &) { bad = true; }
        assert(bad);
    }
    assert(parseJavaRate("1") == 1.0f && parseJavaRate("20") == 20.0f && parseJavaRate("10000") == 10000.0f);
    for (const char *v : {"", "0", "0.99", "10000.1", "-5", "abc", "nan", "inf", "1e3"}) {
        bool bad = false; try { (void)parseJavaRate(v); } catch (const std::exception &) { bad = true; }
        assert(bad);
    }
    std::vector<double> s; for (int i = 1; i <= 100; ++i) s.push_back(i);
    assert(percentile(s, 0.50) == 50 && percentile(s, 0.95) == 95 && percentile(s, 0.99) == 99 && percentile({}, 0.5) == 0);
    std::cout << "java_tick checks passed\n";
}
