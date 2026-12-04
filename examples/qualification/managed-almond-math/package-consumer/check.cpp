#include "almond/math.hpp"

#ifndef ALMOND_MATH_SHARED
#error The Conan component must make the shared-library import macro public.
#endif

#ifdef ALMOND_MATH_BUILD
#error The export macro belongs to the library build.
#endif

int main()
{
	return almond::math::value() == 42 ? 0 : 1;
}
