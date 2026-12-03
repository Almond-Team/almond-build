#include <taskflow/taskflow.hpp>

#include "thread_budget.hpp"

int main()
{
	for (const int budget : {1, 2})
	{
		ThreadBudgetProbe probe;
		tf::Executor executor(budget);
		tf::Taskflow flow;
		for (int i = 0; i < 8; ++i)
		{
			flow.emplace(
				[&](tf::Subflow& nested)
				{
					for (int j = 0; j < 4; ++j)
					{
						nested.emplace(
							[&]
							{
								probe.work();
							});
					}
				});
		}
		executor.run(flow).get();
		if (!probe.check(budget))
		{
			return 1;
		}
	}
}
