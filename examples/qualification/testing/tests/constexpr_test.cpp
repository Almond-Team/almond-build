#include "almond/qualification/projection.hpp"

using almond::qualification::project_segment;
using almond::qualification::ProjectionDimension;

static_assert(ProjectionDimension<2> && ProjectionDimension<3>);
static_assert(project_segment<2>({-1.0, 0.0}, {2.0, 0.0}) == 0.0);
static_assert(project_segment<3>({0.0, 0.0, 0.5}, {0.0, 0.0, 1.0}) == 0.5);
