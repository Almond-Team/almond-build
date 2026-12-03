#include <cstdio>

#include "almond/eigen_bridge.hpp"

static_assert(EIGEN_MAX_ALIGN_BYTES == 16);
static_assert(almond::qualification::dimensions == 3);

int main()
{
	std::printf("%d\n", EIGEN_MAX_ALIGN_BYTES);
	return 0;
}
