#if defined(ALMOND_QUAL_VMA)
#define VMA_IMPLEMENTATION
#endif
#include "device.hpp"

#if defined(ALMOND_QUAL_RENDERDOC)
#include <renderdoc_app.h>
#endif
#if defined(ALMOND_QUAL_TRACY)
#include <thread>
#include <tracy/Tracy.hpp>
#include <tracy/TracyVulkan.hpp>
#endif

#include <array>
#include <filesystem>
#include <fstream>

namespace
{

	namespace vk = almond::qualification::vk;
	constexpr uint32_t element_count = 257;
	constexpr uint32_t local_size = 64;

	struct Arguments
	{
		std::filesystem::path shader;
		uint32_t vendor{};
		uint32_t addend{7};
		bool validation{};
		bool capture{};
	};

	Arguments arguments(int argc, char** argv)
	{
		Arguments result;
		for (int index = 1; index < argc; ++index)
		{
			const std::string_view flag = argv[index];
			if (flag == "--validation")
			{
				result.validation = true;
			}
			else if (flag == "--capture")
			{
				result.capture = true;
			}
			else if (flag == "--shader" && index + 1 < argc)
			{
				result.shader = argv[++index];
			}
			else if (flag == "--vendor" && index + 1 < argc)
			{
				result.vendor = std::stoul(argv[++index], nullptr, 0);
			}
			else if (flag == "--addend" && index + 1 < argc)
			{
				result.addend = std::stoul(argv[++index]);
			}
			else
			{
				throw std::invalid_argument("Unknown or incomplete Vulkan probe option: " + std::string(flag));
			}
		}
		return result;
	}

	std::vector<uint32_t> load_shader(const std::filesystem::path& path)
	{
		std::ifstream input(path, std::ios::binary | std::ios::ate);
		const auto size = input.tellg();
		if (size < 20 || size % sizeof(uint32_t))
		{
			throw std::runtime_error("Invalid SPIR-V size in " + path.string());
		}
		std::vector<uint32_t> words(static_cast<size_t>(size) / sizeof(uint32_t));
		input.seekg(0);
		if (!input.read(reinterpret_cast<char*>(words.data()), size) || words.front() != 0x07230203)
		{
			throw std::runtime_error("Invalid SPIR-V module in " + path.string());
		}
		return words;
	}

	struct Pipeline
	{
		VkDevice device;
		VkDescriptorSetLayout bindings{};
		VkDescriptorPool pool{};
		VkDescriptorSet descriptors{};
		VkShaderModule shader{};
		VkPipelineLayout layout{};
		VkPipeline pipeline{};

		explicit Pipeline(VkDevice device) : device(device) {}
		Pipeline(const Pipeline&) = delete;
		Pipeline& operator=(const Pipeline&) = delete;

		~Pipeline()
		{
			if (pipeline)
			{
				vkDestroyPipeline(device, pipeline, nullptr);
			}
			if (layout)
			{
				vkDestroyPipelineLayout(device, layout, nullptr);
			}
			if (shader)
			{
				vkDestroyShaderModule(device, shader, nullptr);
			}
			if (pool)
			{
				vkDestroyDescriptorPool(device, pool, nullptr);
			}
			if (bindings)
			{
				vkDestroyDescriptorSetLayout(device, bindings, nullptr);
			}
		}

		void create(const std::filesystem::path& path, const vk::Buffer& input, const vk::Buffer& output)
		{
			const auto words = load_shader(path);
			VkShaderModuleCreateInfo shader_info{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
			shader_info.codeSize = words.size() * sizeof(uint32_t);
			shader_info.pCode = words.data();
			vk::check(vkCreateShaderModule(device, &shader_info, nullptr, &shader), "vkCreateShaderModule");
			const VkDescriptorSetLayoutBinding entries[] = {
				{0, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, nullptr},
				{1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, nullptr},
			};
			VkDescriptorSetLayoutCreateInfo binding_info{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
			binding_info.bindingCount = 2;
			binding_info.pBindings = entries;
			vk::check(vkCreateDescriptorSetLayout(device, &binding_info, nullptr, &bindings),
			          "vkCreateDescriptorSetLayout");
			VkPipelineLayoutCreateInfo layout_info{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
			layout_info.setLayoutCount = 1;
			layout_info.pSetLayouts = &bindings;
			vk::check(vkCreatePipelineLayout(device, &layout_info, nullptr, &layout), "vkCreatePipelineLayout");

			VkComputePipelineCreateInfo pipeline_info{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
			pipeline_info.stage.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
			pipeline_info.stage.stage = VK_SHADER_STAGE_COMPUTE_BIT;
			pipeline_info.stage.module = shader;
			pipeline_info.stage.pName = "main";
			pipeline_info.layout = layout;
			vk::check(vkCreateComputePipelines(device, VK_NULL_HANDLE, 1, &pipeline_info, nullptr, &pipeline),
			          "vkCreateComputePipelines");

			VkDescriptorPoolSize storage{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 2};
			VkDescriptorPoolCreateInfo pool_info{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};
			pool_info.maxSets = 1;
			pool_info.poolSizeCount = 1;
			pool_info.pPoolSizes = &storage;
			vk::check(vkCreateDescriptorPool(device, &pool_info, nullptr, &pool), "vkCreateDescriptorPool");
			VkDescriptorSetAllocateInfo alloc{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};
			alloc.descriptorPool = pool;
			alloc.descriptorSetCount = 1;
			alloc.pSetLayouts = &bindings;
			vk::check(vkAllocateDescriptorSets(device, &alloc, &descriptors), "vkAllocateDescriptorSets");
			const VkDescriptorBufferInfo buffers[] = {{input.handle, 0, input.size}, {output.handle, 0, output.size}};
			VkWriteDescriptorSet writes[2]{};
			for (uint32_t slot = 0; slot < 2; ++slot)
			{
				writes[slot].sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
				writes[slot].dstSet = descriptors;
				writes[slot].dstBinding = slot;
				writes[slot].descriptorCount = 1;
				writes[slot].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
				writes[slot].pBufferInfo = &buffers[slot];
			}
			vkUpdateDescriptorSets(device, 2, writes, 0, nullptr);
		}
	};

	void name_buffers(vk::Device& gpu, const vk::Buffer& input, const vk::Buffer& output)
	{
		const auto name = reinterpret_cast<PFN_vkSetDebugUtilsObjectNameEXT>(
			vkGetDeviceProcAddr(gpu.logical, "vkSetDebugUtilsObjectNameEXT"));
		if (!name)
		{
			return;
		}
		VkDebugUtilsObjectNameInfoEXT info{VK_STRUCTURE_TYPE_DEBUG_UTILS_OBJECT_NAME_INFO_EXT};
		info.objectType = VK_OBJECT_TYPE_BUFFER;
		info.objectHandle = reinterpret_cast<uint64_t>(input.handle);
		info.pObjectName = "AlmondInput";
		vk::check(name(gpu.logical, &info), "name Vulkan input");
		info.objectHandle = reinterpret_cast<uint64_t>(output.handle);
		info.pObjectName = "AlmondOutput";
		vk::check(name(gpu.logical, &info), "name Vulkan output");
	}

#if defined(ALMOND_QUAL_TRACY)
	struct GpuTrace
	{
		VkQueue queue{};
		TracyVkCtx context{};

		~GpuTrace()
		{
			if (context)
			{
				vkQueueWaitIdle(queue);
				TracyVkDestroy(context);
			}
		}
	};

	void collect(vk::Submission& work, TracyVkCtx context)
	{
		vk::check(vkResetCommandBuffer(work.command, 0), "reset Tracy collection command");
		VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
		begin.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
		vk::check(vkBeginCommandBuffer(work.command, &begin), "begin Tracy collection command");
		TracyVkCollect(context, work.command);
		vk::check(vkEndCommandBuffer(work.command), "end Tracy collection command");
		VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
		submit.commandBufferCount = 1;
		submit.pCommandBuffers = &work.command;
		vk::check(vkQueueSubmit(work.device.queue, 1, &submit, VK_NULL_HANDLE), "submit Tracy collection");
		vk::check(vkQueueWaitIdle(work.device.queue), "complete Tracy collection");
	}
#endif

	void compute(const Arguments& args, vk::Device& gpu)
	{
		using Clock = std::chrono::steady_clock;
		using std::chrono::nanoseconds;
		vk::Buffer input(gpu);
		vk::Buffer output(gpu);
		const VkDeviceSize bytes = element_count * sizeof(uint32_t);
		input.create(bytes, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT);
		output.create(bytes, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT);
		name_buffers(gpu, input, output);
		const auto upload = Clock::now();
		auto* source = static_cast<uint32_t*>(input.mapped);
		for (uint32_t i = 0; i < element_count; ++i)
		{
			source[i] = i * 5 + 2;
		}
		input.make_visible(true);
		const auto uploaded = Clock::now();

		Pipeline resources(gpu.logical);
		resources.create(args.shader, input, output);
		vk::Submission work(gpu);
		work.create();

#if defined(ALMOND_QUAL_TRACY)
		const auto timeout = Clock::now() + std::chrono::seconds(15);
		while (!TracyIsConnected && Clock::now() < timeout)
		{
			std::this_thread::sleep_for(std::chrono::milliseconds(20));
		}
		if (!TracyIsConnected)
		{
			throw std::runtime_error("Tracy Vulkan needs the local capture client");
		}
		GpuTrace trace{gpu.queue};
		trace.context = TracyVkContext(gpu.physical, gpu.logical, gpu.queue, work.command);
		vk::check(vkResetCommandBuffer(work.command, 0), "reset command after Tracy initialization");
		FrameMarkStart("Almond Vulkan frame");
		ZoneScopedN("Almond Vulkan CPU frame");
#endif

#if defined(ALMOND_QUAL_RENDERDOC)
		RENDERDOC_API_1_6_0* capture = nullptr;
		if (args.capture)
		{
			const auto module = GetModuleHandleA("renderdoc.dll");
			const auto get_api =
				module ? reinterpret_cast<pRENDERDOC_GetAPI>(GetProcAddress(module, "RENDERDOC_GetAPI")) : nullptr;
			if (!get_api || !get_api(eRENDERDOC_API_Version_1_6_0, reinterpret_cast<void**>(&capture)))
			{
				throw std::runtime_error("Run the capture variant under renderdoccmd with a compatible API");
			}
			capture->StartFrameCapture(nullptr, nullptr);
		}
#else
		if (args.capture)
		{
			throw std::runtime_error("This executable was built without the optional RenderDoc API");
		}
#endif
		work.begin();
		input.barrier(work.command, VK_PIPELINE_STAGE_HOST_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
		              VK_ACCESS_HOST_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT);
		vkCmdBindPipeline(work.command, VK_PIPELINE_BIND_POINT_COMPUTE, resources.pipeline);
		vkCmdBindDescriptorSets(work.command, VK_PIPELINE_BIND_POINT_COMPUTE, resources.layout, 0, 1,
		                        &resources.descriptors, 0, nullptr);
		work.timestamp(0);
		{
#if defined(ALMOND_QUAL_TRACY)
			TracyVkZone(trace.context, work.command, "Almond Vulkan dispatch");
#endif
			vkCmdDispatch(work.command, (element_count + local_size - 1) / local_size, 1, 1);
		}
		work.timestamp(1);
		output.barrier(work.command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
		               VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_HOST_READ_BIT);
		work.submit();
#if defined(ALMOND_QUAL_TRACY)
		collect(work, trace.context);
		FrameMarkEnd("Almond Vulkan frame");
#endif
#if defined(ALMOND_QUAL_RENDERDOC)
		if (capture && !capture->EndFrameCapture(nullptr, nullptr))
		{
			throw std::runtime_error("RenderDoc did not save the requested dispatch");
		}
#endif

		const auto readback = Clock::now();
		output.make_visible(false);
		const auto* actual = static_cast<const uint32_t*>(output.mapped);
		std::array<uint32_t, element_count> result{};
		std::copy_n(actual, result.size(), result.begin());
		const auto copied = Clock::now();
		uint64_t checksum = 0;
		for (uint32_t i = 0; i < element_count; ++i)
		{
			const uint32_t expected = (i * 5 + 2) * 3 + args.addend;
			if (result[i] != expected)
			{
				throw std::runtime_error("Vulkan/CPU mismatch at element " + std::to_string(i));
			}
			checksum += result[i];
		}
		std::cout << "operation=u32_multiply_add\nelements=" << element_count << "\nchecksum=" << checksum
		          << "\nmax_absolute_error=0\nupload_ns="
		          << std::chrono::duration_cast<nanoseconds>(uploaded - upload).count()
		          << "\nreadback_ns=" << std::chrono::duration_cast<nanoseconds>(copied - readback).count() << '\n';
#if defined(ALMOND_QUAL_VMA)
		VmaTotalStatistics stats{};
		vmaCalculateStatistics(gpu.allocator, &stats);
		std::cout << "vma_live_allocations=" << stats.total.statistics.allocationCount << '\n';
		if (stats.total.statistics.allocationCount != 2)
		{
			throw std::runtime_error("Expected two live VMA buffer allocations");
		}
#endif
	}

} // namespace

int main(int argc, char** argv)
{
	try
	{
		const auto args = arguments(argc, argv);
		vk::Device gpu;
		gpu.open(args.validation, args.vendor);
		gpu.describe();
		std::cout << "validation=" << args.validation << '\n';
		if (!args.shader.empty())
		{
			compute(args, gpu);
#if defined(ALMOND_QUAL_VMA)
			VmaTotalStatistics stats{};
			vmaCalculateStatistics(gpu.allocator, &stats);
			std::cout << "vma_released_allocations=" << stats.total.statistics.allocationCount << '\n';
			if (stats.total.statistics.allocationCount)
			{
				throw std::runtime_error("VMA buffer allocations are still live after release");
			}
#endif
		}
		std::cout << "validation_errors=" << gpu.validation_errors.load()
		          << "\nloader_errors=" << gpu.loader_errors.load()
		          << "\nresult=" << (gpu.validation_errors ? "failed" : "pass") << '\n';
		return gpu.validation_errors ? 1 : 0;
	}
	catch (const vk::DeviceMissing& error)
	{
		std::cerr << "vulkan_device_unavailable: " << error.what() << '\n';
		return 3;
	}
	catch (const std::exception& error)
	{
		std::cerr << "vulkan_qualification: " << error.what() << '\n';
		return 1;
	}
}
