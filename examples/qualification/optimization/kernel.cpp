#include "workload.hpp"

namespace almond::qualification::optimization
{
	namespace
	{

		std::int32_t correct(const Sample& sample)
		{
			const auto value = sample.signal + sample.correction;
			if (value >= 0 && value <= 4095)
			{
				return value;
			}
			return value < 0 ? 0 : 4095;
		}

	} // namespace

	std::uint64_t process(const Sample* samples, std::size_t count)
	{
		std::uint64_t checksum = 0;
		for (std::size_t i = 0; i < count; ++i)
		{
			const auto value = correct(samples[i]);
			const auto weight = (i & 15U) + 1U;
			if (value == 0 || value == 4095)
			{
				checksum += static_cast<std::uint64_t>(value) * weight + 983;
			}
			else
			{
				checksum += static_cast<std::uint64_t>(value) * weight;
			}
		}
		return checksum;
	}

} // namespace almond::qualification::optimization
