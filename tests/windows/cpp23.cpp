
#include <cstdio>
#include <expected>
#include <windows.h>

int main()
{
	const std::expected<int, int> result{23};
	if (!result || *result != 23 || GetCurrentProcessId() == 0)
	{
		return 1;
	}
	std::puts("almond-build-cpp23");
	return 0;
}
