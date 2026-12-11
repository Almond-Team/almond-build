#include <cstdio>

#include "almond/math.hpp"

int main()
{
	if (almond::math::value() != 42)
	{
		return 1;
	}
	std::puts("almond-math-cpp");
	return 0;
}
