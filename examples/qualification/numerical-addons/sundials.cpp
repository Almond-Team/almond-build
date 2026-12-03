#include <arkode/arkode.h>
#include <arkode/arkode_erkstep.h>
#include <cmath>
#include <cstdio>
#include <nvector/nvector_serial.h>

namespace
{

	int decay(sunrealtype, N_Vector y, N_Vector derivative, void*)
	{
		NV_Ith_S(derivative, 0) = -2 * NV_Ith_S(y, 0);
		return 0;
	}

} // namespace

int main()
{
	SUNContext context{};
	if (SUNContext_Create(SUN_COMM_NULL, &context))
	{
		return 1;
	}
	const auto y = N_VNew_Serial(1, context);
	if (!y)
	{
		SUNContext_Free(&context);
		return 1;
	}
	NV_Ith_S(y, 0) = 1;
	auto integrator = ERKStepCreate(decay, 0, y, context);
	sunrealtype reached = 0;
	const bool solved = integrator && ARKodeSStolerances(integrator, 1e-10, 1e-12) == 0 &&
	                    ARKodeEvolve(integrator, 1.0, y, &reached, ARK_NORMAL) == 0;
	const double actual = NV_Ith_S(y, 0);
	if (integrator)
	{
		ARKodeFree(&integrator);
	}
	N_VDestroy(y);
	SUNContext_Free(&context);
	const auto error = std::abs(actual - std::exp(-2.0));
	if (!solved || std::abs(reached - 1) > 1e-14 || error > 1e-8)
	{
		return 1;
	}
	std::printf("ERKStep y(1)=%.15g error=%.6g tolerance=1e-8\n", actual, error);
}
