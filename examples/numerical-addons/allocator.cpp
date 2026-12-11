#include <array>
#include <chrono>
#include <cstdio>
#include <cstdlib>

#if defined(ALMOND_MIMALLOC)
#include <mimalloc.h>
#elif defined(ALMOND_JEMALLOC)
#include <jemalloc/jemalloc.h>
#endif

namespace
{

	using Clock = std::chrono::steady_clock;

	void* allocate(std::size_t count)
	{
#if defined(ALMOND_MIMALLOC)
		return mi_malloc(count);
#elif defined(ALMOND_JEMALLOC)
		return mallocx(count, 0);
#else
		return std::malloc(count);
#endif
	}

	void release(void* pointer)
	{
#if defined(ALMOND_MIMALLOC)
		mi_free(pointer);
#elif defined(ALMOND_JEMALLOC)
		dallocx(pointer, 0);
#else
		std::free(pointer);
#endif
	}

} // namespace

int main()
{
#if defined(ALMOND_MIMALLOC)
	mi_option_disable(mi_option_large_os_pages);
#endif
	std::array<unsigned char*, 16384> batch{};
	double allocation_ms = 0;
	double use_ms = 0;
	double release_ms = 0;
	for (int repeat = 0; repeat < 32; ++repeat)
	{
		const auto start = Clock::now();
		for (std::size_t i = 0; i < batch.size(); ++i)
		{
			batch[i] = static_cast<unsigned char*>(allocate(24 + (i % 23) * 16));
			if (!batch[i])
			{
				for (std::size_t j = 0; j < i; ++j)
				{
					release(batch[j]);
				}
				return 1;
			}
		}
		const auto allocated = Clock::now();
		for (std::size_t i = 0; i < batch.size(); ++i)
		{
			batch[i][0] = static_cast<unsigned char>(i % 251);
		}
		unsigned long checksum = 0;
		for (const auto* pointer : batch)
		{
			checksum += *pointer;
		}
		const auto used = Clock::now();
		for (std::size_t i = batch.size(); i > 0; --i)
		{
			release(batch[i - 1]);
		}
		const auto released = Clock::now();
		if (checksum != 2041721)
		{
			return 1;
		}
		allocation_ms += std::chrono::duration<double, std::milli>(allocated - start).count();
		use_ms += std::chrono::duration<double, std::milli>(used - allocated).count();
		release_ms += std::chrono::duration<double, std::milli>(released - used).count();
	}
	std::printf("allocate_ms=%.6f use_ms=%.6f release_ms=%.6f\n", allocation_ms, use_ms, release_ms);
}
