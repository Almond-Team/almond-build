#include "almond/core.hpp"

static_assert(ALMOND_CORE_LEVEL == 2);
#if __has_include("almond/detail.hpp") || __has_include("almond/extra.hpp")
#error Unexpected Conan include path
#endif
#if defined(ALMOND_PRIVATE_INTERFACE) || defined(ALMOND_EXTRA_LEVEL)
#error Unexpected Conan component definition
#endif

int main()
{
	return almond_qual_core() == 42 ? 0 : 1;
}
