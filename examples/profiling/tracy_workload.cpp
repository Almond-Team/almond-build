#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <thread>

#ifdef TRACY_ENABLE
#include <tracy/Tracy.hpp>
#endif

namespace
{

	constexpr std::size_t sample_count = 1024;
	using Samples = std::array<std::uint64_t, sample_count>;

#ifdef TRACY_ENABLE
	TracyLockable(std::mutex, sample_lock);
#else
	std::mutex sample_lock;
#endif

	__declspec(noinline) std::uint64_t one_operation(std::uint64_t seed)
	{
#ifdef TRACY_ENABLE
		ZoneScopedN("SumSquares");
#endif
		std::lock_guard lock{sample_lock};
		auto samples = std::make_unique<Samples>();
#ifdef TRACY_ENABLE
		TracyAllocN(samples.get(), sizeof(Samples), "Almond samples");
#endif
		for (auto& sample : *samples)
		{
			seed = (seed * 1664525 + 1013904223) % 65521;
			sample = seed;
		}
		std::uint64_t sum = 0;
		for (const auto sample : *samples)
		{
			sum += sample * sample;
		}
#ifdef TRACY_ENABLE
		TracyFreeN(samples.get(), "Almond samples");
#endif
		return sum;
	}

} // namespace

int main(int argc, char** argv)
{
	const int frames = argc >= 2 ? std::atoi(argv[1]) : 128;
	if (frames < 1 || frames > 10000)
	{
		return 2;
	}
#ifdef TRACY_ENABLE
	if (argc == 3 && std::strcmp(argv[2], "--capture") == 0)
	{
		const auto limit = std::chrono::steady_clock::now() + std::chrono::seconds(8);
		while (!TracyIsConnected && std::chrono::steady_clock::now() < limit)
		{
			std::this_thread::sleep_for(std::chrono::milliseconds(5));
		}
		if (!TracyIsConnected)
		{
			return 3;
		}
	}
#endif
	const auto started = std::chrono::steady_clock::now();
	std::uint64_t sibling_sum = 0;
	std::jthread sibling(
		[&]
		{
			for (int i = 0; i < frames; ++i)
			{
				sibling_sum += one_operation(static_cast<std::uint64_t>(i + 1));
				if (i % 16 == 0)
				{
					std::this_thread::sleep_for(std::chrono::milliseconds(1));
				}
			}
		});
	std::uint64_t sum = 0;
	for (int i = 0; i < frames; ++i)
	{
#ifdef TRACY_ENABLE
		FrameMarkStart("Almond frame");
#endif
		sum += one_operation(static_cast<std::uint64_t>(i));
#ifdef TRACY_ENABLE
		FrameMarkEnd("Almond frame");
#endif
		if (i % 16 == 0)
		{
			std::this_thread::sleep_for(std::chrono::milliseconds(1));
		}
	}
	sibling.join();
	const auto elapsed =
		std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - started).count();
	std::printf("frames=%d calls=%d checksum=%llu elapsed_ns=%lld\n", frames, frames * 2,
	            static_cast<unsigned long long>(sum + sibling_sum), static_cast<long long>(elapsed));
}
