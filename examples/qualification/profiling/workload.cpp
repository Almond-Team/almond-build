#define WIN32_LEAN_AND_MEAN
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <thread>
#include <windows.h>

#ifdef ALMOND_ETW_PHASES
#include <TraceLoggingProvider.h>

TRACELOGGING_DEFINE_PROVIDER(almond_phase_provider, "Almond.Qualification.Phases",
                             (0xd431cc5d, 0x7087, 0x497e, 0xa2, 0x5c, 0xa8, 0xd4, 0x28, 0x81, 0xd0, 0x16));
#endif

extern "C" __declspec(noinline) std::uint64_t almond_profile_hot_loop(std::uint64_t value)
{
	for (unsigned index = 0; index < 900'000; ++index)
	{
		value ^= value << 13;
		value ^= value >> 7;
		value ^= value << 17;
	}
	return value;
}

extern "C" __declspec(noinline) std::uint64_t almond_profile_frame(std::uint64_t value)
{
	value = almond_profile_hot_loop(value);
	std::this_thread::sleep_for(std::chrono::milliseconds(2));
	return value;
}

int main(int argc, char** argv)
{
	const int milliseconds = argc == 2 ? std::atoi(argv[1]) : 1800;
	if (milliseconds < 100 || milliseconds > 10'000)
	{
		return 2;
	}
	auto value = static_cast<std::uint64_t>(GetCurrentProcessId());
	unsigned frames = 0;
#ifdef ALMOND_ETW_PHASES
	if (TraceLoggingRegister(almond_phase_provider) != ERROR_SUCCESS)
	{
		return 3;
	}
	TraceLoggingWrite(almond_phase_provider, "Ready", TraceLoggingUInt64(value, "ProcessId"));
#endif
	const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(milliseconds);
#ifdef ALMOND_ETW_PHASES
	TraceLoggingWrite(almond_phase_provider, "ComputationStart", TraceLoggingInt32(milliseconds, "BudgetMs"));
#endif
	do
	{
		value = almond_profile_frame(value);
		++frames;
	}
	while (std::chrono::steady_clock::now() < deadline);
#ifdef ALMOND_ETW_PHASES
	TraceLoggingWrite(almond_phase_provider, "ComputationEnd", TraceLoggingUInt32(frames, "Frames"));
	TraceLoggingUnregister(almond_phase_provider);
#endif
	std::printf("pid=%lu frames=%u checksum=%llu\n", GetCurrentProcessId(), frames,
	            static_cast<unsigned long long>(value));
}
