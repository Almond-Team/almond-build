#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdio>
#include <memory>
#include <string_view>

#include "workload.hpp"

namespace
{

	using almond::qualification::optimization::process;
	using almond::qualification::optimization::Sample;
	using Samples = std::array<Sample, 32771>;

	std::uint32_t next(std::uint32_t& state)
	{
		state = state * 1664525U + 1013904223U;
		return state >> 8;
	}

	void make_input(Samples& samples, bool mixed, std::uint32_t seed)
	{
		for (auto& sample : samples)
		{
			const auto bits = next(seed);
			const int signed_correction = static_cast<int>(next(seed) % 31U) - 15;
			const bool outlier = bits % 128U < (mixed ? 57U : 3U);
			sample.signal = outlier ? (bits & 1U ? -601 : 4696) : 32 + static_cast<int>(bits % 4032U);
			sample.correction = signed_correction;
		}
	}

	std::uint64_t reference(const Samples& samples)
	{
		std::uint64_t sum = 0;
		std::size_t weight = 1;
		for (const auto& sample : samples)
		{
			const auto clamped =
				std::clamp(std::int64_t{sample.signal} + sample.correction, std::int64_t{0}, std::int64_t{4095});
			sum += static_cast<std::uint64_t>(clamped) * weight;
			sum += (clamped == 0 || clamped == 4095) ? 983U : 0U;
			weight = weight == 16 ? 1 : weight + 1;
		}
		return sum;
	}

} // namespace

int main(int argc, char** argv)
{
	if (argc != 3)
	{
		return 2;
	}
	const std::string_view distribution = argv[1];
	if (distribution != "typical" && distribution != "mixed")
	{
		return 2;
	}
	const std::string_view repeat = argv[2];
	int rounds = 0;
	const auto end = repeat.data() + repeat.size();
	const auto parsed = std::from_chars(repeat.data(), end, rounds);
	if (parsed.ec != std::errc{} || parsed.ptr != end || rounds < 1 || rounds > 1000000)
	{
		return 2;
	}

	const bool mixed = distribution == "mixed";
	const auto inputs = std::make_unique<std::array<Samples, 4>>();
	constexpr std::array<std::uint32_t, 4> seeds{42, 123, 293, 901};
	for (std::size_t i = 0; i < seeds.size(); ++i)
	{
		make_input((*inputs)[i], mixed, seeds[i]);
	}
	std::uint64_t expected = 0;
	for (const auto& input : *inputs)
	{
		const auto checksum = reference(input);
		if (process(input.data(), input.size()) != checksum)
		{
			return 1;
		}
		expected += checksum;
	}

	// Keep distinct calls inside the measurement even when the linker can see both translation
	// units.
	using Process = decltype(&process);
	Process volatile invoke = &process;
	std::uint64_t actual = 0;
	const auto start = std::chrono::steady_clock::now();
	for (int round = 0; round < rounds; ++round)
	{
		for (const auto& input : *inputs)
		{
			actual += invoke(input.data(), input.size());
		}
	}
	const auto elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
	if (actual != expected * static_cast<std::uint64_t>(rounds))
	{
		return 1;
	}
	std::printf("workload=%s rounds=%d checksum=%llu seconds=%.9f\n", argv[1], rounds,
	            static_cast<unsigned long long>(expected), elapsed);
}
