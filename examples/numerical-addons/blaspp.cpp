#include <array>
#include <blas.hh>
#include <cmath>
#include <cstdio>

int main()
{
	const std::array<double, 6> left{1, 4, 2, 5, 3, 6};
	const std::array<double, 6> right{7, 9, 11, 8, 10, 12};
	const std::array<double, 4> expected{58, 139, 64, 154};
	std::array<double, 4> result{};
	blas::gemm(blas::Layout::ColMajor, blas::Op::NoTrans, blas::Op::NoTrans, 2, 2, 3, 1.0, left.data(), 2, right.data(),
	           3, 0.0, result.data(), 2);
	for (std::size_t i = 0; i < result.size(); ++i)
	{
		if (std::abs(result[i] - expected[i]) > 1e-12)
		{
			return 1;
		}
	}
	std::puts("BLAS++ rectangular column-major GEMM passed");
}
