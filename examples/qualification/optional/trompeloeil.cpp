#include <trompeloeil.hpp>

#include "measurement.hpp"

struct MockMeasurement : Measurement
{
	MAKE_CONST_MOCK1(read, int(int), override);
};

int main()
{
	MockMeasurement source;
	REQUIRE_CALL(source, read(7)).RETURN(21);
	return doubled(source) == 42 ? 0 : 1;
}
