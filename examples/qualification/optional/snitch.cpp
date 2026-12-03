#include <snitch/snitch.hpp>

#include "squares.hpp"

TEST_CASE("square qualification")
{
	CONSTEXPR_CHECK(sum_squares(sample_values) == 188);
}
