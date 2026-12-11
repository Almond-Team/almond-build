#include <catch2/benchmark/catch_benchmark.hpp>
#include <catch2/catch_session.hpp>
#include <catch2/catch_test_macros.hpp>

#include "squares.hpp"

TEST_CASE("measure the same operation as the functional test")
{
	auto values = sample_values;
	CHECK(sum_squares(values) == 188);
	BENCHMARK_ADVANCED("SumSquares")(Catch::Benchmark::Chronometer meter)
	{
		meter.measure(
			[&](int run)
			{
				values[0] = run % 8;
				return sum_squares(values);
			});
	};
}

int main(int argc, char** argv)
{
	return Catch::Session().run(argc, argv);
}
