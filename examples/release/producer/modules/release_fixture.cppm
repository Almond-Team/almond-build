module;

#include <almond/release_fixture.hpp>

export module almond.qualification.release;

export namespace almond::release_module
{

	/// Call the packaged shared library through the module interface.
	inline float weighted_sum(float first, float second)
	{
		return release_fixture::weighted_sum(first, second);
	}

	/// Return twice the input value.
	template <typename Number>
	constexpr Number doubled(Number value)
	{
		return value + value;
	}

} // namespace almond::release_module
