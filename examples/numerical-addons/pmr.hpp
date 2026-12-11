#pragma once

#include <memory_resource>
#include <span>
#include <vector>

std::pmr::vector<double> double_samples(std::span<const double> input, std::pmr::memory_resource& consumer_resource);
