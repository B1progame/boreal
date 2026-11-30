#include "player_rate.h"
#include <cassert>
#include <limits>
int main() {
    using boreal::playerFactor; using boreal::scaledSpeed; using boreal::sameSpeed;
    assert(playerFactor(10,true,false,false,false,false)==.5f);
    assert(playerFactor(40,true,false,false,false,false)==2.f);
    assert(playerFactor(40,false,false,false,false,false)==1.f);
    assert(playerFactor(40,true,true,false,false,false)==1.f);
    assert(playerFactor(40,true,false,true,false,false)==1.f);
    assert(playerFactor(40,true,false,false,true,false)==1.f);
    assert(playerFactor(40,true,false,false,false,true)==1.f);
    assert(playerFactor(200,true,false,false,false,false)==10.f);
    assert(sameSpeed(playerFactor(.1f,true,false,false,false,false),.005f));
    assert(playerFactor(std::numeric_limits<float>::quiet_NaN(),true,false,false,false,false)==1.f);
    assert(sameSpeed(scaledSpeed(.1f,.5f),.05f));
    assert(sameSpeed(scaledSpeed(.05f,2),.1f));
    assert(sameSpeed(scaledSpeed(.35f,10),1.f));
    assert(scaledSpeed(1.2f,1.f)==1.2f);
}
