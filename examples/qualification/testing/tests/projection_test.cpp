#include <Eigen/Core>
#include <gtest/gtest.h>

#include "almond/qualification/projection.hpp"

namespace
{

	using almond::qualification::project_segment;
	using Vector = std::array<double, 2>;

	TEST(Projection, ClampsToSegmentBounds)
	{
		constexpr Vector axis{4.0, 0.0};
		EXPECT_DOUBLE_EQ(project_segment(Vector{2.0, 9.0}, axis), 0.5);
		EXPECT_DOUBLE_EQ(project_segment(Vector{-1.0, 9.0}, axis), 0.0);
		EXPECT_DOUBLE_EQ(project_segment(Vector{5.0, 9.0}, axis), 1.0);
		EXPECT_DOUBLE_EQ(project_segment(Vector{1.0, 1.0}, Vector{}), 0.0);
	}

	TEST(Regression, ScalesBySquaredAxisLength)
	{
		EXPECT_DOUBLE_EQ(project_segment(Vector{2.0, 1.0}, Vector{4.0, 0.0}), 0.5);
	}

	TEST(Differential, MatchesEigen)
	{
		struct Sample
		{
			Vector point;
			Vector axis;
		};
		constexpr double tolerance = 1e-12;
		constexpr std::array samples{
			Sample{{2.0, 1.0}, {3.0, 4.0}},
			Sample{{-3.0, 1.0}, {2.0, 1.0}},
			Sample{{9.0, 1.0}, {2.0, 1.0}},
			Sample{{1.0, 1.0}, {0.0, 0.0}},
		};
		for (const auto& [point, axis] : samples)
		{
			const Eigen::Map<const Eigen::Vector2d> eigen_point(point.data());
			const Eigen::Map<const Eigen::Vector2d> eigen_axis(axis.data());
			const double squared_length = eigen_axis.squaredNorm();
			const double reference =
				squared_length == 0.0 ? 0.0 : std::clamp(eigen_point.dot(eigen_axis) / squared_length, 0.0, 1.0);
			EXPECT_NEAR(project_segment(point, axis), reference, tolerance)
			    << "point={" << point[0] << ", " << point[1] << "}, axis={" << axis[0] << ", " << axis[1]
			    << "}, Eigen=" << reference << ", tolerance=" << tolerance;
		}
	}

} // namespace
