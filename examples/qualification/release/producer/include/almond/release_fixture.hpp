#pragma once

#ifdef ALMOND_RELEASE_FIXTURE_EXPORTS
#define ALMOND_RELEASE_FIXTURE_API __declspec(dllexport)
#else
#define ALMOND_RELEASE_FIXTURE_API __declspec(dllimport)
#endif

namespace almond::release_fixture
{

	/// Compute the dot product of two elements with weights 2 and 3.
	ALMOND_RELEASE_FIXTURE_API float weighted_sum(float first, float second);

	/// Raise a controlled exception in the Crashpad qualification process.
	ALMOND_RELEASE_FIXTURE_API void qualification_crash();

} // namespace almond::release_fixture

#undef ALMOND_RELEASE_FIXTURE_API
