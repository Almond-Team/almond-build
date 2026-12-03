#include <string_view>

#include "almond/diagnostic_probe.hpp"

int main(int argc, char** argv)
{
	if (argc != 2)
	{
		return 2;
	}
	const std::string_view test = argv[1];
	if (test == "left")
	{
		return almond::qualification::branch(-3) == 7 ? 0 : 3;
	}
	if (test == "right")
	{
		return almond::qualification::branch(3) == 8 ? 0 : 4;
	}
	if (test == "asan")
	{
		return almond::qualification::address_control();
	}
	if (test == "ubsan")
	{
		return almond::qualification::overflow_control(argc - 1);
	}
	return 5;
}
