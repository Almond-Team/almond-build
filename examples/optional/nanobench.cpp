#define ANKERL_NANOBENCH_IMPLEMENT
#include <nanobench.h>

#include "squares.hpp"

int main()
{
	auto values = sample_values;
	ankerl::nanobench::Bench()
		.unit("operation")
		.epochs(5)
		.minEpochIterations(1024)
		.run("SumSquares",
		     [&]
		     {
				 ankerl::nanobench::doNotOptimizeAway(values);
				 ankerl::nanobench::doNotOptimizeAway(sum_squares(values));
			 });
}
