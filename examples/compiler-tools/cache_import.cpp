#include <cstdio>

import almond.compile_cache;

int main()
{
	constexpr auto value = cache_value();
	std::printf("cache_probe=%d\n", value);
}
