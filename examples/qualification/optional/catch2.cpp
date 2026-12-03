#include <catch2/catch_session.hpp>
#include <catch2/catch_test_macros.hpp>

#include "squares.hpp"

TEST_CASE("square qualification")
{
	CHECK(sum_squares(sample_values) == 188);
}

int main(int argc, char** argv)
{
	return Catch::Session().run(argc, argv);
}
