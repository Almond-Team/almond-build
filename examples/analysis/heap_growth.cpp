#define WIN32_LEAN_AND_MEAN
#include <crtdbg.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <memory>
#include <windows.h>

namespace
{

	bool has_guard_page(void* allocation)
	{
		MEMORY_BASIC_INFORMATION area{};
		MEMORY_BASIC_INFORMATION next{};
		if (VirtualQuery(allocation, &area, sizeof(area)) == 0)
		{
			return false;
		}
		const auto boundary = reinterpret_cast<std::uintptr_t>(area.BaseAddress) + area.RegionSize;
		return VirtualQuery(reinterpret_cast<const void*>(boundary), &next, sizeof(next)) != 0 &&
		       (next.State == MEM_RESERVE || (next.Protect & PAGE_NOACCESS) != 0);
	}

	bool wait_for_checkpoint(const std::filesystem::path& gate)
	{
		if (gate.empty())
		{
			return std::getchar() != EOF;
		}
		const auto deadline = GetTickCount64() + 600'000;
		do
		{
			if (GetFileAttributesW(gate.c_str()) != INVALID_FILE_ATTRIBUTES)
			{
				return true;
			}
			Sleep(25);
		}
		while (GetTickCount64() < deadline);
		return false;
	}

} // namespace

int main(int argc, char** argv)
{
	const bool gates = argc == 3 && std::strcmp(argv[1], "--snapshot-gates") == 0;
	const bool snapshots = gates || (argc == 2 && std::strcmp(argv[1], "--snapshots") == 0);
	const std::filesystem::path directory = gates ? std::filesystem::path{argv[2]} : std::filesystem::path{};
	const auto grow = gates ? directory / L"grow.ready" : std::filesystem::path{};
	const auto finish = gates ? directory / L"finish.ready" : std::filesystem::path{};
	std::unique_ptr<std::FILE, decltype(&std::fclose)> log{
		gates ? _wfopen((directory / L"fixture.log").c_str(), L"w") : nullptr, std::fclose};
	if (gates && !log)
	{
		return 2;
	}
	auto* stream = log ? log.get() : stdout;
	std::unique_ptr<void, decltype(&std::free)> baseline{
		snapshots ? _malloc_dbg(4096, _NORMAL_BLOCK, __FILE__, __LINE__) : nullptr, std::free};
	if (snapshots && !baseline)
	{
		return 3;
	}
	std::fprintf(stream, "pid=%lu baseline\n", GetCurrentProcessId());
	std::fflush(stream);
	if (snapshots && !wait_for_checkpoint(grow))
	{
		return 2;
	}
	_CrtMemState before{}, after{}, change{};
	_CrtMemCheckpoint(&before);
	constexpr auto bytes = 128 * 1024;
	void* memory = _malloc_dbg(bytes, _NORMAL_BLOCK, __FILE__, __LINE__);
	void* small = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, 41);
	if (!memory || !small)
	{
		std::free(memory);
		if (small)
		{
			HeapFree(GetProcessHeap(), 0, small);
		}
		return 3;
	}
	std::memset(memory, 1, bytes);
	_CrtMemCheckpoint(&after);
	const bool grew = _CrtMemDifference(&change, &before, &after) != 0;
	const bool verifier = GetModuleHandleW(L"verifier.dll") || GetModuleHandleW(L"vrfcore.dll");
	const auto increase = change.lSizes[_NORMAL_BLOCK];
	std::fprintf(stream, "growth=%zu verifier=%d page_guard=%d\n", increase, verifier, has_guard_page(small));
	std::fflush(stream);
	const bool finished = !snapshots || wait_for_checkpoint(finish) || !gates;
	HeapFree(GetProcessHeap(), 0, small);
	std::free(memory);
	return grew && increase >= bytes && finished ? 0 : 4;
}
