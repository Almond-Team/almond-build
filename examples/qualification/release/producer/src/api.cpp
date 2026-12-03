#include <Eigen/Core>
#include <almond/release_fixture.hpp>
#include <cblas.h>
#include <exception>
#include <windows.h>

namespace almond::release_fixture
{

	float weighted_sum(float first, float second)
	{
		const Eigen::Vector2f input{first, second};
		const Eigen::Vector2f weights{2.0F, 3.0F};
		return cblas_sdot(2, input.data(), 1, weights.data(), 1);
	}

	__declspec(noinline) void qualification_crash()
	{
		RaiseException(0xe0421709, EXCEPTION_NONCONTINUABLE, 0, nullptr);
		std::terminate();
	}

} // namespace almond::release_fixture
