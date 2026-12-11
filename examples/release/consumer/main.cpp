#include <almond/release_fixture.hpp>
#include <cstdio>

import almond.qualification.release;

int main()
{
	static_assert(almond::release_module::doubled(13) == 26);
	const auto header_sum = almond::release_fixture::weighted_sum(2.0F, 3.0F);
	const auto module_sum = almond::release_module::weighted_sum(2.0F, 3.0F);
	std::printf("header=%.0f module=%.0f\n", static_cast<double>(header_sum), static_cast<double>(module_sum));
	return header_sum == 13.0F && module_sum == 13.0F ? 0 : 1;
}
