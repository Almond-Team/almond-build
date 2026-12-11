#include <array>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <lapack.hh>

int main()
{
	std::array<double, 4> a{3, 1, 1, 2};
	std::array<double, 2> rhs{9, 8};
	std::array<std::int64_t, 2> pivots{};
	const auto info = lapack::gesv(2, 1, a.data(), 2, pivots.data(), rhs.data(), 2);
	if (info || std::abs(rhs[0] - 2) > 1e-12 || std::abs(rhs[1] - 3) > 1e-12)
	{
		return 1;
	}
	std::puts("LAPACK++ LP64-backed gesv passed");
}
