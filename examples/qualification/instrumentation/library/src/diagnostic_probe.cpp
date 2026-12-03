#include <array>
#include <limits>

#include "almond/diagnostic_probe.hpp"
#include "external/coefficient.hpp"

#if defined(__SANITIZE_ADDRESS__)
#define ALMOND_ASAN_ENABLED 1
#elif defined(__clang__)
#define ALMOND_ASAN_ENABLED __has_feature(address_sanitizer)
#else
#define ALMOND_ASAN_ENABLED 0
#endif

#if ALMOND_ASAN_ENABLED
#include <sanitizer/asan_interface.h>
#endif

namespace almond::qualification
{

#if ALMOND_ASAN_ENABLED
	// Keep the load separate so optimization cannot prove the storage is in bounds.
	__declspec(noinline) int read_annotated_storage(const volatile int* address) noexcept
	{
		return *address;
	}
#endif

	int branch(int value) noexcept
	{
		if (value < 0)
		{
			return external::scaled(-value) + 1;
		}
		return external::scaled(value) + 2;
	}

	__declspec(noinline) int address_control() noexcept
	{
#if ALMOND_ASAN_ENABLED
		// Deliberately annotate live storage so ASan reports an instrumented load.
		alignas(8) std::array<int, 2> storage{1, 2};
		__asan_poison_memory_region(storage.data(), sizeof(storage));
		const int value = read_annotated_storage(storage.data());
		__asan_unpoison_memory_region(storage.data(), sizeof(storage));
		return value;
#else
		return 0;
#endif
	}

	__declspec(noinline) int overflow_control(int increment) noexcept
	{
		volatile const int maximum = std::numeric_limits<int>::max();
		return maximum + increment;
	}

} // namespace almond::qualification
