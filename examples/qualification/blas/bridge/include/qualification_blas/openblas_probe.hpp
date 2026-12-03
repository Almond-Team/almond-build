#pragma once

#include <array>
#include <chrono>
#include <cmath>
#include <cstdio>

#include "matrix.hpp"

#if !defined(EIGEN_USE_BLAS) || !defined(EIGEN_USE_LAPACKE) || EIGEN_MAX_ALIGN_BYTES != 16
#error "The Eigen BLAS interface must be exported by the Conan bridge"
#endif
#include <Eigen/Dense>

namespace almond::qualification::blas
{

	inline bool verify_openblas(int threads, double tolerance)
	{
		openblas_set_num_threads(threads);
		const auto actual = openblas_get_num_threads();
		const auto near = [tolerance](double value, double expected)
		{
			return std::abs(value - expected) <= tolerance;
		};
		std::array<double, 4> coefficients{3, 1, 1, 2};
		std::array<double, 2> rhs{9, 8};
		std::array<lapack_int, 2> pivot{};
		const auto solve = LAPACKE_dgesv(LAPACK_ROW_MAJOR, 2, 1, coefficients.data(), 2, pivot.data(), rhs.data(), 1);
		std::array<double, 4> positive{4, 2, 2, 3};
		const auto factor = LAPACKE_dpotrf(LAPACK_ROW_MAJOR, 'L', 2, positive.data(), 2);
		constexpr std::array<double, 5> a{1, 0, 2, 0, 3};
		constexpr std::array<double, 5> b{4, 0, 5, 0, 6};
		if (actual != threads || solve || factor || !near(rhs[0], 2) || !near(rhs[1], 3) || !near(positive[0], 2) ||
		    !near(positive[2], 1) || !near(positive[3], std::sqrt(2.0)) ||
		    !near(cblas_ddot(3, a.data(), 2, b.data(), 2), 32))
		{
			return false;
		}

		constexpr Eigen::Index n = 384;
		const Eigen::MatrixXd left = Eigen::MatrixXd::Constant(n, n, 0.125);
		const Eigen::MatrixXd right = Eigen::MatrixXd::Constant(n, n, 0.5);
		Eigen::MatrixXd result(n, n);
		const auto start = std::chrono::steady_clock::now();
		for (int repeat = 0; repeat < 8; ++repeat)
		{
			result.noalias() = left * right;
		}
		const auto time = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - start).count();
		if (!near(result.minCoeff(), 24.0) || !near(result.maxCoeff(), 24.0))
		{
			return false;
		}
		std::printf("eigen_gemm_ms=%.6f\n", time);
		std::printf("backend=openblas\ncore=%s\nthreading=%d\nthreads=%d\nconfig=%"
		            "s\neigen_align=%d\n",
		            openblas_get_corename(), openblas_get_parallel(), actual, openblas_get_config(),
		            EIGEN_MAX_ALIGN_BYTES);
		std::puts("operations=gemm,ddot,dgesv,dpotrf,eigen-gemm");
		return true;
	}

} // namespace almond::qualification::blas
