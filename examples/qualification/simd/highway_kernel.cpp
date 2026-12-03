#include "kernel.hpp"

#define HWY_DISABLED_TARGETS (~(HWY_AVX2 | HWY_SSE2))
#undef HWY_TARGET_INCLUDE
#define HWY_TARGET_INCLUDE "highway_kernel.cpp"
#include <hwy/foreach_target.h>
#include <hwy/highway.h>

HWY_BEFORE_NAMESPACE();
namespace almond::qualification::simd::HWY_NAMESPACE
{
	namespace hn = hwy::HWY_NAMESPACE;

	void squared_difference(const Value* left, const Value* right, Value* output, std::size_t count)
	{
		const hn::ScalableTag<Value> tag;
		const auto lanes = hn::Lanes(tag);
		std::size_t i = 0;
		for (; count - i >= lanes; i += lanes)
		{
			const auto delta = hn::Sub(hn::LoadU(tag, left + i), hn::LoadU(tag, right + i));
			hn::StoreU(hn::Mul(delta, delta), tag, output + i);
		}
		scalar(left + i, right + i, output + i, count - i);
	}

	const char* isa_name()
	{
		return hwy::TargetName(HWY_TARGET);
	}
} // namespace almond::qualification::simd::HWY_NAMESPACE
HWY_AFTER_NAMESPACE();

#if HWY_ONCE
namespace almond::qualification::simd
{
	HWY_EXPORT(squared_difference);
	HWY_EXPORT(isa_name);

	void highway_kernel(const Value* left, const Value* right, Value* output, std::size_t count)
	{
		HWY_DYNAMIC_DISPATCH(squared_difference)(left, right, output, count);
	}

	const char* highway_isa()
	{
		return HWY_DYNAMIC_DISPATCH(isa_name)();
	}
} // namespace almond::qualification::simd
#endif
