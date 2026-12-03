#pragma once

namespace external
{

	int coefficient() noexcept;

	__declspec(noinline) inline int scaled(int value) noexcept
	{
		return coefficient() * value;
	}

} // namespace external
