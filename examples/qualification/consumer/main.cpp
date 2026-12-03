#include "almond/core.hpp"

import almond.qualification;

static_assert(ALMOND_CORE_LEVEL == 2);
#if __has_include("almond/detail.hpp") || __has_include("almond/extra.hpp")
#error Unexpected Conan include path
#endif
#if defined(ALMOND_PRIVATE_INTERFACE) || defined(ALMOND_EXTRA_LEVEL)
#error Unexpected Conan component definition
#endif

int main(int argc, char**)
{
	const int expected = argc == 1 ? 42 : 43;
	return almond_qual_value() == expected && almond_qual_core() == expected ? 0 : 1;
}
