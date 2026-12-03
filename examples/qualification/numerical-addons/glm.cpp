#include <cmath>
#include <cstdio>
#include <glm/glm.hpp>
#include <glm/gtc/matrix_transform.hpp>
#include <glm/gtc/type_ptr.hpp>

namespace
{

	bool near(double actual, double expected)
	{
		return std::abs(actual - expected) < 1e-12;
	}

	double projected_depth(const glm::dmat4& matrix, double z)
	{
		const auto clip = matrix * glm::dvec4(0, 0, z, 1);
		return clip.z / clip.w;
	}

} // namespace

int main()
{
	static_assert(sizeof(glm::dmat4) == 16 * sizeof(double));
	const auto translated = glm::translate(glm::dmat4(1), glm::dvec3(3, 5, 7));
	const auto rotated = glm::rotate(translated, glm::radians(90.0), glm::dvec3(0, 0, 1));
	const auto transformed = rotated * glm::dvec4(2, 0, 0, 1);
	const auto* memory = glm::value_ptr(rotated);
	if (!near(memory[12], 3) || !near(memory[13], 5) || !near(memory[14], 7) || !near(memory[1], 1) ||
	    !near(memory[4], -1) || !near(transformed.x, 3) || !near(transformed.y, 7) || !near(transformed.z, 7))
	{
		return 1;
	}
	const auto rh_no = glm::perspectiveRH_NO(glm::radians(60.0), 1.5, 1.0, 9.0);
	const auto rh_zo = glm::perspectiveRH_ZO(glm::radians(60.0), 1.5, 1.0, 9.0);
	const auto lh_zo = glm::perspectiveLH_ZO(glm::radians(60.0), 1.5, 1.0, 9.0);
	if (!near(projected_depth(rh_no, -1), -1) || !near(projected_depth(rh_no, -9), 1) ||
	    !near(projected_depth(rh_zo, -1), 0) || !near(projected_depth(rh_zo, -9), 1) ||
	    !near(projected_depth(lh_zo, 1), 0) || !near(projected_depth(lh_zo, 9), 1))
	{
		return 1;
	}
	std::puts("column-major transform, radians, positive rotation, RH_NO, RH_ZO, "
	          "LH_ZO");
}
