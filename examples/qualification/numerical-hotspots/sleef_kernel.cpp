#include <cmath>
#include <cstddef>
#include <immintrin.h>
#include <sleef.h>

namespace almond::qualification::hotspots
{

	void sleef_sincos(const double* angles, double* sines, double* cosines, std::size_t count)
	{
		std::size_t i = 0;
		for (; count - i >= 4; i += 4)
		{
			const auto result = Sleef_sincosd4_u10avx2(_mm256_loadu_pd(angles + i));
			_mm256_storeu_pd(sines + i, result.x);
			_mm256_storeu_pd(cosines + i, result.y);
		}
		for (; i < count; ++i)
		{
			sines[i] = std::sin(angles[i]);
			cosines[i] = std::cos(angles[i]);
		}
	}

} // namespace almond::qualification::hotspots
