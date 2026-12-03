#include <array>
#include <charconv>
#include <cstdint>
#include <cstdio>
#include <string_view>

#include "squared_difference.h"

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

int main(int argc, char** argv)
{
	if (argc != 3)
	{
		return 2;
	}
	if (std::string_view{argv[2]} == "avx2-i32x8" && !IsProcessorFeaturePresent(PF_AVX2_INSTRUCTIONS_AVAILABLE))
	{
		std::fputs("The system does not support executing the ISPC AVX2 candidate.\n", stderr);
		return 2;
	}
	const std::string_view input = argv[1];
	std::uint32_t factor = 0;
	const auto parsed = std::from_chars(input.data(), input.data() + input.size(), factor);
	if (parsed.ec != std::errc{} || parsed.ptr != input.data() + input.size())
	{
		return 2;
	}
	std::array<std::uint32_t, 257> left{}, right{}, result{};
	for (std::size_t i = 0; i < left.size(); ++i)
	{
		left[i] = static_cast<std::uint32_t>(i * 982451653U + 41);
		right[i] = static_cast<std::uint32_t>(i * 104729U + 997);
	}
	ispc::squared_difference(left.data(), right.data(), result.data(), static_cast<int>(left.size()));
	for (std::size_t i = 0; i < result.size(); ++i)
	{
		const auto delta = left[i] - right[i];
		if (result[i] != factor * delta * delta)
		{
			return 1;
		}
	}
	std::printf("factor=%u length=%zu\n", factor, result.size());
}
