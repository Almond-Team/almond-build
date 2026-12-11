def _repository(ctx):
    packages = json.decode(ctx.read(ctx.getenv("ALMOND_BAZEL_PACKAGES")))
    folder = ctx.path(packages["almond-cli-fixture"]["package_folder"])
    ctx.symlink(folder.get_child("include"), "include")
    ctx.file("BUILD.bazel", """
load("@rules_cc//cc:cc_library.bzl", "cc_library")
cc_library(name = "api", hdrs = glob(["include/*.hpp"]), includes = ["include"], visibility = ["//visibility:public"])
""")

_conan_api = repository_rule(implementation = _repository)

def _extension(ctx):
    _conan_api(name = "fixture")

fixture = module_extension(implementation = _extension)
