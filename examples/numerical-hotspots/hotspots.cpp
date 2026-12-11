#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <intrin.h>
#include <numbers>
#include <vector>

#include "../simd/kernel.hpp"

namespace almond::qualification::hotspots
{

	void sleef_sincos(const double*, double*, double*, std::size_t);

	namespace
	{

		constexpr auto gemm_tolerance = 1e-12;
		constexpr auto trig_tolerance = 2e-15;
		constexpr std::size_t matrix_count = 16384;
		constexpr std::size_t angle_count = 262147;
		constexpr std::size_t samples = 7;
		using Matrix = std::array<double, 16>;

		template <typename Action>
		double elapsed_ms(Action action)
		{
			const auto start = std::chrono::steady_clock::now();
			action();
			return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - start).count();
		}

		__declspec(noinline) void gemm(const Matrix* left, const Matrix* right, Matrix* output, std::size_t count)
		{
			for (std::size_t i = 0; i < count; ++i)
			{
				for (std::size_t col = 0; col < 4; ++col)
				{
					for (std::size_t row = 0; row < 4; ++row)
					{
						double sum = 0.0;
						for (std::size_t k = 0; k < 4; ++k)
						{
							sum += left[i][row + k * 4] * right[i][k + col * 4];
						}
						output[i][row + col * 4] = sum;
					}
				}
			}
		}

		__declspec(noinline) void scalar_sincos(const double* angles, double* sines, double* cosines, std::size_t count)
		{
			for (std::size_t i = 0; i < count; ++i)
			{
				sines[i] = std::sin(angles[i]);
				cosines[i] = std::cos(angles[i]);
			}
		}

		bool check_matrices(const std::vector<Matrix>& left, const std::vector<Matrix>& right,
		                    const std::vector<Matrix>& result)
		{
			for (std::size_t i = 0; i < result.size(); ++i)
			{
				for (std::size_t cell = 0; cell < 16; ++cell)
				{
					int exact = 0;
					for (std::size_t k = 0; k < 4; ++k)
					{
						const int l = static_cast<int>(left[i][cell % 4 + k * 4] * 128.0);
						const int r = static_cast<int>(right[i][k + cell / 4 * 4] * 128.0);
						exact += l * r;
					}
					if (std::abs(result[i][cell] - exact / 16384.0) > gemm_tolerance)
					{
						return false;
					}
				}
			}
			return true;
		}

		bool measure_gemm()
		{
			std::vector<Matrix> left(matrix_count), right(matrix_count), result(matrix_count);
			for (std::size_t i = 0; i < matrix_count; ++i)
			{
				for (std::size_t cell = 0; cell < 16; ++cell)
				{
					left[i][cell] = (static_cast<int>((127 * i + 71 * cell) % 521) - 260) / 128.0;
					right[i][cell] = (static_cast<int>((41 * i + 131 * cell) % 997) - 498) / 128.0;
				}
			}
			gemm(left.data(), right.data(), result.data(), matrix_count);
			if (!check_matrices(left, right, result))
			{
				return false;
			}
			std::vector<Matrix> batch(matrix_count);
			for (std::size_t sample = 0; sample < samples; ++sample)
			{
				const auto prep = elapsed_ms(
					[&]
					{
						std::copy(left.begin(), left.end(), batch.begin());
					});
				const auto compute = elapsed_ms(
					[&]
					{
						gemm(batch.data(), right.data(), result.data(), matrix_count);
					});
				double checksum = 0;
				const auto reduce = elapsed_ms(
					[&]
					{
						for (const auto& matrix : result)
						{
							checksum += matrix[sample];
						}
					});
				std::printf("gemm,%zu,%.9f,%.9f,%.9f,%.9f\n", sample, prep, compute, reduce, checksum);
			}
			return true;
		}

		bool measure_trig()
		{
			std::vector<double> input(angle_count), angles(angle_count), reference_sine(angle_count),
				reference_cosine(angle_count), sines(angle_count), cosines(angle_count);
			constexpr auto bound = 4.0 * std::numbers::pi_v<double>;
			for (std::size_t i = 0; i < input.size(); ++i)
			{
				input[i] = bound * (2.0 * ((i * 104729U) % angle_count) / angle_count - 1.0);
			}
			input[1] = -0.0;
			scalar_sincos(input.data(), reference_sine.data(), reference_cosine.data(), input.size());
			sleef_sincos(input.data(), sines.data(), cosines.data(), input.size());
			double error = 0.0;
			for (std::size_t i = 0; i < input.size(); ++i)
			{
				if (!std::isfinite(sines[i]) || !std::isfinite(cosines[i]))
				{
					return false;
				}
				error = std::max(
					{error, std::abs(sines[i] - reference_sine[i]), std::abs(cosines[i] - reference_cosine[i])});
			}
			if (error > trig_tolerance || !std::signbit(sines[1]))
			{
				return false;
			}
			std::printf("max_abs_trig_error=%.17g\n", error);
			for (std::size_t sample = 0; sample < samples; ++sample)
			{
				const auto prep = elapsed_ms(
					[&]
					{
						std::copy(input.begin(), input.end(), angles.begin());
					});
				double scalar = 0.0;
				double sleef = 0.0;
				for (std::size_t i = 0; i < 2; ++i)
				{
					if ((sample + i) % 2 == 0)
					{
						scalar = elapsed_ms(
							[&]
							{
								scalar_sincos(angles.data(), reference_sine.data(), reference_cosine.data(),
								              angle_count);
							});
					}
					else
					{
						sleef = elapsed_ms(
							[&]
							{
								sleef_sincos(angles.data(), sines.data(), cosines.data(), angle_count);
							});
					}
				}
				double checksum = 0.0;
				const auto reduce = elapsed_ms(
					[&]
					{
						for (std::size_t i = 0; i < angle_count; ++i)
						{
							checksum += sines[i] + cosines[i];
						}
					});
				std::printf("trig,%zu,%.9f,%.9f,%.9f,%.9f,%.9f\n", sample, prep, scalar, sleef, reduce, checksum);
			}
			return true;
		}

	} // namespace
} // namespace almond::qualification::hotspots

int main()
{
	int cpu[4]{};
	__cpuid(cpu, 1);
	if (!almond::qualification::simd::cpu_supports_avx2() || !(cpu[2] & (1 << 12)))
	{
		std::fputs("The sample comparison requires AVX2 and FMA.\n", stderr);
		return 2;
	}
	using namespace almond::qualification::hotspots;
	return measure_gemm() && measure_trig() ? 0 : 1;
}
