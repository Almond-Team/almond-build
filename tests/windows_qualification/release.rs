use super::{Workspace, configured_path, graph_node, load_json, read_conan_graph};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::ffi::OsStr;
use std::fs;
use std::path::{Path, PathBuf};

const ARGUMENTS: &[&str] = &["two words", "", "-flag", "quote\"x", "✓"];
const FIXTURES: &str = "tests/fixtures/windows-release";

#[path = "release/rider_msbuild.rs"]
mod rider_msbuild;

fn workspace(fixture: &str) -> Workspace {
    Workspace::new(&format!("{FIXTURES}/{fixture}"))
}

fn profile(workspace: &Workspace, native: Option<&str>) -> Value {
    let setup = load_json(configured_path("ALMOND_QUALIFICATION_SETUP"));
    let compiler = setup["profile"]["compiler"].as_str().unwrap();
    let manifest = workspace.root.join("almond.lua");
    let mut source = if let Some(backend) = native {
        format!("workspace \"native-qualification\"\n    native()\n    backend {backend:?}\n")
    } else {
        fs::read_to_string(&manifest).unwrap().replace("\r\n", "\n")
    };
    for (profile, options) in [("debug", ""), ("release", "    cppstd(23)\n")] {
        let declaration = format!("profile {profile:?}\n");
        let properties = format!("    compiler {compiler:?}\n");
        if native.is_some() {
            source.push_str(&format!("{declaration}{properties}{options}"));
        } else {
            source = source.replace(
                &format!("\n{declaration}"),
                &format!("\n{declaration}{properties}"),
            );
        }
    }
    fs::write(manifest, source).unwrap();
    for profile in ["debug", "release"] {
        let declared = workspace.almond(
            &format!("profile-{profile}"),
            &["project", "profile", "show", profile],
        );
        assert_eq!(declared["compiler"], compiler);
    }
    setup
}

fn export_fixture(workspace: &Workspace, version: &str, value: u8) {
    let producer = workspace
        .root
        .parent()
        .unwrap()
        .join(format!("producer-{version}"));
    let include = producer.join("include");
    fs::create_dir_all(&include).unwrap();
    fs::write(
        include.join("almond_cli_fixture.hpp"),
        format!("#pragma once\nconstexpr int almond_cli_fixture() {{ return {value}; }}\n"),
    )
    .unwrap();
    fs::write(
        producer.join("conanfile.py"),
        format!(
            r#"
from conan import ConanFile
from conan.tools.files import copy
from pathlib import Path

class Fixture(ConanFile):
    name = "almond-cli-fixture"
    version = {version:?}
    package_type = "header-library"
    exports_sources = "include/*"
    options = {{"with_marker": [True, False]}}
    default_options = {{"with_marker": False}}

    def package(self):
        copy(self, "*.hpp", str(Path(self.source_folder) / "include"),
             str(Path(self.package_folder) / "include"))

    def package_info(self):
        self.cpp_info.components["api"].includedirs = ["include"]
        if self.options.with_marker:
            self.cpp_info.components["api"].defines = ["ALMOND_DEP_MARKER=1"]
"#
        ),
    )
    .unwrap();
    export(workspace, &format!("export-producer-{version}"), &producer);
}

fn export(workspace: &Workspace, label: &str, recipe: &Path) {
    workspace.run(
        label,
        workspace
            .command(&workspace.conan)
            .arg("export")
            .arg(recipe)
            .arg("--no-remote"),
    );
}

fn export_recipes(workspace: &Workspace) {
    export_fixture(workspace, "1.0", 42);
    let generator = workspace.root.parent().unwrap().join("generator");
    fs::create_dir_all(&generator).unwrap();
    fs::write(
        generator.join("conanfile.py"),
        r#"
from conan import ConanFile

class Generator(ConanFile):
    name = "almond-cli-generator"
    version = "1.0"
    package_type = "application"

    def package_info(self):
        self.buildenv_info.define("ALMOND_FIXTURE_TOOL", "present")
"#,
    )
    .unwrap();
    export(workspace, "export-generator", &generator);
    workspace.run(
        "disable-remote",
        workspace
            .command(&workspace.conan)
            .args(["remote", "disable", "conancenter"]),
    );
}

fn output(report: &Value, stream: &str) -> String {
    fs::read_to_string(report["output"][stream].as_str().unwrap()).unwrap()
}

fn run_fixture(workspace: &Workspace, profile: &str, target: &str) -> Value {
    let mut args = vec![
        "build",
        "run",
        "--profile",
        profile,
        "--target",
        target,
        "--",
    ];
    args.extend(ARGUMENTS);
    let report = workspace.almond(&format!("run-{profile}"), &args);
    assert!(output(&report, "stdout").contains("almond fixture argv verified"));
    assert_eq!(report["conan"]["reused"], true);
    report
}

fn msbuild(workspace: &Workspace, label: &str, path: &str, action: &str, profile: &str) {
    let executable = configured_path("ALMOND_QUALIFICATION_MSBUILD");
    let mut command = workspace.command(&executable);
    command
        .args([
            path,
            "-nologo",
            &format!("-target:{action}"),
            &format!("-p:Configuration={profile}"),
            "-p:Platform=x64",
        ])
        .env_remove("CONAN_HOME")
        .env_remove("ALMOND_CONAN_PATH")
        .env_remove("ALMOND_XMAKE_PATH")
        .env_remove("ALMOND_CLANG_CL_PATH")
        .env_remove("ALMOND_VS_ROOT")
        .env(
            "PATH",
            configured_path("SystemRoot").join(OsStr::new("System32")),
        );
    workspace.run(label, &mut command);
}

fn assert_test_failure(workspace: &Workspace, label: &str, args: &[&str]) -> Value {
    let output = workspace.capture(label, &mut workspace.almond_command(args));
    assert_eq!(output.status.code(), Some(1), "{label}");
    let report: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(report["status"], "failed");
    report
}

#[test]
#[ignore = "requires pinned Xmake, MSBuild and Conan"]
fn managed_xmake() {
    let workspace = workspace("managed-xmake");
    let setup = profile(&workspace, None);
    fs::create_dir(workspace.root.join("src/empty")).unwrap();
    export_recipes(&workspace);
    let cold = assert_test_failure(
        &workspace,
        "cold-generate-check",
        &["project", "generate", "--check"],
    );
    assert_eq!(cold["diagnostic_code"], "ALMOND-MANAGED-STALE");
    assert!(!workspace.root.join("build").exists());
    let mut profiles = BTreeMap::new();
    for profile in ["debug", "release"] {
        let built = workspace.almond(
            &format!("build-{profile}"),
            &[
                "build",
                "--profile",
                profile,
                "--target",
                "app",
                "--build-missing",
            ],
        );
        let graph = read_conan_graph(&built);
        assert_eq!(
            graph_node(&graph, "almond-cli-fixture")["options"]["with_marker"],
            "True"
        );
        assert!(
            graph["graph"]["nodes"]
                .as_object()
                .unwrap()
                .values()
                .any(|node| node["name"] == "almond-cli-generator" && node["context"] == "build")
        );
        profiles.insert(
            profile,
            json!({"build": built, "run": run_fixture(&workspace, profile, "app")}),
        );
    }
    let lock = workspace.root.join("conan.lock");
    let locked = fs::read(&lock).unwrap();
    let launch = workspace.almond(
        "launch",
        &["build", "run", "--profile", "debug", "--launch", "verify"],
    );
    assert!(output(&launch, "stdout").contains("almond fixture launch verified"));
    let mut solutions = BTreeMap::new();
    let mut debug_guid = None;
    for format in ["sln", "slnx"] {
        let args = [
            "ide",
            "generate",
            "visual-studio",
            "--solution-format",
            format,
            "--database",
            "IDE export & check/compile_commands.json",
            "--launch",
            "verify",
        ];
        let solution = workspace.almond(&format!("generate-{format}"), &args);
        let path = solution["solution"].as_str().unwrap();
        assert_eq!(
            Path::new(path).parent().unwrap(),
            workspace.root.join("IDE export & check")
        );
        let content = fs::read_to_string(path).unwrap();
        let id = "{4386F8AB-7018-4CF6-9E1E-83BDAD19601B}";
        for token in [
            "Inspect",
            "Active",
            "custom.lua",
            "almond-deps.toml",
            "Refresh Solution",
        ] {
            assert!(content.contains(token), "{format} is missing {token}");
        }
        if format == "sln" {
            assert!(content.contains(&format!("{id}.release|x64.ActiveCfg = Debug|x64")));
            assert!(!content.contains(&format!("{id}.debug|x64.Build.0")));
            debug_guid = content
                .lines()
                .find(|line| line.starts_with("Project(") && line.contains("\"app\","))
                .and_then(|line| line.rsplit('"').nth(1))
                .map(str::to_owned);
        } else {
            assert!(
                content.to_ascii_lowercase().contains(
                    debug_guid
                        .as_ref()
                        .unwrap()
                        .trim_matches(['{', '}'])
                        .to_ascii_lowercase()
                        .as_str()
                )
            );
        }
        let repeat = workspace.almond(&format!("unchanged-{format}"), &args);
        assert_eq!(repeat["changed_outputs"], 0);
        assert_eq!(repeat["timing_ms"]["metadata"], 0);
        let app = workspace
            .root
            .join("build/almond/xmake/profile-debug/artifacts/bin/app.exe");
        let marker = workspace.root.join("config & notes/active.stamp");
        for action in ["Build", "Rebuild", "Clean"] {
            if marker.exists() {
                fs::remove_file(&marker).unwrap();
            }
            msbuild(
                &workspace,
                &format!("{format}-{action}"),
                path,
                action,
                "debug",
            );
            assert_eq!(app.is_file(), action != "Clean");
            assert!(marker.is_file());
        }
        fs::remove_file(&marker).unwrap();
        msbuild(
            &workspace,
            &format!("{format}-release"),
            path,
            "Build",
            "release",
        );
        assert!(!marker.exists());
        solutions.insert(format, solution);
    }
    let solution = &solutions["sln"];
    let project = solution["project_files"]["app"].as_str().unwrap();
    let filters = fs::read_to_string(format!("{project}.filters")).unwrap();
    assert!(filters.contains("src\\empty"));
    let props = fs::read_to_string(format!("{project}.almond.props")).unwrap();
    for token in [
        "ALMOND_DEP_MARKER=1",
        "stdcpp20",
        "stdcpp23",
        "ALMOND_LAUNCH_MARKER=fixture",
    ] {
        assert!(props.contains(token), "missing MSBuild metadata {token}");
    }
    let rider = workspace.almond(
        "rider",
        &[
            "ide",
            "generate",
            "rider",
            "--solution-dir",
            "Rider export",
            "--launch",
            "verify",
        ],
    );
    assert!(
        Path::new(rider["solution"].as_str().unwrap())
            .parent()
            .unwrap()
            .join(".run")
            .is_dir()
    );
    verify_rider_refresh(&workspace, &rider);
    let request = solution["request"].as_str().unwrap();
    let added = workspace.root.join("src/new.cpp");
    let renamed = workspace.root.join("src/renamed.cpp");
    fs::write(&added, "int new_source() { return 7; }\n").unwrap();
    msbuild(
        &workspace,
        "refresh-project",
        solution["refresh_project"].as_str().unwrap(),
        "Build",
        "debug",
    );
    let database = workspace
        .root
        .join("IDE export & check/compile_commands.json");
    assert!(fs::read_to_string(&database).unwrap().contains("new.cpp"));
    assert!(fs::read_to_string(project).unwrap().contains("new.cpp"));
    fs::rename(&added, &renamed).unwrap();
    workspace.almond("rename-source", &["ide", "refresh", "--request", request]);
    assert!(fs::read_to_string(project).unwrap().contains("renamed.cpp"));
    fs::remove_file(&renamed).unwrap();
    workspace.almond("remove-source", &["ide", "refresh", "--request", request]);
    assert!(!fs::read_to_string(project).unwrap().contains("renamed.cpp"));
    assert!(
        !fs::read_to_string(&database)
            .unwrap()
            .contains("renamed.cpp")
    );
    let owner = workspace.root.join("almond-deps.toml");
    let original = fs::read_to_string(&owner).unwrap();
    export_fixture(&workspace, "2.0", 44);
    let before = fs::read(project).unwrap();
    fs::write(
        &owner,
        original.replace("almond-cli-fixture/1.0", "almond-cli-fixture/2.0"),
    )
    .unwrap();
    let failed = assert_test_failure(
        &workspace,
        "stale-lock-refresh",
        &["ide", "refresh", "--request", request],
    );
    assert!(matches!(
        failed["diagnostic_code"].as_str(),
        Some("ALMOND-PROCESS-EXIT" | "ALMOND-CONAN-LOCK-STALE")
    ));
    assert_eq!(fs::read(project).unwrap(), before);
    fs::write(owner, original).unwrap();
    assert_eq!(fs::read(lock).unwrap(), locked);
    workspace.save(&json!({"compiler":setup["profile"]["compiler"], "profiles":profiles, "solutions":solutions, "rider":rider}));
}

fn verify_rider_refresh(workspace: &Workspace, rider: &Value) {
    assert_eq!(rider["msbuild_mode"], "builtin");
    let path = Path::new(rider["solution"].as_str().unwrap());
    let original = fs::read_to_string(path).unwrap();
    let eol = if original.contains("\r\n") {
        "\r\n"
    } else {
        "\n"
    };
    let section = [
        "\tGlobalSection(RiderSharedRunConfigurations) = postSolution",
        "\t\tFile = .run\\Personal Debug.run.xml",
        "\t\tFile = .run\\Personal Release.run.xml",
        "\tEndGlobalSection",
        "",
    ]
    .join(eol);
    let mut settings = BTreeMap::new();
    for (name, config) in [("Personal Debug", "debug"), ("Personal Release", "release")] {
        let file = path
            .parent()
            .unwrap()
            .join(".run")
            .join(format!("{name}.run.xml"));
        let content = format!(
            "<component name=\"ProjectRunConfigurationManager\"><configuration name=\"{name}\" type=\"CMakeRunConfiguration\" CONFIG_NAME=\"{config}\" /></component>\n"
        );
        fs::write(&file, &content).unwrap();
        settings.insert(file, content.into_bytes());
    }
    let user_settings = PathBuf::from(format!("{}.DotSettings.user", path.display()));
    let user_settings_bytes = b"<ResourceDictionary xmlns=\"http://schemas.microsoft.com/winfx/2006/xaml/presentation\" />\n";
    fs::write(&user_settings, user_settings_bytes).unwrap();
    settings.insert(user_settings, user_settings_bytes.to_vec());
    let app = original
        .lines()
        .find(|line| line.starts_with("Project(") && line.contains("\"app\","))
        .unwrap();
    fs::write(
        path,
        original.replacen(
            &format!("EndGlobal{eol}"),
            &format!("{section}EndGlobal{eol}"),
            1,
        ),
    )
    .unwrap();
    let manifest = workspace.root.join("almond.lua");
    let source = fs::read_to_string(&manifest).unwrap();
    fs::write(
        workspace.root.join("refresh-note.txt"),
        "added by the qualification fixture\n",
    )
    .unwrap();
    fs::write(
        &manifest,
        source.replace(
            "solutionitems { \"config & notes/custom.lua\" }",
            "solutionitems { \"config & notes/custom.lua\", \"refresh-note.txt\" }",
        ),
    )
    .unwrap();

    let refreshed = workspace.almond("rider-refresh", &["ide", "refresh"]);
    assert_eq!(refreshed["request"], rider["request"]);
    assert_eq!(refreshed["solution"], rider["solution"]);
    assert_eq!(refreshed["msbuild"], rider["msbuild"]);
    assert!(Path::new(refreshed["msbuild"].as_str().unwrap()).is_file());
    assert!(refreshed["changed_outputs"].as_u64().unwrap() > 0);
    let merged = fs::read_to_string(path).unwrap();
    assert!(merged.contains("refresh-note.txt"));
    assert!(merged.contains(&section));
    assert!(merged.lines().any(|line| line == app));
    let modified = fs::metadata(path).unwrap().modified().unwrap();
    let repeated = workspace.almond("rider-refresh-unchanged", &["ide", "refresh"]);
    assert_eq!(repeated["changed_outputs"], 0);
    assert_eq!(repeated["cache"], "inputs-match");
    assert_eq!(fs::read(path).unwrap(), merged.as_bytes());
    assert_eq!(fs::metadata(path).unwrap().modified().unwrap(), modified);

    let request = rider["request"].as_str().unwrap();
    let native = workspace.almond(
        "rider-switch-native",
        &["ide", "refresh", "--request", request, "--native-msbuild"],
    );
    assert_eq!(native["solution"], rider["solution"]);
    assert_eq!(native["msbuild_mode"], "native");
    assert_ne!(
        native["project_files"]["app"],
        rider["project_files"]["app"]
    );
    assert_eq!(
        workspace.almond(
            "rider-native-sticky",
            &["ide", "refresh", "--request", request]
        )["msbuild_mode"],
        "native"
    );
    let native_solution = fs::read_to_string(path).unwrap();
    let guid = app.rsplit_once(',').unwrap().1;
    assert!(native_solution.lines().any(|line| {
        line.starts_with("Project(") && line.contains("\"app\",") && line.ends_with(guid)
    }));
    assert!(native_solution.contains(&section));
    for (file, before) in &settings {
        assert_eq!(&fs::read(file).unwrap(), before);
    }

    // Reproduce the request and its ownership receipt as written before MSBuild modes existed.
    let relative_request = PathBuf::from(format!("build/rider/almond/requests/{request}.json"));
    let saved_request = workspace.root.join(&relative_request);
    let mut legacy = load_json(saved_request.clone());
    legacy
        .as_object_mut()
        .unwrap()
        .remove("msbuild_mode")
        .unwrap();
    let legacy_bytes = serde_json::to_vec_pretty(&legacy).unwrap();
    fs::write(&saved_request, &legacy_bytes).unwrap();
    let inventory_path = workspace
        .root
        .join("build/rider/xmake/almond/inventory.json");
    let mut inventory = load_json(inventory_path.clone());
    let (_, hash) = inventory["files"]
        .as_object_mut()
        .unwrap()
        .iter_mut()
        .find(|(file, _)| Path::new(file) == relative_request)
        .unwrap();
    *hash = blake3::hash(&legacy_bytes).to_hex().as_str().into();
    fs::write(
        &inventory_path,
        serde_json::to_vec_pretty(&inventory).unwrap(),
    )
    .unwrap();

    let migrated = workspace.almond(
        "rider-refresh-legacy",
        &["ide", "refresh", "--request", request],
    );
    assert_eq!(migrated["msbuild_mode"], "builtin");
    assert_eq!(migrated["project_files"], rider["project_files"]);
    assert_eq!(load_json(saved_request)["msbuild_mode"], "builtin");
    assert_eq!(fs::read(path).unwrap(), merged.as_bytes());
    for (file, before) in settings {
        assert_eq!(fs::read(file).unwrap(), before);
    }
    msbuild(
        workspace,
        "rider-refresh-project",
        migrated["refresh_project"].as_str().unwrap(),
        "Build",
        "debug",
    );
    fs::write(manifest, source).unwrap();
}

#[test]
#[ignore = "requires pinned Xmake, MSBuild and Conan"]
fn native_xmake() {
    let workspace = workspace("native-xmake");
    let setup = profile(&workspace, Some("xmake"));
    export_recipes(&workspace);
    let mut profiles = BTreeMap::new();
    for profile in ["debug", "release"] {
        let build = workspace.almond(
            &format!("build-{profile}"),
            &[
                "build",
                "--profile",
                profile,
                "--target",
                "native-app",
                "--build-missing",
            ],
        );
        let targets = build["resolved_native_targets"].as_array().unwrap();
        assert_eq!(targets.len(), 2);
        let app = targets
            .iter()
            .find(|item| item["name"] == "native-app")
            .unwrap();
        assert_eq!(app["dependencies"], json!(["core"]));
        assert_eq!(app["system_links"], json!(["ws2_32"]));
        assert_eq!(app["conan_components"], json!(["almond-cli-fixture::api"]));
        assert!(Path::new(app["output"].as_str().unwrap()).is_file());
        profiles.insert(
            profile,
            json!({"build": build, "run": run_fixture(&workspace, profile, "native-app")}),
        );
    }
    let lock = workspace.root.join("conan.lock");
    let locked = fs::read(&lock).unwrap();
    let why = workspace.almond(
        "why-system",
        &["deps", "why", "ws2_32", "--profile", "debug"],
    );
    assert_eq!(why["target_source"], "xmake-configured");
    assert!(why["paths"].as_array().unwrap().contains(&json!([
        "workspace",
        "target:native-app",
        "system:ws2_32"
    ])));
    let query = workspace.almond(
        "query",
        &[
            "ide",
            "generate",
            "visual-studio",
            "--solution-dir",
            "Query IDE",
            "--target-query",
            "name=native-*,kind=executable",
        ],
    );
    assert_eq!(query["selected_targets"], json!(["native-app"]));
    assert!(query["project_files"]["core"].as_str().is_some());
    let solutions = native_solutions(&workspace, &["native-app", "core"]);
    assert_eq!(fs::read(lock).unwrap(), locked);
    workspace.save(&json!({"compiler":setup["profile"]["compiler"], "profiles":profiles, "solutions":solutions, "query":query}));
}

fn native_solutions(workspace: &Workspace, targets: &[&str]) -> BTreeMap<&'static str, Value> {
    let mut solutions = BTreeMap::new();
    for format in ["sln", "slnx"] {
        let args = [
            "ide",
            "generate",
            "visual-studio",
            "--solution-dir",
            "Native IDE",
            "--solution-format",
            format,
        ];
        let solution = workspace.almond(&format!("solution-{format}"), &args);
        let repeated = workspace.almond(&format!("unchanged-{format}"), &args);
        assert_eq!(repeated["changed_outputs"], 0);
        let path = solution["solution"].as_str().unwrap();
        let source = fs::read_to_string(path).unwrap();
        for target in targets {
            assert!(source.contains(target), "missing {target} in {path}");
        }
        for action in ["Build", "Rebuild", "Clean"] {
            msbuild(
                workspace,
                &format!("{format}-{action}"),
                path,
                action,
                "debug",
            );
        }
        solutions.insert(format, solution);
    }
    solutions
}

#[test]
#[ignore = "requires pinned Bazel, MSBuild and Conan"]
fn native_bazel() {
    let workspace = workspace("native-bazel");
    let setup = profile(&workspace, Some("bazel"));
    export_recipes(&workspace);
    let debug = workspace.almond(
        "build-debug",
        &[
            "build",
            "--profile",
            "debug",
            "--target",
            "//:probe",
            "--build-missing",
        ],
    );
    let locks = ["conan.lock", "MODULE.bazel.lock"].map(|name| {
        (
            workspace.root.join(name),
            fs::read(workspace.root.join(name)).unwrap(),
        )
    });
    let configured = workspace.almond(
        "configure",
        &[
            "build",
            "configure",
            "--profile",
            "debug",
            "--target",
            "//:probe",
            "--database",
            "Bazel export/compile_commands.json",
        ],
    );
    let target = &configured["resolved_bazel_targets"][0];
    assert_eq!(target["label"], "//:probe");
    assert_eq!(target["rule_class"], "cc_binary");
    let database = load_json(configured["compilation_database"].as_str().unwrap().into());
    let entries = database.as_array().unwrap();
    assert_eq!(entries.len(), 1);
    assert!(entries[0]["file"].as_str().unwrap().ends_with("main.cpp"));
    let ran = run_fixture(&workspace, "debug", "//:probe");
    let release = workspace.almond(
        "build-release",
        &[
            "build",
            "--profile",
            "release",
            "--target",
            "//:probe",
            "--build-missing",
        ],
    );
    let tests = workspace.almond(
        "tests",
        &[
            "test",
            "run",
            "--profile",
            "release",
            "--filter",
            "//:probe-test",
        ],
    );
    assert_eq!(tests["targets"], json!(["//:probe-test"]));
    assert_eq!(tests["results"][0]["output"]["exit_code"], 0);
    let why = workspace.almond(
        "why-system",
        &[
            "deps",
            "why",
            "ws2_32",
            "--profile",
            "debug",
            "--view",
            "json",
        ],
    );
    assert_eq!(why["target_source"], "bazel-configured");
    assert!(!why["paths"].as_array().unwrap().is_empty());
    let solutions = native_solutions(&workspace, &["//:probe", "//:core"]);
    let core = solutions["sln"]["project_files"]["//:core"]
        .as_str()
        .unwrap();
    for path in [core.to_owned(), format!("{core}.filters")] {
        let project = fs::read_to_string(path).unwrap();
        assert!(
            project
                .lines()
                .any(|line| line.contains("generated.hpp") && line.contains("debug"))
        );
    }
    for (path, contents) in locks {
        assert_eq!(fs::read(path).unwrap(), contents);
    }
    workspace.save(&json!({"compiler":setup["profile"]["compiler"], "build":debug, "configured":configured, "run":ran, "release":release, "tests":tests, "solutions":solutions}));
}

#[test]
#[ignore = "requires pinned Xmake, Bazel, clang-cl, CMake, Ninja and Conan"]
fn release_package() {
    let mut receipts = BTreeMap::new();
    for (backend, mode, profile) in [
        ("xmake", "managed", "debug"),
        ("xmake", "native", "release"),
        ("bazel", "managed", "debug"),
    ] {
        let workspace = workspace("package");
        let case = format!("{backend}-{mode}");
        let name = format!("package-{case}");
        let init = [
            "project",
            "init",
            "--kind",
            "library",
            "--backend",
            backend,
            "--name",
            &name,
            &format!("--{mode}"),
        ];
        workspace.almond(&format!("{case}-init"), &init);
        assert_eq!(
            workspace.almond(&format!("{case}-repeat"), &init)["created"],
            json!([])
        );
        let manifest = workspace.root.join("almond.lua");
        let mut source = fs::read_to_string(&manifest).unwrap();
        if mode == "native" {
            source = source.replace(
                "profile \"release\"\n",
                "profile \"release\"\n    compiler \"clang-cl\"\n    cppstd(23)\n",
            );
            let recipe = workspace.root.join("conanfile.py");
            let original = fs::read_to_string(&recipe).unwrap();
            let updated = original.replacen(
                "    def build(self):\n",
                "    def build(self):\n        print('native build output', flush=True)\n",
                1,
            );
            assert_ne!(original, updated);
            fs::write(recipe, updated).unwrap();
        } else {
            source.push_str(&format!("\nextension(\"notes\", {{ backend = \"conan\", path = \"notes.py\", symbol = \"publish\", targets = {{ {name:?} }}, inputs = {{ \"notes.txt\" }}, outputs = {{ \"manifest.txt\" }} }})\n"));
            if backend == "bazel" {
                source = source.replace(
                    &format!("components = {{ {name:?} }}"),
                    &format!("components = {{ {name:?}, \"ffi\" }}"),
                );
                source.push_str(
                    "\nproject \"ffi\"\n    kind \"shared\"\n    files { \"src/ffi.cpp\" }\n",
                );
                fs::write(
                    workspace.root.join("src/ffi.cpp"),
                    "extern \"C\" __declspec(dllexport) int fixture() { return 7; }\n",
                )
                .unwrap();
            }
        }
        fs::write(manifest, source).unwrap();
        workspace.run(
            &format!("{case}-disable-remote"),
            workspace
                .command(&workspace.conan)
                .args(["remote", "disable", "conancenter"]),
        );
        let mut args = vec!["package", "create", "--profile", profile];
        if backend == "xmake" {
            args.push("--offline");
        }
        let receipt = workspace.almond(&format!("{case}-create"), &args);
        let graph = load_json(receipt["graph"].as_str().unwrap().into());
        let package = Path::new(
            graph_node(&graph, &name)["package_folder"]
                .as_str()
                .unwrap(),
        );
        assert!(package.join("include/library.hpp").is_file());
        assert!(package.join(format!("lib/{name}.lib")).is_file());
        let profiles = Path::new(receipt["directory"].as_str().unwrap());
        assert!(
            profiles.join("host.profile").is_file() && profiles.join("build.profile").is_file()
        );
        if mode == "native" {
            assert!(
                ["stdout", "stderr"]
                    .iter()
                    .any(|stream| output(&receipt, stream).contains("native build output"))
            );
        } else {
            let notes = package.join("res/almond/notes");
            assert_eq!(
                fs::read_to_string(notes.join("manifest.txt")).unwrap(),
                "qualification:debug"
            );
            assert!(!notes.join("scratch.txt").exists());
        }
        if backend == "bazel" {
            assert!(package.join("bin/ffi.dll").is_file() && package.join("lib/ffi.lib").is_file());
        }
        if case == "xmake-managed" {
            let cmake = format!(
                "cmake_minimum_required(VERSION 3.20)\nproject(PackageConsumer LANGUAGES CXX)\nfind_package({name} CONFIG REQUIRED)\nadd_executable(consumer main.cpp)\ntarget_link_libraries(consumer PRIVATE {name}::{name})\n"
            );
            fs::write(workspace.root.join("test-consumer/CMakeLists.txt"), cmake).unwrap();
            let verified = workspace.almond(
                "verify-consumer",
                &[
                    "package",
                    "verify",
                    "--profile",
                    profile,
                    "--consumer",
                    "test-consumer",
                    "--offline",
                ],
            );
            assert_eq!(verified["tested"], receipt["reference"]);
            assert!(
                ["stdout", "stderr"]
                    .iter()
                    .any(|stream| output(&verified, stream).contains("conan package verified"))
            );
        }
        let bundle = workspace.almond(
            &format!("{case}-bundle"),
            &["package", "bundle", "--profile", profile, "--offline"],
        );
        let delivery = Path::new(bundle["release"].as_str().unwrap());
        assert_eq!(
            load_json(delivery.join("manifest.json"))["reference"],
            receipt["reference"]
        );
        assert_eq!(
            load_json(delivery.join("sbom.json"))["metadata"]["component"]["name"],
            name
        );
        assert!(delivery.join("packages.tgz").is_file());
        if backend == "bazel" {
            assert_eq!(
                fs::read(delivery.join("MODULE.bazel.lock")).unwrap(),
                fs::read(workspace.root.join("MODULE.bazel.lock")).unwrap()
            );
            assert!(delivery.join("runtime/ffi.dll").is_file());
        }
        let replay = workspace.root.join("replay-consumer");
        fs::create_dir(&replay).unwrap();
        fs::write(
            replay.join("conanfile.txt"),
            format!("[requires]\n{name}/0.1.0\n"),
        )
        .unwrap();
        let replay = workspace.almond(
            &format!("{case}-replay"),
            &[
                "package",
                "replay",
                "--profile",
                profile,
                "--consumer",
                "replay-consumer",
                "--offline",
            ],
        );
        assert_eq!(replay["verified"], true);
        assert_eq!(replay["reference"], receipt["reference"]);
        receipts.insert(
            case,
            json!({"create":receipt, "bundle":bundle, "replay":replay}),
        );
        workspace.save(&json!(receipts));
    }
}
