#include <array>
#include <cmath>
#include <cstdio>
#include <string_view>

#if defined(ALMOND_ONEMKL)
#include <mkl.h>
#else
#include <blis.h>
#endif

namespace
{

	bool within_tolerance(double actual, double expected)
	{
		return std::abs(actual - expected) <= 1e-12;
	}

	bool multiply()
	{
		constexpr std::array<double, 8> left{1, 2, 3, 0, 4, 5, 6, 0};
		constexpr std::array<double, 6> right{7, 8, 9, 10, 11, 12};
		constexpr std::array<double, 4> expected{58, 64, 139, 154};
		std::array<double, 4> result{};
		cblas_dgemm(CblasRowMajor, CblasNoTrans, CblasNoTrans, 2, 2, 3, 1, left.data(), 4, right.data(), 2, 0,
		            result.data(), 2);
		for (std::size_t i = 0; i < result.size(); ++i)
		{
			if (!within_tolerance(result[i], expected[i]))
			{
				return false;
			}
		}
		return true;
	}

} // namespace

int main(int argc, char** argv)
{
#if defined(ALMOND_ONEMKL)
	static_assert(sizeof(MKL_INT) * 8 == ALMOND_VENDOR_INDEX_BITS);
	static_assert(sizeof(lapack_int) * 8 == ALMOND_VENDOR_INDEX_BITS);
	std::array<char, 256> version{};
	MKLVersion fields{};
	mkl_get_version(&fields);
	mkl_get_version_string(version.data(), static_cast<int>(version.size()));
	const auto threads = mkl_get_max_threads();
	std::array<double, 4> matrix{3, 1, 1, 2};
	std::array<double, 2> rhs{9, 8};
	std::array<lapack_int, 2> pivot{};
	const auto solve = LAPACKE_dgesv(LAPACK_ROW_MAJOR, 2, 1, matrix.data(), 2, pivot.data(), rhs.data(), 1);
	if (argc != 1 || threads != 1 || solve || !within_tolerance(rhs[0], 2) || !within_tolerance(rhs[1], 3) ||
	    !multiply())
	{
		return 1;
	}
	(void)argv;
	std::printf("oneMKL version=%d.%d.%d index_bits=%d threading=sequential "
	            "threads=%d\n%s\n",
	            fields.MajorVersion, fields.MinorVersion, fields.UpdateVersion, ALMOND_VENDOR_INDEX_BITS, threads,
	            version.data());
#else
	const auto actual_bits = static_cast<long long>(bli_info_get_blas_int_type_size());
	const std::string_view arch = bli_arch_string(bli_arch_query_id());
	const std::string_view threading =
		bli_info_get_enable_openmp() ? "openmp" : (bli_info_get_enable_pthreads() ? "pthreads" : "sequential");
	const auto requested = argc == 4 ? std::string_view{argv[1]} : "";
	if (argc != 4 || (requested != "32" && requested != "64"))
	{
		return 2;
	}
	if (actual_bits != (requested == "32" ? 32 : 64) || sizeof(f77_int) * 8 != static_cast<std::size_t>(actual_bits) ||
	    arch != argv[2] || threading != argv[3])
	{
		std::fprintf(stderr,
		             "BLIS expected ABI=%s ISA=%s threading=%s, found ABI=%lld "
		             "ISA=%s threading=%s\n",
		             argv[1], argv[2], argv[3], actual_bits, arch.data(), threading.data());
		return 2;
	}
	if (!multiply())
	{
		return 1;
	}
	std::printf("BLIS version=%s index_bits=%lld ISA=%s threading=%s\n", bli_info_get_version_str(), actual_bits,
	            arch.data(), threading.data());
#endif
	std::puts("CBLAS padded row-major GEMM passed, absolute tolerance=1e-12");
}
