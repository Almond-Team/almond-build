#pragma once

struct Measurement
{
	virtual ~Measurement() = default;
	virtual int read(int channel) const = 0;
};

inline int doubled(const Measurement& source)
{
	return source.read(7) * 2;
}
