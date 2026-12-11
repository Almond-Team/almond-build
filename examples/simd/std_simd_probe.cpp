#include <simd>
#include <span>
#include <version>

#include "reference.hpp"

namespace
{

	using namespace almond::qualification::simd;
	using Vector = std::simd::vec<Value>;

	[[gnu::noinline]] void standard_simd(const Value* left, const Value* right, Value* output, std::size_t count)
	{
		constexpr auto width = static_cast<std::size_t>(Vector::size());
		static_assert(width > 1);
		std::size_t offset = 0;
		for (; count - offset >= width; offset += width)
		{
			const auto lhs = std::simd::unchecked_load<Vector>(std::span{left + offset, width});
			const auto rhs = std::simd::unchecked_load<Vector>(std::span{right + offset, width});
			const auto delta = lhs - rhs;
			std::simd::unchecked_store(delta * delta, std::span{output + offset, width});
		}
		scalar(left + offset, right + offset, output + offset, count - offset);
	}

} // namespace

int main()
{
	if (!matches_reference(scalar) || !matches_reference(standard_simd))
	{
		return 1;
	}
#ifdef __cpp_lib_simd
	constexpr auto feature = __cpp_lib_simd;
#else
	constexpr long feature = 0;
#endif
	std::printf("cases=%zu width=%td feature=%ld\n", 2 * test_lengths.size(),
	            static_cast<std::ptrdiff_t>(Vector::size()), static_cast<long>(feature));
}
