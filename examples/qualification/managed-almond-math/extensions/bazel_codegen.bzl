"""Generate a C++ source in the Bazel package that uses the extension."""

def math_codegen(context):
    source = "//extensions:value.cpp.in"
    output = context.sources[0].split(":")[-1]
    native.genrule(
        name = context.extension + "_source",
        srcs = [source],
        outs = [output],
        cmd = 'cp "$(location %s)" "$@"' % source,
        cmd_bat = 'copy /Y "$(location %s)" "$@" >NUL' % source,
    )
