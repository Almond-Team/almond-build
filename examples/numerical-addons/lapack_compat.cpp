#include <array>
#include <cmath>
#include <cstdio>

#if defined(ALMOND_CLAPACK)
extern "C" {
#include <f2c.h>
}
extern "C" {
#include <clapack.h>
}
#undef abs
#else
#include <lapacke.h>
#endif

int main()
{
	std::array<double, 4> a{3, 1, 1, 2};
	std::array<double, 2> rhs{9, 8};
#if defined(ALMOND_CLAPACK)
	std::array<integer, 2> pivots{};
	integer n = 2;
	integer columns = 1;
	integer info = 0;
	dgesv_(&n, &columns, a.data(), &n, pivots.data(), rhs.data(), &n, &info);
#else
	std::array<lapack_int, 2> pivots{};
	const auto info = LAPACKE_dgesv(LAPACK_COL_MAJOR, 2, 1, a.data(), 2, pivots.data(), rhs.data(), 2);
#endif
	if (info || std::abs(rhs[0] - 2) > 1e-12 || std::abs(rhs[1] - 3) > 1e-12)
	{
		return 1;
	}
	std::printf("gesv x=(%.12g, %.12g) absolute tolerance=1e-12\n", rhs[0], rhs[1]);
}
