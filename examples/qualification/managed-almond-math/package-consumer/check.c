#include "almond_math_ffi.h"

#ifdef ALMOND_FFI_BUILD
#error The export macro belongs to the library build.
#endif

int main(void)
{
	return almond_math_value() == 42 ? 0 : 1;
}
