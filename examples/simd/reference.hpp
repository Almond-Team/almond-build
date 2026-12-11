#pragma once

#include <algorithm>
#include <array>
#include <cstdio>

#include "kernel.hpp"

namespace almond::qualification::simd
{

	constexpr std::array<std::size_t, 9> test_lengths{0, 1, 7, 8, 9, 15, 16, 31, 1027};

	template <std::size_t N>
	void fill_inputs(std::array<Value, N>& left, std::array<Value, N>& right)
	{
		for (std::size_t i = 0; i < N; ++i)
		{
			left[i] = static_cast<Value>(i * 982451653U + 41);
			right[i] = static_cast<Value>(i * 104729U + 997);
		}
	}

	inline bool matches_reference(Kernel kernel)
	{
		constexpr Value sentinel = 0xFFFFFFFFU;
		alignas(64) std::array<Value, 1030> left{}, right{}, result{};
		fill_inputs(left, right);
		for (const auto offset : {0U, 1U})
		{
			for (const auto count : test_lengths)
			{
				std::ranges::fill(result, sentinel);
				kernel(left.data() + offset, right.data() + offset, result.data() + offset, count);
				for (std::size_t i = 0; i < result.size(); ++i)
				{
					const Value delta = left[i] - right[i];
					const Value expected = i >= offset && i < offset + count ? delta * delta : sentinel;
					if (result[i] != expected)
					{
						std::fprintf(stderr, "SIMD mismatch length=%zu offset=%u index=%zu\n", count, offset, i);
						return false;
					}
				}
			}
		}
		return true;
	}

} // namespace almond::qualification::simd
