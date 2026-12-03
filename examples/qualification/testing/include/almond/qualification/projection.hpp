#pragma once

#include <algorithm>
#include <array>
#include <cstddef>

namespace almond::qualification
{

	/// Dimensions supported by the qualification projection.
	template <std::size_t Dimension>
	concept ProjectionDimension = Dimension == 2 || Dimension == 3;

	/// Project a point onto the segment from the origin to an axis endpoint.
	/// @anchor almond_qualification_header_projection
	/// @tparam Dimension Two or three coordinates.
	/// @param point A finite point with representable dot products.
	/// @param axis A finite segment endpoint with representable dot products.
	/// @return The segment parameter in [0, 1], or zero for a zero-length segment.
	template <std::size_t Dimension>
	requires ProjectionDimension<Dimension>
	constexpr double project_segment(const std::array<double, Dimension>& point,
	                                 const std::array<double, Dimension>& axis) noexcept
	{
		double numerator = 0.0;
		double squared_length = 0.0;
		for (std::size_t i = 0; i < Dimension; ++i)
		{
			numerator += point[i] * axis[i];
			squared_length += axis[i] * axis[i];
		}
		if (squared_length == 0.0)
		{
			return 0.0;
		}
		return std::clamp(numerator / squared_length, 0.0, 1.0);
	}

} // namespace almond::qualification
