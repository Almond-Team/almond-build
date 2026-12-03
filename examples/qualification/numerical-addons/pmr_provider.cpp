#include "pmr.hpp"

std::pmr::vector<double> double_samples(std::span<const double> input, std::pmr::memory_resource& consumer_resource)
{
	std::pmr::vector<double> result(&consumer_resource);
	result.reserve(input.size());
	for (const auto sample : input)
	{
		result.push_back(2 * sample);
	}
	return result;
}
