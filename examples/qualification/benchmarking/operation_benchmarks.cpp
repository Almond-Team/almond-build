#include <benchmark/benchmark.h>
#include <cstdint>
#include <span>
#include <vector>

namespace
{

	std::uint64_t sum_of_squares(std::span<const unsigned> values)
	{
		std::uint64_t sum = 0;
		for (const auto value : values)
		{
			sum += static_cast<std::uint64_t>(value) * value;
		}
		return sum;
	}

	void SumSquares(benchmark::State& state)
	{
		const auto size = static_cast<std::size_t>(state.range(0));
		std::vector<unsigned> values(size);
		for (std::size_t index = 0; index < size; ++index)
		{
			values[index] = static_cast<unsigned>(index % 251);
		}
		auto* data = values.data();
		for (auto _ : state)
		{
			benchmark::DoNotOptimize(data);
			benchmark::ClobberMemory();
			benchmark::DoNotOptimize(sum_of_squares({data, size}));
		}
		state.SetItemsProcessed(state.iterations() * state.range(0));
	}

	BENCHMARK(SumSquares)->ArgName("size")->Arg(64)->Arg(512)->Arg(4096);

} // namespace

BENCHMARK_MAIN();
