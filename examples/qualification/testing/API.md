# Segment projection

The qualification API projects a finite point onto a two- or three-dimensional
segment that starts at the origin. The result is a segment parameter in the
closed interval [0, 1].

Code using the public header calls @ref almond_qualification_header_projection "project_segment".
Code importing @ref almond_qualification_projection_module "almond.qualification.projection"
calls @ref almond_qualification_module_projection "module_projection" with the same arguments.
