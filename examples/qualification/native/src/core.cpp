#include "almond/core.hpp"
#include "almond/detail.hpp"

int almond_qual_core() noexcept
{
	return almond_qual_detail() + 2;
}
