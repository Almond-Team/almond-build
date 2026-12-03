#include <emmintrin.h>

namespace almond::qualification::analysis
{

	const int* advance_known_range(const int* begin, unsigned offset)
	{
		// NOLINTNEXTLINE(cppcoreguidelines-pro-bounds-pointer-arithmetic) -- Offset stays in one array.
		return begin + offset;
	}

	int scale_with_reference_constant(int value)
	{
		// NOLINTNEXTLINE(readability-magic-numbers,cppcoreguidelines-avoid-magic-numbers) -- Fixed 37.
		return value * 37;
	}

	__m128i add_sse2_vectors(__m128i first, __m128i second)
	{
		// NOLINTNEXTLINE(portability-simd-intrinsics) -- Windows x64 SSE2 baseline.
		return _mm_add_epi32(first, second);
	}

} // namespace almond::qualification::analysis
