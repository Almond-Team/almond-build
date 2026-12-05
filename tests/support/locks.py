"""Read the pinned dependency files in a qualification workspace."""


def read_locks(project):
    names = ("conan.lock", "MODULE.bazel.lock")
    return {name: (project / name).read_bytes() for name in names if (project / name).is_file()}
