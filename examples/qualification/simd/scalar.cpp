#include "kernel.hpp"

namespace almond::qualification::simd
{

	void scalar(const Value* left, const Value* right, Value* output, std::size_t count)
	{
#if defined(__clang__)
#pragma clang loop vectorize(disable) interleave(disable)
#elif defined(_MSC_VER)
#pragma loop(no_vector)
#endif
		for (std::size_t i = 0; i < count; ++i)
		{
			const Value delta = left[i] - right[i];
			output[i] = delta * delta;
		}
	}

} // namespace almond::qualification::simd
