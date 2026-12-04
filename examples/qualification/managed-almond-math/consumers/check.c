#include <stdio.h>

#include "almond_math_ffi.h"

int main(void)
{
	if (almond_math_value() != 42)
	{
		return 1;
	}
	puts("almond-math-c");
	return 0;
}
