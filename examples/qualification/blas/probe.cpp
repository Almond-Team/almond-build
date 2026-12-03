#include <array>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <qualification_blas/matrix.hpp>
#include <string_view>

#if defined(ALMOND_USE_OPENBLAS)
#include <qualification_blas/openblas_probe.hpp>
#endif

namespace
{

	namespace blas = almond::qualification::blas;
	constexpr double tolerance = 1e-12;

	bool near(double actual, double expected)
	{
		return std::abs(actual - expected) <= tolerance;
	}

	bool verify_rectangular()
	{
		constexpr std::array<double, 8> left{1, 2, 3, 0, 4, 5, 6, 0};
		constexpr std::array<double, 12> right{7, 8, 2, 1, 9, 10, 3, -2, 11, 12, 5, 3};
		constexpr std::array<double, 8> expected{58, 64, 23, 6, 139, 154, 53, 12};
		const blas::MatrixView row_left{left, 2, 3, 4, 1};
		const blas::MatrixView row_right{right, 3, 4, 4, 1};
		if (!blas::prepare(row_left, blas::Layout::row_major).packed.empty())
		{
			return false;
		}
		const auto row = blas::multiply(row_left, row_right, blas::Layout::row_major);

		constexpr std::array<double, 12> strided{1, 0, 2, 0, 3, 0, 4, 0, 5, 0, 6, 0};
		constexpr std::array<double, 12> column_right{7, 9, 11, 8, 10, 12, 2, 3, 5, 1, -2, 3};
		const blas::MatrixView strided_left{strided, 2, 3, 6, 2};
		const blas::MatrixView column_input{column_right, 3, 4, 1, 3};
		if (blas::prepare(strided_left, blas::Layout::column_major).packed.size() != 6 ||
		    !blas::prepare(column_input, blas::Layout::column_major).packed.empty())
		{
			return false;
		}
		const auto column = blas::multiply(strided_left, column_input, blas::Layout::column_major);
		for (std::size_t r = 0; r < 2; ++r)
		{
			for (std::size_t c = 0; c < 4; ++c)
			{
				if (!near(row[r * 4 + c], expected[r * 4 + c]) || !near(column[c * 2 + r], expected[r * 4 + c]))
				{
					return false;
				}
			}
		}
		return true;
	}

	bool invalid_views_rejected()
	{
		constexpr std::array<double, 4> storage{1, 2, 3, 4};
		for (const blas::MatrixView& view : std::array{
				 blas::MatrixView{storage, 2, 2, 0, 1},
				 blas::MatrixView{storage, 2, 2, 2, 2},
				 blas::MatrixView{storage, 2, 2, 2, 4},
			 })
		{
			try
			{
				blas::prepare(view, blas::Layout::row_major);
				return false;
			}
			catch (const std::invalid_argument&)
			{}
		}
		try
		{
			blas::index(static_cast<std::size_t>(std::numeric_limits<blas::Index>::max()) + 1);
			return false;
		}
		catch (const std::invalid_argument&)
		{
			return true;
		}
	}

} // namespace

int main(int argc, char** argv)
{
	if (!verify_rectangular() || !invalid_views_rejected())
	{
		return 1;
	}
	std::printf("index_bits=%d\nmax_absolute_error=%.1e\n", ALMOND_BLAS_INDEX_BITS, tolerance);
#if defined(ALMOND_USE_OPENBLAS)
	int threads = 1;
	if (argc == 2)
	{
		const std::string_view text{argv[1]};
		const auto end = text.data() + text.size();
		const auto parsed = std::from_chars(text.data(), end, threads);
		if (parsed.ec != std::errc{} || parsed.ptr != end || threads < 1)
		{
			return 2;
		}
	}
	else if (argc != 1)
	{
		return 2;
	}
	return blas::verify_openblas(threads, tolerance) ? 0 : 1;
#else
	if (argc != 1)
	{
		return 2;
	}
	(void)argv;
	std::puts("backend=none\noperations=gemm");
#endif
}
