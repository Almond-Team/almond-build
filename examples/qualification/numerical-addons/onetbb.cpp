#include <oneapi/tbb/global_control.h>
#include <oneapi/tbb/parallel_for.h>
#include <oneapi/tbb/task_arena.h>

#include "thread_budget.hpp"

int main()
{
	for (const int budget : {1, 2})
	{
		oneapi::tbb::global_control limit(oneapi::tbb::global_control::max_allowed_parallelism, budget);
		oneapi::tbb::task_arena arena(budget);
		ThreadBudgetProbe probe;
		arena.execute(
			[&]
			{
				oneapi::tbb::parallel_for(0, 8,
				                          [&](int)
				                          {
											  oneapi::tbb::parallel_for(0, 4,
											                            [&](int)
											                            {
																			probe.work();
																		});
										  });
			});
		if (!probe.check(budget))
		{
			return 1;
		}
	}
}
