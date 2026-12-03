#include <qualification_blas/matrix.hpp>

#define WIN32_LEAN_AND_MEAN
#include <array>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <windows.h>

int main()
{
	namespace blas = almond::qualification::blas;
	constexpr std::array<double, 4> left{1, 2, 3, 4};
	constexpr std::array<double, 4> right{5, 6, 7, 8};
	const auto product = blas::multiply({left, 2, 2, 2, 1}, {right, 2, 2, 2, 1}, blas::Layout::row_major);
	if (product.size() != 4 || product[0] != 19 || product[1] != 22 || product[2] != 43 || product[3] != 50)
	{
		return 1;
	}
	const auto module = GetModuleHandleA("openblas.dll");
	char library[MAX_PATH]{};
	if (!module || !GetModuleFileNameA(module, library, sizeof(library)))
	{
		return 2;
	}
	std::cout << "gemm=19,22,43,50\nopenblas=" << library << '\n';
	if (const char* path = std::getenv("ALMOND_QUAL_IDE_REPORT"))
	{
		std::ofstream report(path);
		report << "gemm=19,22,43,50\nopenblas=" << library << '\n';
		if (!report)
		{
			return 3;
		}
	}
}
