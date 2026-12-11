#include <cstddef>
#include <cstdio>
#include <exception>
#include <memory>
#include <string_view>

#include "TracyEvent.hpp"
#include "TracyFileRead.hpp"
#include "TracyWorker.hpp"

int main(int argc, char** argv)
{
	if (argc != 2)
	{
		std::fputs("Usage: inspect-tracy <qualification.tracy>\n", stderr);
		return 2;
	}

	try
	{
		std::unique_ptr<tracy::FileRead> file{tracy::FileRead::Open(argv[1])};
		if (!file)
		{
			std::fputs("Cannot open the Tracy trace.\n", stderr);
			return 2;
		}
		tracy::Worker worker{*file};
		std::size_t frames = 0;
		for (const auto* group : worker.GetFrames())
		{
			if (group->name && std::string_view{worker.GetString(group->name)} == "Almond frame")
			{
				frames += group->frames.size();
			}
		}
		std::size_t allocations = 0;
		std::size_t frees = 0;
		for (const auto& [id, pool] : worker.GetMemNameMap())
		{
			if (id && std::string_view{worker.GetString(id)} == "Almond samples")
			{
				allocations += pool->data.size();
				frees += pool->frees.size();
			}
		}
		std::size_t lock_events = 0;
		for (const auto& [_, lock] : worker.GetLockMap())
		{
			lock_events += lock->timeline.size();
		}
		std::printf("{\"frames\":%zu,\"allocations\":%zu,\"frees\":%zu,\"locks\":%zu,"
		            "\"lock_events\":%zu,\"context_switches\":%llu}\n",
		            frames, allocations, frees, worker.GetLockMap().size(), lock_events,
		            static_cast<unsigned long long>(worker.GetContextSwitchCount()));
	}
	catch (const std::exception& error)
	{
		std::fprintf(stderr, "%s\n", error.what());
		return 1;
	}
}
