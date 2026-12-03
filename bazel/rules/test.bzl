"""GoogleTest targets using the Conan-resolved GoogleMock library."""

load("@rules_cc//cc:cc_test.bzl", "cc_test")

def almond_test(name, srcs, deps = [], **kwargs):
    """Create a GoogleTest target with the Bazel XML report environment."""
    cc_test(
        name = name,
        srcs = srcs,
        deps = deps + ["@gtest//:gtest-gmock"],
        **kwargs
    )
