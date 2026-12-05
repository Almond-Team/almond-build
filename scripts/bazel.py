"""Compatibility entry point for bazel."""

from almond_build.integrations.bazel import main


if __name__ == "__main__":
    raise SystemExit(main())
