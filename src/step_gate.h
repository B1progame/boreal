#pragma once
#include <cstdint>
namespace boreal {
// One outstanding scheduled tick, acknowledged by a scheduler heartbeat.
// A heartbeat is evidence of entering a level tick, not of its completion.
struct StepGate {
    enum class Result { idle, waiting, acknowledged, timeout, extra };
    int remaining=0; bool outstanding=false; bool failed=false; bool draining=false;
    std::uint64_t baseline=0, issuedAt=0;
    void start(int n) { remaining=n; outstanding=false; failed=false; draining=false; }
    void cancel() { start(0); }
    // A scheduled tick cannot be unscheduled safely. Stop issuing immediately,
    // retain its acknowledgement barrier, and reject new requests until settled.
    void cancelAfterIssued() {
        if (!outstanding) { cancel(); return; }
        remaining=1; draining=true;
    }
    bool canIssue() const { return remaining>0 && !outstanding && !failed; }
    void issue(std::uint64_t count,std::uint64_t ms) { outstanding=true; baseline=count; issuedAt=ms; }
    Result poll(std::uint64_t count,std::uint64_t ms) {
        if(!outstanding) return Result::idle;
        if(count>baseline) {
            outstanding=false; draining=false;
            if(count-baseline!=1) { failed=true; return Result::extra; }
            --remaining; return Result::acknowledged;
        }
        if(ms-issuedAt>=2500) { outstanding=false; draining=false; failed=true; return Result::timeout; }
        return Result::waiting;
    }
};
}
