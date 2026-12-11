#include <xsimd/xsimd.hpp>

#include "kernel.hpp"

namespace almond::qualification::simd
{

	void xsimd_kernel(const Value* left, const Value* right, Value* output, std::size_t count)
	{
		using Batch = xsimd::batch<Value, xsimd::avx2>;
		std::size_t i = 0;
		for (; count - i >= Batch::size; i += Batch::size)
		{
			const auto delta = Batch::load_unaligned(left + i) - Batch::load_unaligned(right + i);
			(delta * delta).store_unaligned(output + i);
		}
		scalar(left + i, right + i, output + i, count - i);
	}

} // namespace almond::qualification::simd
