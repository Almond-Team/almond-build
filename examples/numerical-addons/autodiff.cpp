#include <autodiff/forward/dual.hpp>
#include <cmath>
#include <cstdio>

autodiff::dual surface(autodiff::dual x, autodiff::dual y)
{
	return x * x * y + sin(y);
}

int main()
{
	autodiff::dual x = 2;
	autodiff::dual y = 1;
	const double dx = autodiff::derivative(surface, autodiff::wrt(x), autodiff::at(x, y));
	const double dy = autodiff::derivative(surface, autodiff::wrt(y), autodiff::at(x, y));
	if (std::abs(dx - 4.0) > 1e-12 || std::abs(dy - (4.0 + std::cos(1.0))) > 1e-12)
	{
		return 1;
	}
	std::printf("autodiff dual double gradient=(%.12g, %.12g)\n", dx, dy);
}
