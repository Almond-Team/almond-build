#include <array>
#include <cstdint>
#include <cstdio>
#include <numeric>

#include "kernel.hpp"

int main()
{
	using almond::qualification::simd::scalar;
	constexpr std::size_t length = 1024;
	constexpr std::uint32_t rounds = 64;
	std::array<std::uint32_t, length> left{}, right{}, result{};
	std::iota(right.begin(), right.end(), 0U);
	std::uint64_t checksum = 0;
	for (std::uint32_t round = 0; round < rounds; ++round)
	{
		std::iota(left.begin(), left.end(), round);
		scalar(left.data(), right.data(), result.data(), result.size());
		checksum += std::accumulate(result.begin(), result.end(), std::uint64_t{0});
	}
	constexpr auto expected = length * (rounds - 1) * rounds * (2 * rounds - 1) / 6;
	std::printf("codspeed_checksum=%llu\n", static_cast<unsigned long long>(checksum));
	return checksum == expected ? 0 : 1;
}
