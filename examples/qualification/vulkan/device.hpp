#pragma once

#include <vulkan/vulkan.h>

#if defined(ALMOND_QUAL_VMA)
#include <vma/vk_mem_alloc.h>
#endif

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>
#include <windows.h>

namespace almond::qualification::vk
{

	inline void check(VkResult result, std::string_view operation)
	{
		if (result != VK_SUCCESS)
		{
			throw std::runtime_error(std::string(operation) + " failed (" + std::to_string(result) + ")");
		}
	}

	inline std::string version(uint32_t value)
	{
		return std::to_string(VK_API_VERSION_MAJOR(value)) + "." + std::to_string(VK_API_VERSION_MINOR(value)) + "." +
		       std::to_string(VK_API_VERSION_PATCH(value));
	}

	class DeviceMissing : public std::runtime_error
	{
	public:
		using std::runtime_error::runtime_error;
	};

	struct Device
	{
		VkInstance instance{};
		VkDebugUtilsMessengerEXT messenger{};
		VkPhysicalDevice physical{};
		VkPhysicalDeviceProperties properties{};
		VkPhysicalDeviceDriverProperties driver{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES};
		VkDevice logical{};
		VkQueue queue{};
		uint32_t family{};
		VkQueueFamilyProperties queue_properties{};
		uint32_t loader_version{};
		std::atomic_uint validation_errors{};
		std::atomic_uint loader_errors{};
#if defined(ALMOND_QUAL_VMA)
		VmaAllocator allocator{};
#endif

		Device() = default;
		Device(const Device&) = delete;
		Device& operator=(const Device&) = delete;

		~Device()
		{
			if (logical)
			{
				vkDeviceWaitIdle(logical);
#if defined(ALMOND_QUAL_VMA)
				if (allocator)
				{
					vmaDestroyAllocator(allocator);
				}
#endif
				vkDestroyDevice(logical, nullptr);
			}
			if (messenger)
			{
				auto destroy = reinterpret_cast<PFN_vkDestroyDebugUtilsMessengerEXT>(
					vkGetInstanceProcAddr(instance, "vkDestroyDebugUtilsMessengerEXT"));
				destroy(instance, messenger, nullptr);
			}
			if (instance)
			{
				vkDestroyInstance(instance, nullptr);
			}
		}

		static VKAPI_ATTR VkBool32 VKAPI_CALL validation_message(VkDebugUtilsMessageSeverityFlagBitsEXT severity,
		                                                         VkDebugUtilsMessageTypeFlagsEXT,
		                                                         const VkDebugUtilsMessengerCallbackDataEXT* data,
		                                                         void* owner)
		{
			auto& device = *static_cast<Device*>(owner);
			const std::string_view id = data->pMessageIdName ? data->pMessageIdName : "";
			const bool loader = id == "Loader Message";
			if (severity & VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT)
			{
				++(loader ? device.loader_errors : device.validation_errors);
			}
			std::cerr << (loader ? "vulkan_loader: " : "vulkan_validation: ") << id << " " << data->pMessage << '\n';
			return VK_FALSE;
		}

		void open(bool validation, uint32_t vendor = 0)
		{
			constexpr uint32_t api = VK_API_VERSION_1_2;
			check(vkEnumerateInstanceVersion(&loader_version), "vkEnumerateInstanceVersion");
			if (loader_version < api)
			{
				throw std::runtime_error("Vulkan loader 1.2 or newer is required");
			}
			uint32_t count = 0;
			check(vkEnumerateInstanceExtensionProperties(nullptr, &count, nullptr), "instance extension count");
			std::vector<VkExtensionProperties> extensions(count);
			check(vkEnumerateInstanceExtensionProperties(nullptr, &count, extensions.data()), "instance extensions");
			const bool debug_utils = std::ranges::any_of(extensions,
			                                             [](const auto& extension)
			                                             {
															 return std::string_view(extension.extensionName) ==
															        VK_EXT_DEBUG_UTILS_EXTENSION_NAME;
														 });
			const char* validation_layer = "VK_LAYER_KHRONOS_validation";
			const char* debug_extension = VK_EXT_DEBUG_UTILS_EXTENSION_NAME;
			if (validation)
			{
				check(vkEnumerateInstanceLayerProperties(&count, nullptr), "instance layer count");
				std::vector<VkLayerProperties> layers(count);
				check(vkEnumerateInstanceLayerProperties(&count, layers.data()), "instance layers");
				if (!debug_utils || !std::ranges::any_of(layers,
				                                         [&](const auto& layer)
				                                         {
															 return std::string_view(layer.layerName) ==
															        validation_layer;
														 }))
				{
					throw std::runtime_error("Vulkan validation requires "
					                         "VK_LAYER_KHRONOS_validation and debug utils");
				}
			}

			VkDebugUtilsMessengerCreateInfoEXT debug{VK_STRUCTURE_TYPE_DEBUG_UTILS_MESSENGER_CREATE_INFO_EXT};
			debug.messageSeverity = VK_DEBUG_UTILS_MESSAGE_SEVERITY_INFO_BIT_EXT |
			                        VK_DEBUG_UTILS_MESSAGE_SEVERITY_WARNING_BIT_EXT |
			                        VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT;
			debug.messageType = VK_DEBUG_UTILS_MESSAGE_TYPE_GENERAL_BIT_EXT |
			                    VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT |
			                    VK_DEBUG_UTILS_MESSAGE_TYPE_PERFORMANCE_BIT_EXT;
			debug.pfnUserCallback = validation_message;
			debug.pUserData = this;
			VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
			app.pApplicationName = "Almond Vulkan qualification";
			app.apiVersion = api;
			VkInstanceCreateInfo info{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
			info.pApplicationInfo = &app;
			info.enabledExtensionCount = debug_utils ? 1u : 0u;
			info.ppEnabledExtensionNames = debug_utils ? &debug_extension : nullptr;
			if (validation)
			{
				info.pNext = &debug;
				info.enabledLayerCount = 1;
				info.ppEnabledLayerNames = &validation_layer;
			}
			check(vkCreateInstance(&info, nullptr, &instance), "vkCreateInstance");
			if (validation)
			{
				auto create = reinterpret_cast<PFN_vkCreateDebugUtilsMessengerEXT>(
					vkGetInstanceProcAddr(instance, "vkCreateDebugUtilsMessengerEXT"));
				if (!create)
				{
					throw std::runtime_error("Vulkan debug messenger entry point is unavailable");
				}
				check(create(instance, &debug, nullptr, &messenger), "vkCreateDebugUtilsMessengerEXT");
			}

			select_device(vendor, api);
			VkPhysicalDeviceProperties2 details{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
			details.pNext = &driver;
			vkGetPhysicalDeviceProperties2(physical, &details);
			properties = details.properties;
			float priority = 1.0f;
			VkDeviceQueueCreateInfo queues{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
			queues.queueFamilyIndex = family;
			queues.queueCount = 1;
			queues.pQueuePriorities = &priority;
			VkDeviceCreateInfo device_info{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
			device_info.queueCreateInfoCount = 1;
			device_info.pQueueCreateInfos = &queues;
			check(vkCreateDevice(physical, &device_info, nullptr, &logical), "vkCreateDevice");
			vkGetDeviceQueue(logical, family, 0, &queue);
#if defined(ALMOND_QUAL_VMA)
			VmaAllocatorCreateInfo allocation{};
			allocation.instance = instance;
			allocation.physicalDevice = physical;
			allocation.device = logical;
			allocation.vulkanApiVersion = api;
			check(vmaCreateAllocator(&allocation, &allocator), "vmaCreateAllocator");
#endif
		}

		void select_device(uint32_t vendor, uint32_t api)
		{
			uint32_t count = 0;
			check(vkEnumeratePhysicalDevices(instance, &count, nullptr), "physical device count");
			std::vector<VkPhysicalDevice> devices(count);
			check(vkEnumeratePhysicalDevices(instance, &count, devices.data()), "physical devices");
			for (auto candidate : devices)
			{
				VkPhysicalDeviceProperties current{};
				vkGetPhysicalDeviceProperties(candidate, &current);
				if ((vendor && current.vendorID != vendor) || current.apiVersion < api ||
				    (current.deviceType != VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU &&
				     current.deviceType != VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU))
				{
					continue;
				}
				uint32_t family_count = 0;
				vkGetPhysicalDeviceQueueFamilyProperties(candidate, &family_count, nullptr);
				std::vector<VkQueueFamilyProperties> families(family_count);
				vkGetPhysicalDeviceQueueFamilyProperties(candidate, &family_count, families.data());
				for (uint32_t index = 0; index < family_count; ++index)
				{
					const auto& entry = families[index];
					if (entry.queueCount && (entry.queueFlags & VK_QUEUE_COMPUTE_BIT) && entry.timestampValidBits)
					{
						physical = candidate;
						family = index;
						queue_properties = entry;
						return;
					}
				}
			}
			throw DeviceMissing("No Vulkan 1.2 hardware compute queue with timestamps for vendor " +
			                    std::to_string(vendor));
		}

		void describe() const
		{
			char path[MAX_PATH]{};
			const auto module = GetModuleHandleA("vulkan-1.dll");
			if (!module || !GetModuleFileNameA(module, path, sizeof(path)))
			{
				throw std::runtime_error("Cannot identify the Windows Vulkan loader");
			}
			std::cout << "loader=" << path << "\nloader_api=" << version(loader_version)
			          << "\ndevice=" << properties.deviceName << "\nvendor_id=" << properties.vendorID
			          << "\ndevice_id=" << properties.deviceID << "\ndevice_type=" << properties.deviceType
			          << "\ndevice_api=" << version(properties.apiVersion) << "\ndriver=" << driver.driverName << ' '
			          << driver.driverInfo << "\nqueue_family=" << family
			          << "\nqueue_flags=" << queue_properties.queueFlags
			          << "\ntimestamp_valid_bits=" << queue_properties.timestampValidBits
			          << "\ntimestamp_period_ns=" << properties.limits.timestampPeriod
			          << "\npid=" << GetCurrentProcessId() << '\n';
		}
	};

	struct Buffer
	{
		Device& device;
		VkBuffer handle{};
		VkDeviceSize size{};
		void* mapped{};
#if defined(ALMOND_QUAL_VMA)
		VmaAllocation memory{};
#else
		VkDeviceMemory memory{};
#endif

		explicit Buffer(Device& device) : device(device) {}
		Buffer(const Buffer&) = delete;
		Buffer& operator=(const Buffer&) = delete;

		~Buffer()
		{
#if defined(ALMOND_QUAL_VMA)
			if (mapped)
			{
				vmaUnmapMemory(device.allocator, memory);
			}
			if (handle)
			{
				vmaDestroyBuffer(device.allocator, handle, memory);
			}
#else
			if (mapped)
			{
				vkUnmapMemory(device.logical, memory);
			}
			if (handle)
			{
				vkDestroyBuffer(device.logical, handle, nullptr);
			}
			if (memory)
			{
				vkFreeMemory(device.logical, memory, nullptr);
			}
#endif
		}

		void create(VkDeviceSize bytes, VkBufferUsageFlags usage)
		{
			size = bytes;
			VkBufferCreateInfo info{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
			info.size = size;
			info.usage = usage;
			info.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
#if defined(ALMOND_QUAL_VMA)
			VmaAllocationCreateInfo allocation{};
			allocation.usage = VMA_MEMORY_USAGE_AUTO;
			allocation.flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT;
			check(vmaCreateBuffer(device.allocator, &info, &allocation, &handle, &memory, nullptr), "vmaCreateBuffer");
			check(vmaMapMemory(device.allocator, memory, &mapped), "vmaMapMemory");
#else
			check(vkCreateBuffer(device.logical, &info, nullptr, &handle), "vkCreateBuffer");
			VkMemoryRequirements needs{};
			vkGetBufferMemoryRequirements(device.logical, handle, &needs);
			VkPhysicalDeviceMemoryProperties available{};
			vkGetPhysicalDeviceMemoryProperties(device.physical, &available);
			uint32_t type = 0;
			for (; type < available.memoryTypeCount; ++type)
			{
				if ((needs.memoryTypeBits & (1u << type)) &&
				    (available.memoryTypes[type].propertyFlags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT))
				{
					break;
				}
			}
			if (type == available.memoryTypeCount)
			{
				throw std::runtime_error("The qualification buffer needs host-visible Vulkan memory");
			}
			VkMemoryAllocateInfo allocation{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
			allocation.allocationSize = needs.size;
			allocation.memoryTypeIndex = type;
			check(vkAllocateMemory(device.logical, &allocation, nullptr, &memory), "vkAllocateMemory");
			check(vkBindBufferMemory(device.logical, handle, memory, 0), "vkBindBufferMemory");
			check(vkMapMemory(device.logical, memory, 0, VK_WHOLE_SIZE, 0, &mapped), "vkMapMemory");
#endif
		}

		void make_visible(bool host_to_device) const
		{
#if defined(ALMOND_QUAL_VMA)
			if (host_to_device)
			{
				check(vmaFlushAllocation(device.allocator, memory, 0, VK_WHOLE_SIZE), "vmaFlushAllocation");
			}
			else
			{
				check(vmaInvalidateAllocation(device.allocator, memory, 0, VK_WHOLE_SIZE), "vmaInvalidateAllocation");
			}
#else
			VkMappedMemoryRange range{VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE};
			range.memory = memory;
			range.size = VK_WHOLE_SIZE;
			if (host_to_device)
			{
				check(vkFlushMappedMemoryRanges(device.logical, 1, &range), "vkFlushMappedMemoryRanges");
			}
			else
			{
				check(vkInvalidateMappedMemoryRanges(device.logical, 1, &range), "vkInvalidateMappedMemoryRanges");
			}
#endif
		}

		void barrier(VkCommandBuffer command, VkPipelineStageFlags source_stage, VkPipelineStageFlags target_stage,
		             VkAccessFlags source_access, VkAccessFlags target_access) const
		{
			VkBufferMemoryBarrier barrier{VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER};
			barrier.srcAccessMask = source_access;
			barrier.dstAccessMask = target_access;
			barrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
			barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
			barrier.buffer = handle;
			barrier.size = size;
			vkCmdPipelineBarrier(command, source_stage, target_stage, 0, 0, nullptr, 1, &barrier, 0, nullptr);
		}
	};

	struct Submission
	{
		Device& device;
		VkCommandPool pool{};
		VkCommandBuffer command{};
		VkFence fence{};
		VkQueryPool queries{};

		explicit Submission(Device& device) : device(device) {}
		Submission(const Submission&) = delete;
		Submission& operator=(const Submission&) = delete;

		~Submission()
		{
			vkQueueWaitIdle(device.queue);
			if (queries)
			{
				vkDestroyQueryPool(device.logical, queries, nullptr);
			}
			if (fence)
			{
				vkDestroyFence(device.logical, fence, nullptr);
			}
			if (pool)
			{
				vkDestroyCommandPool(device.logical, pool, nullptr);
			}
		}

		void create()
		{
			VkCommandPoolCreateInfo pool_info{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
			pool_info.queueFamilyIndex = device.family;
			pool_info.flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT;
			check(vkCreateCommandPool(device.logical, &pool_info, nullptr, &pool), "vkCreateCommandPool");
			VkCommandBufferAllocateInfo allocation{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
			allocation.commandPool = pool;
			allocation.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
			allocation.commandBufferCount = 1;
			check(vkAllocateCommandBuffers(device.logical, &allocation, &command), "vkAllocateCommandBuffers");
			VkFenceCreateInfo fence_info{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
			check(vkCreateFence(device.logical, &fence_info, nullptr, &fence), "vkCreateFence");
			VkQueryPoolCreateInfo query_info{VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO};
			query_info.queryType = VK_QUERY_TYPE_TIMESTAMP;
			query_info.queryCount = 2;
			check(vkCreateQueryPool(device.logical, &query_info, nullptr, &queries), "vkCreateQueryPool");
		}

		void begin() const
		{
			VkCommandBufferBeginInfo info{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
			info.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
			check(vkBeginCommandBuffer(command, &info), "vkBeginCommandBuffer");
			vkCmdResetQueryPool(command, queries, 0, 2);
		}

		void timestamp(uint32_t index) const
		{
			vkCmdWriteTimestamp(command,
			                    index ? VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT : VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
			                    queries, index);
		}

		void submit() const
		{
			check(vkEndCommandBuffer(command), "vkEndCommandBuffer");
			VkSubmitInfo info{VK_STRUCTURE_TYPE_SUBMIT_INFO};
			info.commandBufferCount = 1;
			info.pCommandBuffers = &command;
			using Clock = std::chrono::steady_clock;
			using std::chrono::nanoseconds;
			const auto start = Clock::now();
			const auto status = vkQueueSubmit(device.queue, 1, &info, fence);
			const auto sent = Clock::now();
			check(status, "vkQueueSubmit");
			check(vkWaitForFences(device.logical, 1, &fence, VK_TRUE, 30'000'000'000ULL), "vkWaitForFences");
			const auto complete = Clock::now();
			uint64_t stamps[2]{};
			check(vkGetQueryPoolResults(device.logical, queries, 0, 2, sizeof(stamps), stamps, sizeof(uint64_t),
			                            VK_QUERY_RESULT_64_BIT),
			      "vkGetQueryPoolResults");
			const uint32_t bits = device.queue_properties.timestampValidBits;
			const uint64_t mask = bits < 64 ? (uint64_t{1} << bits) - 1 : std::numeric_limits<uint64_t>::max();
			const uint64_t ticks = (stamps[1] - stamps[0]) & mask;
			std::cout << "gpu_start_tick=" << (stamps[0] & mask) << "\ngpu_end_tick=" << (stamps[1] & mask)
			          << "\ngpu_ticks=" << ticks
			          << "\ngpu_ns=" << static_cast<double>(ticks) * device.properties.limits.timestampPeriod
			          << "\ncpu_submit_ns=" << std::chrono::duration_cast<nanoseconds>(sent - start).count()
			          << "\ncpu_wait_ns=" << std::chrono::duration_cast<nanoseconds>(complete - sent).count() << '\n';
		}
	};

} // namespace almond::qualification::vk
