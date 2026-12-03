#pragma once

#include <cstddef>
#include <cstdint>

namespace almond::qualification::optimization
{

	struct Sample
	{
		std::int32_t signal;
		std::int32_t correction;
	};

	std::uint64_t process(const Sample* samples, std::size_t count);

} // namespace almond::qualification::optimization
