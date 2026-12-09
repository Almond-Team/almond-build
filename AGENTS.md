# Almond Build

`almond-build` provides the shared C++ build integration for the Almond ecosystem. Almond Math is the initial consumer through Conan and Xmake. Bazel is qualified on standalone examples and is intended for future Almond Library integration. Keep product targets and public headers in the consumer repositories.

## Repository entry points

- Start with `README.md` and the relevant guide under `docs/`. OpenSpec proposals and specifications live under `openspec/`.
- The Rust crate in `crates/almond-cli/` exposes the `almond` command. Python modules in `src/almond_build/` support checkout qualification tools. The Conan `python_requires` recipe in `conan/almond-build/` provides shared dependency integration. Keep Xmake rules in `xmake/`, Bazel rules in `bazel/`, and generated-project inputs in `resources/templates/`.
- `almond project init` scaffolds a managed project with `almond.lua`. The legacy TOML format is available for migration workflows. Use `--native` for the native templates. `almond project adopt` registers existing native definitions. Review the explicit managed migration before applying it. See `docs/guides/cli.md`, `docs/guides/cli-adopt.md`, and `docs/guides/managed-project.md`.

## Toolchain

- Use C++20 as the baseline. Preserve the C++23 mode for consumers and qualify changes to it separately. Target Windows 10 and 11 first, with MSVC as the primary compiler and clang-cl as a separately configured alternative. Preserve Linux portability in shared interfaces. Resolve Windows tool versions from `resources/config/windows-tools.json`.
- Use Xmake to build Almond Math targets. In projects with native definitions, keep Xmake source lists, target rules, and build actions in `xmake.lua`. In managed projects, declare portable targets in `almond.lua` and keep handwritten rules in the registered extension files.
- Use Conan 2 for C++ dependency resolution, profiles, and packaging. A consumer recipe defines the dependency graph for each final build and provides resolved metadata to Xmake.
- Use Bazel through Bazelisk for experiments and future Almond Library build coordination. Bazel's build rules may use Bzlmod. C++ libraries supplied by Conan must use the same Conan resolution in both build systems.
- Keep Rider and Visual Studio solution actions working for build, rebuild, run, and clean. Use the same backend targets, profile, and Conan resolution as the CLI. Solution actions may call shared scripts and tools directly.

## Conan integration

- Declare each directly used package in the consumer's `conanfile.py`. For example, Almond Library should declare Eigen when it includes Eigen directly, even if Almond Math also exposes Eigen through its public headers.
- Resolve direct and transitive requirements together in one Conan host graph per final build and configuration. Keep dependency requirements in recipes and the resolution in the Conan lockfile. Preserve CLI lock behavior, including automatic creation, extension when adding dependencies, and review before applying updates.
- Keep Conan host and build profiles explicit and separate. Match the selected backend's compiler, architecture, C++ standard, build mode, and MSVC runtime to the host profile. Resolve Eigen version and configuration conflicts at the Conan boundary to keep public headers and binaries compatible across consumers.
- Keep dependency generation, toolchain mapping, and the Xmake build/install helper separate. Preserve Conan component boundaries, transitive visibility, and host/build separation when translating metadata. Vendor packages and editable Git submodules must participate in the consumer's Conan graph.

## Formatting and verification

- Use the pinned clang-format with `resources/quality/.clang-format` for C++ sources, headers, and module interfaces in examples and tests. The style uses 4-column tab indentation and a 120-column limit. Keep the formatter's configuration as the source for exact rules.
- Keep headers self-contained and include what they use directly. The formatter groups angle-bracket includes before quoted includes. Preserve macro definitions and preprocessor boundaries that configure headers, and compile affected fixtures when changing include order.
- Run checks on standalone fixtures from `examples/qualification/` or copies under `build/`. Choose the relevant `tests/verify_*.py` or `scripts/quality.py` entry point. Use `tests/qualification/verify_rust_managed.py` and `tests/qualification/verify_rust_native.py` for CLI workflow changes. Record the toolchain and the operations actually verified.

## Release

- The Rust CLI version comes from `[package].version` in `Cargo.toml`. A CLI release tag must match `v<version>`. The release workflow publishes the qualified Windows archive after verifying the required evidence. The Conan integration recipe carries its own version.
- Preserve attribution and the license files included in the release archive. See `LICENSE`, `NOTICE`, `LICENSES/`, and `docs/reference/licensing.md`.

## Local output

- Put Conan-generated metadata and environment scripts under `build/conan/`. Generate IDE projects and helper scripts under `build/rider/`. An explicit solution directory controls the exported `.sln`. Use separate output directories for incompatible build configurations.
- Track recipes, shared profiles, build definitions, `almond.lua`, and lockfiles used for reproducibility. For managed projects, track `.almond/generated.json` and the files it owns. Keep prepared build outputs and personal IDE settings local. Shared Rider settings may be tracked.

## Graphify

- Use `graphify query` for architecture and relationship questions when `graphify-out/graph.json` exists. Verify implementation details in the referenced files.
- Use `graphify update .` for structural updates after code changes and the Graphify skill for semantic refreshes after documentation changes. Keep the generated index in `graphify-out/`.
