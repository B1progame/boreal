#include "freeze_clock.h"
#include <cassert>
int main() {
 using namespace boreal;
 assert(manualGate(false,false,0,true,true));
 assert(!manualGate(false,false,0,false,false));
 assert(preserveIdleClock(true,true,false,false,0,false,false,false));
 assert(!preserveIdleClock(false,true,false,false,0,false,false,false));
 assert(!preserveIdleClock(true,true,true,false,0,false,false,false));
 assert(!preserveIdleClock(true,true,false,true,0,false,false,false));
 assert(!preserveIdleClock(true,true,false,false,1,false,false,false));
 assert(!preserveIdleClock(true,true,false,false,0,true,false,false));
 assert(!preserveIdleClock(true,true,false,false,0,false,true,false));
 assert(!preserveIdleClock(true,true,false,false,0,false,false,true));
 assert(clearBeforeAdvance(true,false,false,true,false));
 assert(!clearBeforeAdvance(true,true,false,true,true));
 assert(clearBeforeAdvance(true,true,false,false,true));
 assert(clearBeforeAdvance(false,true,false,false,true));
 assert(clearBeforeAdvance(true,true,true,true,false));
 assert(clearBeforeAdvance(true,true,false,false,false));
}
