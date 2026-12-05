"""Compatibility entry point for llvm_coverage."""

from almond_build.integrations.llvm_coverage import KIND, collect, llvm_export, main, merge


if __name__ == "__main__":
    raise SystemExit(main())
