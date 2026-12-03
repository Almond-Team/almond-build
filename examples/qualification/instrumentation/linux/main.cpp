#include <cstdio>

extern "C" int almond_sanitizer_probe(int diagnostic);

int main(int argc, char**)
{
	if (argc != 1)
	{
		return almond_sanitizer_probe(1);
	}
	const int result = almond_sanitizer_probe(0);
	std::printf("clean=%d\n", result);
	return result == 7 ? 0 : 1;
}
