#pragma once
namespace boreal {
// Mathematical floor division for negative Minecraft block coordinates.
constexpr int chunkCoord(int block) noexcept { return block/16 - (block%16<0 ? 1 : 0); }
}
