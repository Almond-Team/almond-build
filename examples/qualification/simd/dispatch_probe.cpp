#include <string_view>

#include "reference.hpp"

int main(int argc, char** argv)
{
	using namespace almond::qualification::simd;
	const std::string_view request = argc > 1 ? argv[1] : "auto";
	if (request != "auto" && request != "baseline" && request != "avx2")
	{
		return 2;
	}
	const bool mask = argc == 3 && std::string_view{argv[2]} == "mask-avx2";
	if (argc > 3 || (argc == 3 && !mask))
	{
		return 2;
	}
	const auto requested = request == "baseline" ? Isa::baseline : request == "avx2" ? Isa::avx2 : Isa::automatic;
	const auto choice = select(requested, !mask);
	if (!matches_reference(choice.run))
	{
		return 1;
	}
	std::printf("kernel=%s avx2=%d cases=%zu\n", choice.name, cpu_supports_avx2(), 2 * test_lengths.size());
}
