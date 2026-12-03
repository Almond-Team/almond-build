
#include <cstdio>
#include <span>
#include <windows.h>

int main()
{
	int values[]{20, 23};
	const std::span<const int> view{values};
	if (view.front() != 20 || GetCurrentProcessId() == 0)
	{
		return 1;
	}
	std::puts("almond-build-cpp20");
	return 0;
}
