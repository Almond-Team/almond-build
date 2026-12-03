#pragma once

#include <utility>
#include <vector>

inline std::pair<int, int> ordered_pair(int left, int right)
{
	return left <= right ? std::pair{left, right} : std::pair{right, left};
}
