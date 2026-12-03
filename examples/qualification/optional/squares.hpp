#pragma once

#include <array>
#include <cstdint>

constexpr std::int64_t square(int value)
{
	return static_cast<std::int64_t>(value) * value;
}

constexpr std::int64_t sum_squares(const std::array<int, 8>& values)
{
	std::int64_t result = 0;
	for (const int value : values)
	{
		result += square(value);
	}
	return result;
}

inline constexpr std::array<int, 8> sample_values{1, -3, 5, 6, 8, 1, -6, 4};
