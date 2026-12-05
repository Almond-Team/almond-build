"""Compatibility entry point for benchmarks."""

from almond_build.integrations.benchmarks import main, plotly_cache


if __name__ == "__main__":
    raise SystemExit(main())
