module;
#include "almond/qualification/projection.hpp"

/// @module almond.qualification.projection
/// Named module exposing the qualification projection.
/// @anchor almond_qualification_projection_module
export module almond.qualification.projection;

export namespace almond::qualification
{

	/// Module entry point for projection onto a finite segment.
	/// @anchor almond_qualification_module_projection
	/// @tparam Dimension Two or three coordinates.
	/// @param point A finite point with representable dot products.
	/// @param axis A finite segment endpoint with representable dot products.
	/// @return The normalized segment parameter.
	template <std::size_t Dimension>
	requires ProjectionDimension<Dimension>
	constexpr double module_projection(const std::array<double, Dimension>& point,
	                                   const std::array<double, Dimension>& axis) noexcept
	{
		return project_segment(point, axis);
	}

} // namespace almond::qualification
