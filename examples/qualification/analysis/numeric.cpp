#include <emmintrin.h>

namespace almond::qualification::analysis
{

	int narrow_sample(double sample)
	{
		return sample;
	}

	long long multiply_samples(int first, int second)
	{
		return first * second;
	}

	const int* advance_in_range(const int* begin, unsigned offset)
	{
		return begin + offset;
	}

	struct alignas(32) AlignedSample
	{
		int value;
	};

	const AlignedSample* assume_aligned(const char* bytes)
	{
		return (const AlignedSample*)bytes;
	}

	unsigned oversized_shift()
	{
		return 1u << 32u;
	}

	int scale_sample(int value)
	{
		return value * 37;
	}

	__m128i add_vectors(__m128i first, __m128i second)
	{
		return _mm_add_epi32(first, second);
	}

} // namespace almond::qualification::analysis
