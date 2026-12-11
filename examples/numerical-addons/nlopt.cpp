#include <array>
#include <cmath>
#include <cstdio>
#include <nlopt.h>

namespace
{

	double objective(unsigned, const double* x, double* gradient, void*)
	{
		const double first = x[0] - 1;
		const double second = x[1] - 2;
		if (gradient)
		{
			gradient[0] = 2 * first;
			gradient[1] = 2 * second;
		}
		return first * first + second * second;
	}

	double constraint(unsigned, const double* x, double* gradient, void*)
	{
		if (gradient)
		{
			gradient[0] = 1;
			gradient[1] = 1;
		}
		return x[0] + x[1] - 2;
	}

} // namespace

int main()
{
	std::array<double, 2> x{0.25, 0.25};
	const auto solver = nlopt_create(NLOPT_LD_SLSQP, 2);
	if (!solver)
	{
		return 1;
	}
	double value = 0;
	const bool configured = nlopt_set_min_objective(solver, objective, nullptr) > 0 &&
	                        nlopt_add_inequality_constraint(solver, constraint, nullptr, 1e-10) > 0 &&
	                        nlopt_set_xtol_abs1(solver, 1e-10) > 0 && nlopt_set_maxeval(solver, 100) > 0;
	const auto result = configured ? nlopt_optimize(solver, x.data(), &value) : NLOPT_FAILURE;
	const auto evaluations = nlopt_get_numevals(solver);
	nlopt_destroy(solver);
	if (result < 0 || !evaluations || std::abs(x[0] - 0.5) > 1e-7 || std::abs(x[1] - 1.5) > 1e-7 ||
	    std::abs(value - 0.5) > 1e-7 || constraint(2, x.data(), nullptr, nullptr) > 1e-8)
	{
		return 1;
	}
	std::printf("SLSQP x=(%.9f, %.9f) f=%.9f evaluations=%d\n", x[0], x[1], value, evaluations);
}
