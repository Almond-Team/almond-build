"""Compatibility entry point for conan_workspace."""

from almond_build.project.conan_workspace import main, workspace_conan


if __name__ == "__main__":
    raise SystemExit(main())
