#include <cmath>
#include <cppad/cppad.hpp>
#include <cstdio>

int main()
{
	using CppAD::AD;
	CppAD::vector<AD<double>> independent(2);
	independent[0] = 2.0;
	independent[1] = 1.0;
	CppAD::Independent(independent);
	CppAD::vector<AD<double>> result(1);
	result[0] = independent[0] * independent[0] * independent[1] + CppAD::sin(independent[1]);
	CppAD::ADFun<double> tape(independent, result);
	CppAD::vector<double> input(2);
	input[0] = 2;
	input[1] = 1;
	const auto derivative = tape.Jacobian(input);
	if (std::abs(derivative[0] - 4.0) > 1e-12 || std::abs(derivative[1] - (4.0 + std::cos(1.0))) > 1e-12)
	{
		return 1;
	}
	std::printf("CppAD double gradient=(%.12g, %.12g)\n", derivative[0], derivative[1]);
}
