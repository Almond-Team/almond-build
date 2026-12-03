#include <array>
#include <cmath>
#include <coin-or/IpStdCInterface.h>
#include <cstdio>

namespace
{

	bool objective(ipindex, ipnumber* x, bool, ipnumber* value, UserDataPtr)
	{
		const auto a = x[0] - 1;
		const auto b = x[1] - 2;
		*value = a * a + b * b;
		return true;
	}

	bool gradient(ipindex, ipnumber* x, bool, ipnumber* values, UserDataPtr)
	{
		values[0] = 2 * (x[0] - 1);
		values[1] = 2 * (x[1] - 2);
		return true;
	}

	bool constraint(ipindex, ipnumber* x, bool, ipindex, ipnumber* values, UserDataPtr)
	{
		values[0] = x[0] + x[1];
		return true;
	}

	bool jacobian(ipindex, ipnumber*, bool, ipindex, ipindex, ipindex* rows, ipindex* columns, ipnumber* values,
	              UserDataPtr)
	{
		if (values)
		{
			values[0] = 1;
			values[1] = 1;
		}
		else
		{
			rows[0] = rows[1] = 0;
			columns[0] = 0;
			columns[1] = 1;
		}
		return true;
	}

	bool hessian(ipindex, ipnumber*, bool, ipnumber factor, ipindex, ipnumber*, bool, ipindex, ipindex* rows,
	             ipindex* columns, ipnumber* values, UserDataPtr)
	{
		if (values)
		{
			values[0] = values[1] = 2 * factor;
		}
		else
		{
			rows[0] = columns[0] = 0;
			rows[1] = columns[1] = 1;
		}
		return true;
	}

} // namespace

int main()
{
	std::array<ipnumber, 2> lower{-10, -10}, upper{10, 10}, x{0.25, 0.25};
	ipnumber constraint_lower = -1e20;
	ipnumber constraint_upper = 2;
	IpoptProblem problem = CreateIpoptProblem(2, lower.data(), upper.data(), 1, &constraint_lower, &constraint_upper, 2,
	                                          2, 0, objective, constraint, gradient, jacobian, hessian);
	if (!problem)
	{
		return 1;
	}
	char solver_option[] = "linear_solver";
	char solver[] = "mumps";
	char banner_option[] = "sb";
	char yes[] = "yes";
	char verbosity[] = "print_level";
	char tolerance[] = "tol";
	const bool configured = AddIpoptStrOption(problem, solver_option, solver) &&
	                        AddIpoptStrOption(problem, banner_option, yes) &&
	                        AddIpoptIntOption(problem, verbosity, 0) && AddIpoptNumOption(problem, tolerance, 1e-10);
	ipnumber g = 0;
	ipnumber value = 0;
	const auto status =
		configured ? IpoptSolve(problem, x.data(), &g, &value, nullptr, nullptr, nullptr, nullptr) : Invalid_Option;
	FreeIpoptProblem(problem);
	if (status != Solve_Succeeded || std::abs(x[0] - 0.5) > 1e-7 || std::abs(x[1] - 1.5) > 1e-7 ||
	    std::abs(value - 0.5) > 1e-7 || g > 2.0 + 1e-7)
	{
		return 1;
	}
	std::printf("Ipopt MUMPS x=(%.9f, %.9f) f=%.9f constraint=%.9f\n", x[0], x[1], value, g);
}
