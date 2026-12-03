#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size)
{
	const bool simulate_bad_scale = size == 1 && data[0] == 42 && std::getenv("ALMOND_TEST_BAD_SCALE") != nullptr;
	const std::uint64_t scale = simulate_bad_scale ? 3 : 2;
	std::uint64_t squares = 0;
	std::uint64_t scaled_squares = 0;

	for (std::size_t index = 0; index < size; ++index)
	{
		const std::uint64_t value = data[index];
		const std::uint64_t scaled = scale * value;
		squares += value * value;
		scaled_squares += scaled * scaled;
	}

	if (scaled_squares != 4 * squares)
	{
		std::fputs("controlled qualification failure: square scaling\n", stderr);
		std::abort();
	}
	return 0;
}
