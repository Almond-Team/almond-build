#include <celero/Celero.h>

#include "squares.hpp"

CELERO_MAIN

BASELINE(SumSquares, Scalar, 5, 20'000)
{
	auto values = sample_values;
	celero::DoNotOptimizeAway(values);
	celero::DoNotOptimizeAway(sum_squares(values));
}
