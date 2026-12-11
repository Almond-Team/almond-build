#include <boost/math/special_functions/erf.hpp>
#include <boost/math/special_functions/gamma.hpp>
#include <cmath>
#include <cstdio>
#include <numbers>

int main()
{
	const double gamma = boost::math::tgamma(0.5);
	const double error_function = boost::math::erf(1.0);
	if (std::abs(gamma - std::sqrt(std::numbers::pi)) > 1e-14 ||
	    std::abs(error_function - 0.84270079294971486934) > 1e-14)
	{
		return 1;
	}
	std::printf("tgamma(0.5)=%.17g erf(1)=%.17g tolerance=1e-14\n", gamma, error_function);
}
