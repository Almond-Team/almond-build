#pragma once

#if defined(_WIN32) && defined(ALMOND_MATH_SHARED)
#if defined(ALMOND_MATH_BUILD)
#define ALMOND_MATH_API __declspec(dllexport)
#else
#define ALMOND_MATH_API __declspec(dllimport)
#endif
#else
#define ALMOND_MATH_API
#endif

namespace almond::math
{
	ALMOND_MATH_API int value() noexcept;
}
