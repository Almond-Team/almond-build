#include <algorithm>
#include <chrono>
#include <cstdio>
#include <exception>
#include <memory>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

#include "TracyEvent.hpp"
#include "TracyFileRead.hpp"
#include "TracyWorker.hpp"

int main(int argc, char** argv)
{
	if (argc != 2)
	{
		std::fputs("Usage: inspect-tracy-gpu <capture.tracy>\n", stderr);
		return 2;
	}
	try
	{
		std::unique_ptr<tracy::FileRead> file{tracy::FileRead::Open(argv[1])};
		if (!file)
		{
			std::fputs("Cannot open the Tracy Vulkan trace.\n", stderr);
			return 2;
		}
		tracy::Worker trace{*file};
		const auto limit = std::chrono::steady_clock::now() + std::chrono::seconds(10);
		while (!trace.IsBackgroundDone() && std::chrono::steady_clock::now() < limit)
		{
			std::this_thread::sleep_for(std::chrono::milliseconds(20));
		}
		if (!trace.IsBackgroundDone())
		{
			std::fputs("Tracy did not finish computing zone statistics.\n", stderr);
			return 1;
		}

		std::size_t cpu_count = 0;
		long long cpu_ns = 0;
		std::vector<std::pair<int64_t, int64_t>> cpu_intervals;
		for (const auto& [source, events] : trace.GetSourceLocationZones())
		{
			if (std::string_view{trace.GetZoneName(trace.GetSourceLocation(source))} == "Almond Vulkan CPU frame")
			{
				cpu_count += events.zones.size();
				cpu_ns += events.total;
				for (const auto& event : events.zones)
				{
					cpu_intervals.emplace_back(event.Zone()->Start(), event.Zone()->End());
				}
			}
		}
		std::size_t gpu_count = 0;
		long long gpu_ns = 0;
		std::size_t matched = 0;
		for (const auto& [source, events] : trace.GetGpuSourceLocationZones())
		{
			if (std::string_view{trace.GetZoneName(trace.GetSourceLocation(source))} == "Almond Vulkan dispatch")
			{
				gpu_count += events.zones.size();
				gpu_ns += events.total;
				for (const auto& event : events.zones)
				{
					const auto* zone = event.Zone();
					matched += std::ranges::any_of(cpu_intervals,
					                               [&](const auto& bounds)
					                               {
													   return bounds.first <= zone->CpuStart() &&
													          bounds.second >= zone->CpuEnd();
												   });
				}
			}
		}
		std::size_t frames = 0;
		for (const auto* group : trace.GetFrames())
		{
			if (group->name && std::string_view{trace.GetString(group->name)} == "Almond Vulkan frame")
			{
				frames += group->frames.size();
			}
		}
		std::printf("{\"cpu_zones\":%zu,\"cpu_ns\":%lld,\"gpu_zones\":%zu,\"gpu_"
		            "ns\":%lld,\"frames\":%zu,"
		            "\"gpu_zones_in_cpu_frame\":%zu}\n",
		            cpu_count, cpu_ns, gpu_count, gpu_ns, frames, matched);
		return cpu_count && gpu_count && cpu_ns > 0 && gpu_ns > 0 && frames && matched == gpu_count ? 0 : 1;
	}
	catch (const std::exception& error)
	{
		std::fprintf(stderr, "%s\n", error.what());
		return 1;
	}
}
