#include <array>
#include <gtest/gtest.h>

import almond.qualification.projection;

static_assert(almond::qualification::module_projection<3>({1.0, 1.0, 0.5}, {0.0, 0.0, 1.0}) == 0.5);

TEST(Module, ExportsProjectionTemplate)
{
	EXPECT_DOUBLE_EQ(almond::qualification::module_projection<2>({3.0, 0.0}, {4.0, 0.0}), 0.75);
}
