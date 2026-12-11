#include <cstdlib>

#if defined(ALMOND_THREAD) || defined(ALMOND_LEAK)
#include <pthread.h>
#endif

#if defined(ALMOND_THREAD)
namespace
{

	volatile int shared_value = 0;
	pthread_barrier_t finished;

	void* worker(void*)
	{
		shared_value = 2;
		pthread_barrier_wait(&finished);
		return nullptr;
	}

} // namespace
#elif defined(ALMOND_LEAK)
namespace
{

	bool allocation_failed = false;

	void* leak_worker(void*)
	{
		auto* data = static_cast<volatile char*>(std::malloc(12345));
		if (data == nullptr)
		{
			allocation_failed = true;
		}
		else
		{
			*data = 7;
		}
		return nullptr;
	}

} // namespace
#endif

extern "C" int almond_sanitizer_probe(int diagnostic)
{
	if (!diagnostic)
	{
		return 7;
	}
#if defined(ALMOND_MEMORY)
	int* data = static_cast<int*>(std::malloc(sizeof(int)));
	if (data == nullptr)
	{
		return 2;
	}
	const volatile int observed = *data;
	std::free(data);
	return observed ? 3 : 4;
#elif defined(ALMOND_THREAD)
	pthread_t thread{};
	if (pthread_barrier_init(&finished, nullptr, 2) != 0)
	{
		return 2;
	}
	if (pthread_create(&thread, nullptr, worker, nullptr) != 0)
	{
		pthread_barrier_destroy(&finished);
		return 2;
	}
	shared_value = 1;
	pthread_barrier_wait(&finished);
	const int status = pthread_join(thread, nullptr);
	pthread_barrier_destroy(&finished);
	return status;
#elif defined(ALMOND_LEAK)
	pthread_t thread{};
	if (pthread_create(&thread, nullptr, leak_worker, nullptr) != 0 || pthread_join(thread, nullptr) != 0 ||
	    allocation_failed)
	{
		return 2;
	}
#endif
	return 0;
}
