#include <manifest_scale.hpp>

#include "almond/core.hpp"
#include "almond/math.hpp"

int almond::math::value() noexcept
{
	return base() * fixture_scale;
}
