---@meta

-- Keep these editor declarations in sync with crates/almond-cli/src/manifest.rs.

---@alias AlmondBackend "xmake"|"bazel"
---@alias AlmondCompiler "msvc"|"clang-cl"
---@alias AlmondCppStandard 20|23
---@alias AlmondMode "debug"|"release"|"release-debug-info"|"profile"
---@alias AlmondRuntime "dynamic"|"static"
---@alias AlmondPlatform "windows"|"linux"|"macos"
---@alias AlmondTargetKind "header-only"|"static"|"shared"|"library"|"executable"|"test"|"benchmark"
---@alias AlmondVisibility "private"|"public"
---@alias AlmondOptionValue boolean|string

---@class (exact) AlmondTextOption
---@field default string
---@field values string[]

---@class (exact) AlmondCondition
---@field platforms? AlmondPlatform[]
---@field profiles? string[]
---@field backends? AlmondBackend[]
---@field options? table<string, AlmondOptionValue>

---@class (exact) AlmondProfileSettings
---@field platform? AlmondPlatform
---@field arch? string
---@field ide_name? string
---@field options? table<string, AlmondOptionValue>

---@class (exact) AlmondPrecompiledHeader
---@field header string
---@field exclude? string[]

---@class (exact) AlmondTargetFields
---@field sources? string[]
---@field exclude_sources? string[]
---@field headers? string[]
---@field public_includes? string[]
---@field private_includes? string[]
---@field external_includes? string[]
---@field library_dirs? string[]
---@field resources? string[]
---@field winresources? string[]
---@field natvis? string[]
---@field generated? string[]
---@field pch? AlmondPrecompiledHeader
---@field public_defines? string[]
---@field private_defines? string[]
---@field deps? string[]
---@field public_deps? string[]
---@field syslinks? string[]
---@field cflags? string[]
---@field cxxflags? string[]

---@class (exact) AlmondTargetVariant : AlmondTargetFields
---@field when AlmondCondition

---@class (exact) AlmondTargetSettings : AlmondTargetFields
---@field kind? AlmondTargetKind
---@field ide_group? string
---@field ide_build? boolean
---@field name? string
---@field bazel_package? string
---@field shared_if? string
---@field when? AlmondCondition
---@field variants? AlmondTargetVariant[]

---@class (exact) AlmondRequirementSettings
---@field options? table<string, string>
---@field when? AlmondCondition

---@class (exact) AlmondPackage
---@field version string
---@field backend? AlmondBackend
---@field main_target string
---@field components string[]

---@class (exact) AlmondExtension
---@field backend "xmake"|"bazel"|"conan"
---@field path string
---@field symbol string
---@field stage? "build"|"declare"|"generate"|"package"
---@field targets? string[]
---@field inputs? string[]
---@field outputs? string[]
---@field sources? string[]
---@field resources? string[]
---@field when? AlmondCondition

---@class (exact) AlmondIdeProjectOptions
---@field build? boolean Include the project in Build Solution. Defaults to false.
---@field group? string Slash-separated solution folder.

---@class (exact) AlmondToolPaths
---@field conan_path? string
---@field xmake_path? string
---@field bazel_path? string
---@field clang_cl_path? string
---@field vs_root? string
---@field conan_home? string

---@class (exact) AlmondQualitySettings
---@field clang_format_config? string
---@field clang_tidy_config? string
---@field ruff_config? string
---@field stylua_config? string
---@field doxygen_config? string

---@class (exact) AlmondXmakeCache
---@field enabled? boolean
---@field directory? string

---@class (exact) AlmondXmakeSettings
---@field jobs? integer
---@field link_jobs? integer
---@field verbose? boolean
---@field output_root? string
---@field cache? AlmondXmakeCache

---@class (exact) AlmondBazelSettings
---@field jobs? integer
---@field repository_cache? string
---@field output_root? string
---@field package_cache_root? string

---@class (exact) AlmondConanSettings
---@field default_remote? string

---Declare the workspace and enter its configuration scope.
---@param name string
function workspace(name) end

---Use build targets declared by the selected backend.
function native() end

---Set the kind of a native workspace.
---@param value "app"|"library"
function nativekind(value) end

---Set the workspace's default backend.
---@param value AlmondBackend
function backend(value) end

---Set the list of enabled backends.
---@param values AlmondBackend[]
function backends(values) end

---Declare Boolean and enumerated workspace options.
---@param definitions table<string, boolean|AlmondTextOption>
function options(definitions) end

---Declare Bazel module versions by module name.
---@param versions table<string, string>
function bazelmodules(versions) end

---Declare the managed package and its exported targets.
---@param settings AlmondPackage
function package(settings) end

---Register an extension for a managed build. The allowed stage depends on the backend.
---@param id string
---@param settings AlmondExtension
function extension(id, settings) end

---Preserve project identities across IDE exports.
---@param guids table<string, string>
function projectguids(guids) end

---Set the workspace's Conan options, keyed by Conan option pattern.
---@param values table<string, string>
function conanoptions(values) end

---@param name string
function defaultprofile(name) end

---Add workspace-relative files to Solution Items.
---@param paths string[]
function solutionitems(paths) end

---Set the workspace-relative IDE export directory.
---@param path string
function solutiondir(path) end

---@param paths AlmondToolPaths
function tools(paths) end

---@param settings AlmondQualitySettings
function qualitysettings(settings) end

---@param settings AlmondXmakeSettings
function xmakesettings(settings) end

---@param settings AlmondBazelSettings
function bazelsettings(settings) end

---@param settings AlmondConanSettings
function conansettings(settings) end

---Add an existing project file to the solution.
---@param name string
---@param path string Workspace-relative project file.
---@param settings? AlmondIdeProjectOptions
function ideproject(name, path, settings) end

---Set the C++ standard in the workspace or current profile.
---@param version AlmondCppStandard
function cppstd(version) end

---Declare a build profile and enter its configuration scope.
---@param name string
function profile(name) end

---@param value AlmondMode
function mode(value) end

---@param value AlmondCompiler
function compiler(value) end

---@param value AlmondRuntime
function runtime(value) end

---@param settings AlmondProfileSettings
function profilesettings(settings) end

---Declare a managed target and enter its configuration scope.
---@param name string
function project(name) end

---@param value AlmondTargetKind
function kind(value) end

---Replace the current target's settings with the supplied table.
---@param settings AlmondTargetSettings
function targetsettings(settings) end

---Enable the current target when the condition matches.
---@param condition AlmondCondition
function targetwhen(condition) end

---Add settings to the current target when the condition matches.
---@param variant AlmondTargetVariant
function targetvariant(variant) end

---@param group string Slash-separated solution folder.
function projectgroup(group) end

---@param enabled boolean
function buildinide(enabled) end

---Declare a named launch and enter its configuration scope.
---@param name string
function launch(name) end

---@param name string Exact target name or native Bazel label.
function launch_target(name) end

---@param path string Workspace-relative working directory.
function working_directory(path) end

---@param values string[] One entry per argument, including any empty arguments.
function arguments(values) end

---@param variables table<string, string>
function environment(variables) end

---@param paths string[] Workspace-relative source paths or globs.
function files(paths) end

---@param paths string[] Workspace-relative header paths or globs.
function headers(paths) end

---@param paths string[]
function resources(paths) end

---@param paths string[]
function winresources(paths) end

---@param paths string[]
function natvis(paths) end

---@param paths string[] Exact workspace-relative output paths.
function generatedfiles(paths) end

---@param settings AlmondPrecompiledHeader
function pch(settings) end

---@param paths string[] Workspace-relative include directories.
function publicincludedirs(paths) end

---@param targets string[]
function targetdeps(targets) end

---@param paths string[] Absolute external include directories.
function externalincludedirs(paths) end

---@param paths string[] Absolute external library directories.
function externallibdirs(paths) end

---@param libraries string[] System library names.
function syslinks(libraries) end

---Declare a Conan host requirement and enter its component-binding scope.
---@param reference string Conan name/version or name/[version range].
function hostrequire(reference) end

---Declare a Conan build tool requirement.
---@param reference string Conan name/version or name/[version range].
function buildrequire(reference) end

---Declare a Conan requirement with per-package options or conditions.
---@param context "host"|"build"
---@param reference string
---@param settings AlmondRequirementSettings
function requirementsettings(context, reference, settings) end

---Bind a component of the active host requirement to a target.
---@param target string
---@param name string
---@param visibility? AlmondVisibility Defaults to private.
function component(target, name, visibility) end

---Read an environment variable and record its name as an input to Almond.
---@param name string
---@return string? value Nil if unset. An empty value is returned unchanged.
function env(name) end

---Return an absolute path under the current workspace.
---@param relative? string Defaults to the workspace root.
---@return string path
function workspacepath(relative) end

---Join a base path and workspace-relative path segments.
---@param base string
---@param ... string
---@return string path
function pathjoin(base, ...) end

---Evaluate a Lua file relative to the calling manifest file in the same workspace.
---@param path string
function include(path) end

---Read Conan requirements and options from a workspace-relative TOML file.
---@param path string
function dependencyfile(path) end
