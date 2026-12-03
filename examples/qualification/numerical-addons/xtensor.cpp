#include <cstdio>
#include <xtensor/containers/xarray.hpp>

int main()
{
	const xt::xarray<int> batch = {{{1, 2, 3}}, {{4, 5, 6}}};
	const xt::xarray<int> offsets = {{{0}, {10}, {20}, {30}}};
	const xt::xarray<int> output = batch + offsets;
	const auto shape = output.shape();
	if (shape.size() != 3 || shape[0] != 2 || shape[1] != 4 || shape[2] != 3)
	{
		return 1;
	}
	for (std::size_t sample = 0; sample < 2; ++sample)
	{
		for (std::size_t row = 0; row < 4; ++row)
		{
			for (std::size_t column = 0; column < 3; ++column)
			{
				if (output(sample, row, column) != static_cast<int>(1 + sample * 3 + row * 10 + column))
				{
					return 1;
				}
			}
		}
	}
	std::puts("broadcast [2,1,3] + [1,4,1] -> [2,4,3], all 24 elements exact");
}
