#include <cstdio>
#include <cstdlib>

#if defined(ALMOND_DFSAN)
#include <sanitizer/dfsan_interface.h>
#elif defined(ALMOND_TYSAN)
[[gnu::noinline]] float read_float(const float* value)
{
	return *value;
}
#endif

int main(int argc, char**)
{
	if (argc == 1)
	{
		std::puts("clean=7");
		return 0;
	}
#if defined(ALMOND_HWASAN)
	auto* volatile data = static_cast<char*>(std::malloc(32));
	if (data == nullptr)
	{
		return 2;
	}
	data[0] = 7;
	std::free(data);
	const volatile char observed = data[0];
	return observed;
#elif defined(ALMOND_DFSAN)
	int value = 7;
	dfsan_set_label(1, &value, sizeof(value));
	const int result = value * 3;
	const auto label = static_cast<unsigned>(dfsan_get_label(result));
	std::printf("value=%d label=%u\n", result, label);
	return result == 21 && label == 1 ? 0 : 2;
#elif defined(ALMOND_TYSAN)
	alignas(float) unsigned storage = 0x3f800000U;
	std::printf("value=%f\n", read_float(reinterpret_cast<const float*>(&storage)));
	return 0;
#else
	return 2;
#endif
}
