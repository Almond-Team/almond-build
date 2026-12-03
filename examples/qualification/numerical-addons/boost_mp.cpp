#include <boost/multiprecision/cpp_dec_float.hpp>
#include <cstdio>

int main()
{
	using boost::multiprecision::cpp_dec_float_50;
	const cpp_dec_float_50 reference{"1.414213562373095048801688724209698078569671875376948"};
	const cpp_dec_float_50 root = sqrt(cpp_dec_float_50{2});
	const cpp_dec_float_50 large{"1e30"};
	const cpp_dec_float_50 fraction{"0.125"};
	const cpp_dec_float_50 retained = (large + fraction) - large;
	if (abs(root - reference) > cpp_dec_float_50{"1e-48"} || retained != fraction)
	{
		return 1;
	}
	std::printf("sqrt(2)=%s tolerance=1e-48 retained=%s\n", root.str(48).c_str(), retained.str().c_str());
}
