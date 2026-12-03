#include "kernel.hpp"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#endif

namespace almond::qualification::simd
{

	bool cpu_supports_avx2()
	{
#ifdef _WIN32
		return IsProcessorFeaturePresent(PF_AVX2_INSTRUCTIONS_AVAILABLE) != FALSE;
#elif defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
		return __builtin_cpu_supports("avx2");
#else
		return false;
#endif
	}

	KernelChoice select(Isa requested, bool allow_avx2)
	{
		if (requested != Isa::baseline && allow_avx2 && cpu_supports_avx2())
		{
			return {avx2, "avx2"};
		}
		return {scalar, "baseline"};
	}

} // namespace almond::qualification::simd
