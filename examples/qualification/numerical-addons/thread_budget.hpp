#pragma once

#include <atomic>
#include <chrono>
#include <cstdio>
#include <thread>

class ThreadBudgetProbe
{
public:
	void work()
	{
		const auto active = active_.fetch_add(1) + 1;
		auto peak = peak_.load();
		while (peak < active && !peak_.compare_exchange_weak(peak, active))
		{}
		std::this_thread::sleep_for(std::chrono::milliseconds(1));
		active_.fetch_sub(1);
		calls_.fetch_add(1);
	}

	bool check(int budget) const
	{
		std::printf("budget=%d peak=%d calls=%d\n", budget, peak_.load(), calls_.load());
		return active_ == 0 && calls_ == 32 && peak_ == budget;
	}

private:
	std::atomic<int> active_{0};
	std::atomic<int> peak_{0};
	std::atomic<int> calls_{0};
};
