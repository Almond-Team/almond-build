module;
#include "almond/core.hpp"

export module almond.qualification;
export import :partition;

export int almond_qual_value() noexcept
{
	return almond_qual_core() + almond_qual_offset();
}
