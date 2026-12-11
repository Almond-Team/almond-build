#pragma once

#include <cstddef>
#include <cstdint>
#include <limits>
#include <span>
#include <stdexcept>
#include <type_traits>
#include <vector>

#if defined(ALMOND_USE_OPENBLAS)
#include <cblas.h>
#include <lapacke.h>
#endif

namespace almond::qualification::blas
{

	using Index = std::conditional_t<ALMOND_BLAS_INDEX_BITS == 32, std::int32_t, std::int64_t>;
	static_assert(ALMOND_BLAS_INDEX_BITS == 32 || ALMOND_BLAS_INDEX_BITS == 64);
#if defined(ALMOND_USE_OPENBLAS)
	static_assert(sizeof(blasint) == sizeof(Index), "CBLAS index ABI does not match the selected Conan interface");
	static_assert(sizeof(lapack_int) == sizeof(Index), "LAPACKE index ABI does not match the selected Conan interface");
#endif

	enum class Layout
	{
		row_major,
		column_major
	};

	struct MatrixView
	{
		std::span<const double> data;
		std::size_t rows;
		std::size_t columns;
		std::size_t row_stride;
		std::size_t column_stride;

		double at(std::size_t row, std::size_t column) const
		{
			return data[row * row_stride + column * column_stride];
		}
	};

	inline Index index(std::size_t size)
	{
		if (size == 0 || size > static_cast<std::size_t>(std::numeric_limits<Index>::max()))
		{
			throw std::invalid_argument("BLAS dimensions must be positive and fit the selected index ABI");
		}
		return static_cast<Index>(size);
	}

	inline void check_view(const MatrixView& view)
	{
		index(view.rows);
		index(view.columns);
		if (view.data.empty() || !view.row_stride || !view.column_stride)
		{
			throw std::invalid_argument("BLAS matrix needs storage and positive strides");
		}
		const auto last = view.data.size() - 1;
		if (view.rows - 1 > last / view.row_stride ||
		    view.columns - 1 > (last - (view.rows - 1) * view.row_stride) / view.column_stride)
		{
			throw std::invalid_argument("BLAS matrix view exceeds its storage");
		}
		const bool separated_rows = view.columns - 1 <= (view.row_stride - 1) / view.column_stride;
		const bool separated_columns = view.rows - 1 <= (view.column_stride - 1) / view.row_stride;
		if (!separated_rows && !separated_columns)
		{
			throw std::invalid_argument("BLAS matrix strides must separate rows or columns");
		}
	}

	inline std::size_t position(Layout layout, std::size_t row, std::size_t column, std::size_t ld)
	{
		return layout == Layout::row_major ? row * ld + column : column * ld + row;
	}

	struct Input
	{
		const double* from_view;
		Index leading;
		std::vector<double> packed;

		const double* data() const
		{
			return packed.empty() ? from_view : packed.data();
		}
	};

	inline Input prepare(MatrixView view, Layout layout)
	{
		check_view(view);
		const bool row_major = layout == Layout::row_major;
		const auto inner = row_major ? view.column_stride : view.row_stride;
		const auto leading = row_major ? view.row_stride : view.column_stride;
		const auto minimum = row_major ? view.columns : view.rows;
		if (inner == 1 && leading >= minimum && leading <= static_cast<std::size_t>(std::numeric_limits<Index>::max()))
		{
			return {view.data.data(), index(leading), {}};
		}
		Input result{nullptr, index(minimum), std::vector<double>(view.rows * view.columns)};
		for (std::size_t row = 0; row < view.rows; ++row)
		{
			for (std::size_t column = 0; column < view.columns; ++column)
			{
				result.packed[position(layout, row, column, minimum)] = view.at(row, column);
			}
		}
		return result;
	}

	inline std::vector<double> multiply(MatrixView left, MatrixView right, Layout layout)
	{
		if (left.columns != right.rows)
		{
			throw std::invalid_argument("Incompatible GEMM inner dimensions");
		}
		const auto a = prepare(left, layout);
		const auto b = prepare(right, layout);
		const auto leading = layout == Layout::row_major ? right.columns : left.rows;
		if (right.columns > std::vector<double>{}.max_size() / left.rows)
		{
			throw std::length_error("GEMM output exceeds the addressable size");
		}
		std::vector<double> result(left.rows * right.columns);
#if defined(ALMOND_USE_OPENBLAS)
		const auto order = layout == Layout::row_major ? CblasRowMajor : CblasColMajor;
		cblas_dgemm(order, CblasNoTrans, CblasNoTrans, index(left.rows), index(right.columns), index(left.columns), 1.0,
		            a.data(), a.leading, b.data(), b.leading, 0.0, result.data(), index(leading));
#else
		for (std::size_t row = 0; row < left.rows; ++row)
		{
			for (std::size_t column = 0; column < right.columns; ++column)
			{
				for (std::size_t k = 0; k < left.columns; ++k)
				{
					result[position(layout, row, column, leading)] += a.data()[position(layout, row, k, a.leading)] *
					                                                  b.data()[position(layout, k, column, b.leading)];
				}
			}
		}
#endif
		return result;
	}

} // namespace almond::qualification::blas
