#include <iostream>
#include <rapidcheck.h>

#include "squares.hpp"

int main()
{
	const bool passed = rc::check("square of a doubled input",
	                              []
	                              {
									  const int value = *rc::gen::inRange(-1000, 1001);
									  std::cout << "case=" << value << '\n';
									  RC_ASSERT(square(value * 2) == 4 * square(value));
								  });
	return passed ? 0 : 1;
}
