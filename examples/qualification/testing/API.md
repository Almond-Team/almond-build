# Segment projection

## Overview

The qualification API projects a finite point onto a two- or three-dimensional
segment that starts at the origin. The result is a segment parameter in the
closed interval [0, 1].

## API

Code using the public header calls @ref almond_qualification_header_projection "project_segment".
Code importing @ref almond_qualification_projection_module "almond.qualification.projection"
calls @ref almond_qualification_module_projection "module_projection" with the same arguments.

## Example

The projection of `(2, 9)` onto the segment from `(0, 0)` to `(4, 0)` has parameter `0.5`.

```cpp
#include <almond/qualification/projection.hpp>

static_assert(almond::qualification::project_segment<2>({2.0, 9.0}, {4.0, 0.0}) == 0.5);
```

## Input constraints

Pass point and endpoint arrays of the same dimension, either two or three. Coordinates must be finite and the dot products must be representable. A zero-length segment returns zero. Results beyond either endpoint are clamped to the corresponding bound.
