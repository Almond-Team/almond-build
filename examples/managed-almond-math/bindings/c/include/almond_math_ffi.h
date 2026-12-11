#pragma once

#ifdef _WIN32
#ifdef ALMOND_FFI_BUILD
#define ALMOND_FFI_API __declspec(dllexport)
#else
#define ALMOND_FFI_API __declspec(dllimport)
#endif
#else
#define ALMOND_FFI_API
#endif

#ifdef __cplusplus
extern "C" {
#endif

ALMOND_FFI_API int almond_math_value(void);

#ifdef __cplusplus
}
#endif
