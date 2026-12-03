#include <cstdio>

template <int Depth>
struct AlmondCompileChain
{
	static constexpr int value = AlmondCompileChain<Depth - 1>::value + 1;
};

template <>
struct AlmondCompileChain<0>
{
	static constexpr int value = 0;
};

extern "C" __declspec(noinline) int almond_tool_probe(int value)
{
	const int result = value + 5;
	return result;
}

int main()
{
	std::printf("compile_probe=%d\n", almond_tool_probe(AlmondCompileChain<37>::value));
}
