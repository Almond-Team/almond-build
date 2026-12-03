#pragma once

#include <cstddef>
#include <cstdint>

namespace almond::qualification::simd
{

	using Value = std::uint32_t;
	using Kernel = void (*)(const Value*, const Value*, Value*, std::size_t);

	enum class Isa
	{
		automatic,
		baseline,
		avx2
	};

	struct KernelChoice
	{
		Kernel run;
		const char* name;
	};

	void scalar(const Value* left, const Value* right, Value* output, std::size_t count);
	void avx2(const Value* left, const Value* right, Value* output, std::size_t count);

	bool cpu_supports_avx2();
	KernelChoice select(Isa requested, bool allow_avx2 = true);

} // namespace almond::qualification::simd
