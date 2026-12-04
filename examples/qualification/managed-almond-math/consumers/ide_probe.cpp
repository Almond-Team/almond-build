#include <cstdlib>
#include <fstream>
#include <string>

#include "almond_math_ffi.h"

int main(int argc, char** argv)
{
	if (argc != 2 || std::string(argv[1]) != "Almond Math")
	{
		return 1;
	}

	std::string marker;
	std::ifstream working_directory("working.txt");
	if (!std::getline(working_directory, marker) || marker != "selected working directory")
	{
		return 2;
	}

	std::ifstream resources("../consumers/runtime.txt");
#ifdef _WIN32
	char* manifest = nullptr;
	_dupenv_s(&manifest, nullptr, "RUNFILES_MANIFEST_FILE");
	if (manifest)
	{
		resources.close();
		std::ifstream mapping(manifest);
		std::free(manifest);
		const std::string prefix = "_main/consumers/runtime.txt ";
		for (std::string line; std::getline(mapping, line);)
		{
			if (line.starts_with(prefix))
			{
				resources = std::ifstream(line.substr(prefix.size()));
				break;
			}
		}
	}
#endif

	const auto result = almond_math_value();
	if (!std::getline(resources, marker) || marker != "managed IDE runtime resource" || result != 42)
	{
		return 3;
	}
	std::ofstream("ide-result.txt") << "Almond Math " << result << '\n';
	return 0;
}
