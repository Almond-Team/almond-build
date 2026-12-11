#include <array>
#include <cstdio>
#include <omp.h>

bool trial(bool nested)
{
	omp_set_nested(nested ? 1 : 0);
	std::array<int, 2> count{};
	int outer = 0;
#pragma omp parallel num_threads(2)
	{
		const auto worker = omp_get_thread_num();
#pragma omp single
		outer = omp_get_num_threads();
#pragma omp parallel num_threads(2)
		{
#pragma omp single
			count[worker] = omp_get_num_threads();
		}
	}
	std::printf("nested=%d outer=%d inner=%d,%d\n", nested, outer, count[0], count[1]);
	return outer == 2 && count[0] == (nested ? 2 : 1) && count[1] == count[0];
}

int main()
{
	omp_set_dynamic(0);
	return trial(false) && trial(true) ? 0 : 1;
}
