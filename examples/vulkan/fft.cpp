#include "device.hpp"

#define VKFFT_BACKEND 0
#include <array>
#include <cmath>
#include <complex>
#include <iomanip>
#include <numbers>
#include <vkFFT.h>

namespace
{

	namespace vk = almond::qualification::vk;
	constexpr size_t elements = 64;
	constexpr double tolerance = 2e-4;

	struct Plan
	{
		VkFFTApplication handle{};

		Plan() = default;
		Plan(const Plan&) = delete;
		Plan& operator=(const Plan&) = delete;
		~Plan()
		{
			deleteVkFFT(&handle);
		}
	};

	void check(VkFFTResult result, std::string_view operation)
	{
		if (result != VKFFT_SUCCESS)
		{
			throw std::runtime_error(std::string(operation) + " failed (" + std::to_string(result) + ")");
		}
	}

	void forward_fft(vk::Device& gpu)
	{
		using Clock = std::chrono::steady_clock;
		using std::chrono::nanoseconds;
		std::array<float, 2 * elements> original{};
		for (size_t i = 0; i < elements; ++i)
		{
			original[2 * i] = static_cast<float>(static_cast<int>(i % 7) - 3) / 4;
			original[2 * i + 1] = static_cast<float>(static_cast<int>(i % 5) - 2) / 8;
		}
		vk::Buffer buffer(gpu);
		uint64_t bytes = sizeof(original);
		buffer.create(bytes, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT |
		                         VK_BUFFER_USAGE_TRANSFER_DST_BIT);
		Plan plan;
		vk::Submission work(gpu);
		work.create();

		VkFFTConfiguration configuration{};
		configuration.FFTdim = 1;
		configuration.size[0] = elements;
		configuration.numberBatches = 1;
		configuration.physicalDevice = &gpu.physical;
		configuration.device = &gpu.logical;
		configuration.queue = &gpu.queue;
		configuration.commandPool = &work.pool;
		configuration.fence = &work.fence;
		configuration.bufferSize = &bytes;
		configuration.buffer = &buffer.handle;
		check(initializeVkFFT(&plan.handle, configuration), "initializeVkFFT");
		vk::check(vkResetFences(gpu.logical, 1, &work.fence), "vkResetFences after FFT setup");

		const auto upload = Clock::now();
		std::copy(original.begin(), original.end(), static_cast<float*>(buffer.mapped));
		buffer.make_visible(true);
		const auto uploaded = Clock::now();
		work.begin();
		buffer.barrier(work.command, VK_PIPELINE_STAGE_HOST_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
		               VK_ACCESS_HOST_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT);
		VkFFTLaunchParams params{};
		params.commandBuffer = &work.command;
		params.buffer = &buffer.handle;
		work.timestamp(0);
		check(VkFFTAppend(&plan.handle, -1, &params), "VkFFTAppend forward");
		work.timestamp(1);
		buffer.barrier(work.command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
		               VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_HOST_READ_BIT);
		work.submit();
		const auto readback = Clock::now();
		buffer.make_visible(false);
		std::array<float, 2 * elements> checked{};
		std::copy_n(static_cast<const float*>(buffer.mapped), checked.size(), checked.begin());
		const auto copied = Clock::now();

		double max_error{};
		std::cout << std::setprecision(17);
		for (size_t k = 0; k < elements; ++k)
		{
			std::complex<double> expected{};
			for (size_t sample = 0; sample < elements; ++sample)
			{
				const auto angle = -2.0 * std::numbers::pi * static_cast<double>(k * sample) / elements;
				expected +=
					std::complex<double>(original[2 * sample], original[2 * sample + 1]) * std::polar(1.0, angle);
			}
			const std::complex<double> actual(checked[2 * k], checked[2 * k + 1]);
			const double error = std::abs(actual - expected);
			if (!std::isfinite(error) || error > tolerance)
			{
				throw std::runtime_error("VkFFT/CPU reference mismatch at frequency " + std::to_string(k));
			}
			max_error = std::max(max_error, error);
			std::cout << "sample=" << k << ',' << original[2 * k] << ',' << original[2 * k + 1] << ',' << actual.real()
			          << ',' << actual.imag() << ',' << expected.real() << ',' << expected.imag() << '\n';
		}
		std::cout << "operation=forward-c2c-fp32\nelements=" << elements << "\nmax_absolute_error=" << max_error
		          << "\ntolerance=" << tolerance
		          << "\nupload_ns=" << std::chrono::duration_cast<nanoseconds>(uploaded - upload).count()
		          << "\nreadback_ns=" << std::chrono::duration_cast<nanoseconds>(copied - readback).count() << '\n';
	}

} // namespace

int main()
{
	try
	{
		vk::Device gpu;
		gpu.open(true);
		gpu.describe();
		forward_fft(gpu);
		std::cout << "validation_errors=" << gpu.validation_errors.load()
		          << "\nloader_errors=" << gpu.loader_errors.load()
		          << "\nresult=" << (gpu.validation_errors ? "failed" : "pass") << '\n';
		return gpu.validation_errors ? 1 : 0;
	}
	catch (const std::exception& error)
	{
		std::cerr << "vkfft_qualification: " << error.what() << '\n';
		return 1;
	}
}
