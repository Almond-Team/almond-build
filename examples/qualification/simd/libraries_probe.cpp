#include <chrono>
#include <string_view>

#include "reference.hpp"

namespace almond::qualification::simd
{
	void highway_kernel(const Value*, const Value*, Value*, std::size_t);
	const char* highway_isa();
	void xsimd_kernel(const Value*, const Value*, Value*, std::size_t);
} // namespace almond::qualification::simd

int main()
{
	using namespace almond::qualification::simd;
	if (!cpu_supports_avx2() || std::string_view{highway_isa()} != "AVX2")
	{
		std::fputs("Compared kernels require AVX2 and Highway must select AVX2.\n", stderr);
		return 2;
	}
	constexpr std::array<KernelChoice, 3> choices{{
		{avx2, "intrinsics"},
		{highway_kernel, "highway"},
		{xsimd_kernel, "xsimd"},
	}};
	for (const auto& choice : choices)
	{
		if (!matches_reference(choice.run))
		{
			return 1;
		}
	}
	std::printf("isa=%s cases=%zu\n", highway_isa(), choices.size() * 2 * test_lengths.size());

	alignas(64) static std::array<Value, 262146> left{}, right{}, result{};
	fill_inputs(left, right);
	for (const auto offset : {0U, 1U})
	{
		for (const std::size_t count : {1027U, 262143U})
		{
			const auto rounds = 16777216 / count;
			for (const auto& choice : choices)
			{
				choice.run(left.data() + offset, right.data() + offset, result.data() + offset, count);
			}
			for (std::size_t sample = 0; sample < 7; ++sample)
			{
				for (std::size_t i = 0; i < choices.size(); ++i)
				{
					const auto& choice = choices[(sample + i) % choices.size()];
					const auto start = std::chrono::steady_clock::now();
					for (std::size_t round = 0; round < rounds; ++round)
					{
						choice.run(left.data() + offset, right.data() + offset, result.data() + offset, count);
					}
					const auto elapsed =
						std::chrono::duration<double, std::nano>(std::chrono::steady_clock::now() - start).count();
					std::printf("%s,%u,%zu,%zu,%.9f\n", choice.name, offset, count, sample,
					            elapsed / static_cast<double>(count * rounds));
				}
			}
		}
	}
}
