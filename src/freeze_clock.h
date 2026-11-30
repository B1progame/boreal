#pragma once
namespace boreal {
inline bool manualGate(bool frozen,bool sprint,int remaining,bool outstanding,bool draining) {
    return frozen || sprint || remaining>0 || outstanding || draining;
}
inline bool preserveIdleClock(bool enabled,bool frozen,bool sprint,bool window,int remaining,bool outstanding,bool draining,bool failed) {
    return enabled && frozen && !sprint && !window && remaining==0 && !outstanding && !draining && !failed;
}
inline bool clearBeforeAdvance(bool manual,bool wasManual,bool wasNative,bool idle,bool wasIdle) {
    return (manual && !idle) || (wasManual && !idle) || wasNative || (idle != wasIdle);
}
}
