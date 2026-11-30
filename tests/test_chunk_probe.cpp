#include "chunk_probe.h"
#include <cassert>
#include <iostream>
int main(){using boreal::chunkCoord; static_assert(chunkCoord(-17)==-2);static_assert(chunkCoord(-16)==-1);static_assert(chunkCoord(-1)==-1);static_assert(chunkCoord(0)==0);static_assert(chunkCoord(15)==0);static_assert(chunkCoord(16)==1);for(int n=-10000;n<=10000;++n){int c=chunkCoord(n);assert(c*16<=n&&n<c*16+16);}std::cout<<"Chunk-coordinate tests passed\n";}
