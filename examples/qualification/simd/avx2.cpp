#include <immintrin.h>

#include "kernel.hpp"

namespace almond::qualification::simd
{

	void avx2(const Value* left, const Value* right, Value* output, std::size_t count)
	{
		constexpr std::size_t lanes = 8;
		const auto vector_end = count - count % lanes;
		for (std::size_t i = 0; i < vector_end; i += lanes)
		{
			const auto a = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(left + i));
			const auto b = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(right + i));
			const auto delta = _mm256_sub_epi32(a, b);
			_mm256_storeu_si256(reinterpret_cast<__m256i*>(output + i), _mm256_mullo_epi32(delta, delta));
		}
		scalar(left + vector_end, right + vector_end, output + vector_end, count - vector_end);
	}

} // namespace almond::qualification::simd
