Segment projection
==================

Overview
--------

Use :cpp:func:`almond::qualification::project_segment` from the public header
or :cpp:func:`almond::qualification::module_projection` from
``almond.qualification.projection``. Both accept two or three coordinates and
return a normalized segment parameter.

Example
-------

Projecting (2, 9) onto the segment from (0, 0) to (4, 0) returns 0.5. Pass
finite coordinates whose dot products are representable. A zero-length segment
returns zero.

API reference
-------------

.. toctree::
   :maxdepth: 1

   reference
