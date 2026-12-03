#include "almond/qualification/projection.hpp"

// The contract admits only two- and three-dimensional vectors.
static_assert(almond::qualification::project_segment<4>({}, {}) == 0.0);
