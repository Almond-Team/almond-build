#include <fakeit.hpp>

#include "measurement.hpp"

int main()
{
	fakeit::Mock<Measurement> source;
	fakeit::When(Method(source, read).Using(7)).Return(21);
	const int result = doubled(source.get());
	fakeit::Verify(Method(source, read).Using(7)).Once();
	return result == 42 ? 0 : 1;
}
