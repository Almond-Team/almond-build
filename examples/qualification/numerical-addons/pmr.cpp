#include <algorithm>
#include <array>
#include <cstdio>

#include "pmr.hpp"

namespace
{

	class ConsumerResource final : public std::pmr::memory_resource
	{
	public:
		std::size_t allocations = 0;
		std::size_t releases = 0;
		bool paired = true;

	private:
		void* buffer_ = nullptr;
		std::size_t size_ = 0;
		std::size_t alignment_ = 0;

		void* do_allocate(std::size_t size, std::size_t alignment) override
		{
			if (buffer_)
			{
				throw std::bad_alloc();
			}
			buffer_ = std::pmr::new_delete_resource()->allocate(size, alignment);
			size_ = size;
			alignment_ = alignment;
			++allocations;
			return buffer_;
		}

		void do_deallocate(void* pointer, std::size_t size, std::size_t alignment) override
		{
			paired = paired && pointer == buffer_ && size == size_ && alignment == alignment_;
			std::pmr::new_delete_resource()->deallocate(buffer_, size_, alignment_);
			buffer_ = nullptr;
			++releases;
		}

		bool do_is_equal(const std::pmr::memory_resource& other) const noexcept override
		{
			return this == &other;
		}
	};

} // namespace

int main()
{
	ConsumerResource consumer;
	constexpr std::array<double, 4> inputs{1, 2, 3, 5};
	constexpr std::array<double, 4> expected{2, 4, 6, 10};
	{
		const auto owned = double_samples(inputs, consumer);
		if (owned.get_allocator().resource() != &consumer || !std::ranges::equal(owned, expected) ||
		    consumer.allocations != 1 || consumer.releases != 0)
		{
			return 1;
		}
	}
	if (!consumer.paired || consumer.releases != 1)
	{
		return 1;
	}
	std::puts("consumer resource allocated and released the returned buffer with "
	          "matching size and "
	          "alignment");
}
