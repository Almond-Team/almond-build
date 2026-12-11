#define CL_TARGET_OPENCL_VERSION 200
#include <CL/cl.h>
#include <clblast_c.h>

#define WIN32_LEAN_AND_MEAN
#include <algorithm>
#include <array>
#include <cmath>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>
#include <windows.h>

namespace
{

	void check(int status, std::string_view operation)
	{
		if (status)
		{
			throw std::runtime_error(std::string(operation) + " failed (" + std::to_string(status) + ")");
		}
	}

	std::string info(cl_device_id device, cl_device_info key)
	{
		size_t size{};
		check(clGetDeviceInfo(device, key, 0, nullptr, &size), "OpenCL device string size");
		std::string value(size, '\0');
		check(clGetDeviceInfo(device, key, size, value.data(), nullptr), "OpenCL device string");
		value.resize(size - 1);
		return value;
	}

	cl_device_id intel_gpu()
	{
		cl_uint count{};
		check(clGetPlatformIDs(0, nullptr, &count), "OpenCL platform count");
		std::vector<cl_platform_id> platforms(count);
		check(clGetPlatformIDs(count, platforms.data(), nullptr), "OpenCL platforms");
		for (auto platform : platforms)
		{
			cl_uint device_count{};
			const auto status = clGetDeviceIDs(platform, CL_DEVICE_TYPE_GPU, 0, nullptr, &device_count);
			if (status == CL_DEVICE_NOT_FOUND)
			{
				continue;
			}
			check(status, "OpenCL GPU count");
			std::vector<cl_device_id> devices(device_count);
			check(clGetDeviceIDs(platform, CL_DEVICE_TYPE_GPU, device_count, devices.data(), nullptr), "OpenCL GPUs");
			for (auto device : devices)
			{
				cl_uint vendor{};
				check(clGetDeviceInfo(device, CL_DEVICE_VENDOR_ID, sizeof(vendor), &vendor, nullptr),
				      "OpenCL vendor ID");
				if (vendor == 0x8086)
				{
					return device;
				}
			}
		}
		throw std::runtime_error("No Intel OpenCL GPU was enumerated");
	}

	struct Job
	{
		cl_context context{};
		cl_command_queue queue{};
		std::array<cl_mem, 3> buffers{};
		std::array<cl_event, 5> events{};

		Job() = default;
		Job(const Job&) = delete;
		Job& operator=(const Job&) = delete;

		~Job()
		{
			if (queue)
			{
				clFinish(queue);
			}
			for (auto event : events)
			{
				if (event)
				{
					clReleaseEvent(event);
				}
			}
			for (auto buffer : buffers)
			{
				if (buffer)
				{
					clReleaseMemObject(buffer);
				}
			}
			if (queue)
			{
				clReleaseCommandQueue(queue);
			}
			if (context)
			{
				clReleaseContext(context);
			}
		}
	};

	cl_ulong elapsed(cl_event event)
	{
		cl_ulong start{};
		cl_ulong end{};
		check(clGetEventProfilingInfo(event, CL_PROFILING_COMMAND_START, sizeof(start), &start, nullptr),
		      "OpenCL event start");
		check(clGetEventProfilingInfo(event, CL_PROFILING_COMMAND_END, sizeof(end), &end, nullptr), "OpenCL event end");
		if (end < start)
		{
			throw std::runtime_error("Invalid OpenCL event timestamps");
		}
		return end - start;
	}

	void gemm(cl_device_id device)
	{
		constexpr size_t rows = 2;
		constexpr size_t cols = 4;
		constexpr size_t inner = 3;
		constexpr size_t lda = 4;
		constexpr size_t ldb = 5;
		constexpr size_t ldc = 6;
		constexpr float padding = -200.0f;
		constexpr float tolerance = 1e-4f;
		const std::array<float, rows * lda> a{1, 2, -1, padding, 3, 0, 4, padding};
		const std::array<float, inner * ldb> b{2, 3, 4, 5, padding, -1, 2, 7, 0, padding, 3, 0, 5, -2, padding};
		std::array<float, rows * ldc> c;
		c.fill(padding);

		Job job;
		cl_int status{};
		job.context = clCreateContext(nullptr, 1, &device, nullptr, nullptr, &status);
		check(status, "clCreateContext");
		const cl_queue_properties options[] = {CL_QUEUE_PROPERTIES, CL_QUEUE_PROFILING_ENABLE, 0};
		job.queue = clCreateCommandQueueWithProperties(job.context, device, options, &status);
		check(status, "clCreateCommandQueueWithProperties");
		const std::array sizes{sizeof(a), sizeof(b), sizeof(c)};
		const std::array<const void*, 3> input{a.data(), b.data(), c.data()};
		for (size_t i = 0; i < job.buffers.size(); ++i)
		{
			job.buffers[i] = clCreateBuffer(job.context, CL_MEM_READ_WRITE, sizes[i], nullptr, &status);
			check(status, "clCreateBuffer");
			check(clEnqueueWriteBuffer(job.queue, job.buffers[i], CL_FALSE, 0, sizes[i], input[i], 0, nullptr,
			                           &job.events[i]),
			      "clEnqueueWriteBuffer");
		}
		check(CLBlastSgemm(CLBlastLayoutRowMajor, CLBlastTransposeNo, CLBlastTransposeNo, rows, cols, inner, 1.0f,
		                   job.buffers[0], 0, lda, job.buffers[1], 0, ldb, 0.0f, job.buffers[2], 0, ldc, &job.queue,
		                   &job.events[3]),
		      "CLBlastSgemm");
		check(
			clEnqueueReadBuffer(job.queue, job.buffers[2], CL_TRUE, 0, sizeof(c), c.data(), 0, nullptr, &job.events[4]),
			"clEnqueueReadBuffer");

		float error{};
		for (size_t row = 0; row < rows; ++row)
		{
			for (size_t column = 0; column < ldc; ++column)
			{
				float expected = padding;
				if (column < cols)
				{
					expected = 0;
					for (size_t k = 0; k < inner; ++k)
					{
						expected += a[row * lda + k] * b[k * ldb + column];
					}
				}
				const float actual = c[row * ldc + column];
				if (!std::isfinite(actual) || std::abs(actual - expected) > tolerance)
				{
					throw std::runtime_error("CLBlast result or output padding differs from the CPU reference");
				}
				error = (std::max)(error, std::abs(actual - expected));
			}
		}
		char loader[MAX_PATH]{};
		if (const auto module = GetModuleHandleA("OpenCL.dll"))
		{
			GetModuleFileNameA(module, loader, sizeof(loader));
		}
		std::cout << "device=" << info(device, CL_DEVICE_NAME) << "\ndriver=" << info(device, CL_DRIVER_VERSION)
		          << "\nopencl=" << info(device, CL_DEVICE_VERSION) << "\nloader=" << loader
		          << "\noperation=sgemm-row-major\nshape=2x3 * "
		             "3x4\nleading_dimensions=4,5,6"
		          << "\nmax_absolute_error=" << error << "\ntolerance=" << tolerance
		          << "\nupload_ns=" << elapsed(job.events[0]) + elapsed(job.events[1]) + elapsed(job.events[2])
		          << "\nclblast_event_ns=" << elapsed(job.events[3]) << "\nreadback_ns=" << elapsed(job.events[4])
		          << "\nresult=pass\n";
	}

} // namespace

int main()
{
	try
	{
		gemm(intel_gpu());
		return 0;
	}
	catch (const std::exception& error)
	{
		std::cerr << "opencl_qualification: " << error.what() << '\n';
		return 1;
	}
}
