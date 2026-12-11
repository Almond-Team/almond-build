#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <string>

#include "almond/math.hpp"

namespace
{
	std::string environment(const char* name)
	{
#ifdef _WIN32
		char* value = nullptr;
		_dupenv_s(&value, nullptr, name);
		std::string result = value ? value : "";
		std::free(value);
		return result;
#else
		const char* value = std::getenv(name);
		return value ? value : "";
#endif
	}

	std::filesystem::path resource_path()
	{
		const std::string relative = "extensions/notes.txt";
		const std::string key = "_main/" + relative;
		std::ifstream manifest(environment("RUNFILES_MANIFEST_FILE"));
		for (std::string line; std::getline(manifest, line);)
		{
			if (line.starts_with(key + " "))
			{
				return line.substr(key.size() + 1);
			}
		}
		return std::filesystem::path(environment("TEST_SRCDIR")) / key;
	}
} // namespace

int main()
{
	std::ifstream input(resource_path());
	std::string line;
	return (std::getline(input, line) && line == "Almond Math managed package" && almond::math::value() == 42) ? 0 : 1;
}
