#![cfg(windows)]

use quick_xml::{Reader, XmlVersion, events::Event};
use serde_json::{Value, json};
use std::collections::BTreeSet;
use std::env;
use std::ffi::OsStr;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use walkdir::WalkDir;

#[path = "windows_qualification/release.rs"]
mod release;

struct Workspace {
    root: PathBuf,
    report: PathBuf,
    almond: PathBuf,
    conan: PathBuf,
    conan_home: PathBuf,
}

impl Workspace {
    fn new(fixture: &str) -> Self {
        let report = configured_path("ALMOND_QUALIFICATION_WORK");
        fs::create_dir_all(&report).unwrap();
        let fixtures = env::var_os("ALMOND_QUALIFICATION_FIXTURES")
            .map_or_else(|| report.clone(), PathBuf::from);
        fs::create_dir_all(&fixtures).unwrap();
        let run = tempfile::Builder::new()
            .prefix("q")
            .rand_bytes(4)
            .tempdir_in(&fixtures)
            .unwrap()
            .keep();
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join(fixture);
        let root = run.join("w");
        for entry in WalkDir::new(&source) {
            let entry = entry.unwrap();
            let path = root.join(entry.path().strip_prefix(&source).unwrap());
            if entry.file_type().is_dir() {
                fs::create_dir_all(path).unwrap();
            } else {
                fs::copy(entry.path(), path).unwrap();
            }
        }
        Self {
            root,
            report,
            almond: configured_path("ALMOND_QUALIFICATION_EXE")
                .canonicalize()
                .unwrap(),
            conan: configured_path("ALMOND_CONAN_PATH").canonicalize().unwrap(),
            conan_home: run.join("h"),
        }
    }

    fn command(&self, executable: &Path) -> Command {
        let mut command = Command::new(executable);
        command
            .current_dir(&self.root)
            .env("CONAN_HOME", &self.conan_home)
            .env("ALMOND_CONAN_PATH", &self.conan);
        command
    }

    fn almond(&self, label: &str, args: &[&str]) -> Value {
        let mut command = self.almond_command(args);
        serde_json::from_slice::<Value>(&self.run(label, &mut command)).unwrap()["result"].take()
    }

    fn almond_command(&self, args: &[&str]) -> Command {
        let mut command = self.command(&self.almond);
        command
            .args(["--format", "json", "--non-interactive", "--workspace"])
            .arg(&self.root)
            .args(args);
        command
    }

    fn capture(&self, label: &str, command: &mut Command) -> Output {
        let output = command
            .output()
            .unwrap_or_else(|error| panic!("{label}: {error}"));
        let stdout = self.report.join(format!("{label}.stdout.log"));
        let stderr = self.report.join(format!("{label}.stderr.log"));
        fs::write(&stdout, &output.stdout).unwrap();
        fs::write(&stderr, &output.stderr).unwrap();
        if let Ok(event) = serde_json::from_slice::<Value>(&output.stdout) {
            for stream in ["stdout", "stderr"] {
                if let Some(path) = event["artifacts"][stream].as_str() {
                    fs::copy(path, self.report.join(format!("{label}.tool.{stream}.log")))
                        .unwrap_or_else(|error| panic!("{label}: cannot retain {stream}: {error}"));
                }
            }
        }
        output
    }

    fn run(&self, label: &str, command: &mut Command) -> Vec<u8> {
        let output = self.capture(label, command);
        assert!(
            output.status.success(),
            "{label} failed with {}. See {}",
            output.status,
            self.report.display(),
        );
        output.stdout
    }

    fn rejected(&self, label: &str, command: &mut Command, diagnostic: &str) {
        let output = self.capture(label, command);
        assert_eq!(output.status.code(), Some(1), "{label}");
        let event: Value = serde_json::from_slice(&output.stdout).unwrap();
        assert_eq!(event["status"], "failed");
        let mut logs = event["diagnostic"].as_str().unwrap_or_default().to_owned();
        for key in ["stdout", "stderr"] {
            if let Some(path) = event["artifacts"][key].as_str() {
                logs.push_str(&fs::read_to_string(path).unwrap());
            }
        }
        assert!(
            logs.contains(diagnostic),
            "{label} lacked {diagnostic}: {logs}"
        );
    }

    fn save(&self, data: &Value) {
        fs::write(
            self.report.join("contract.json"),
            serde_json::to_vec_pretty(data).unwrap(),
        )
        .unwrap();
    }

    fn configure_native(&self, name: &str, backends: &[&str]) {
        let report = fs::read(configured_path("ALMOND_QUALIFICATION_SETUP")).unwrap();
        let settings: Value = serde_json::from_slice(&report).unwrap();
        let profile = &settings["profile"];
        let enabled = serde_json::to_string(backends)
            .unwrap()
            .replace(['[', ']'], "");
        let lua = format!(
            "workspace {name:?}\n    native()\n    backend {:?}\n    backends {{ {enabled} }}\n    defaultprofile \"q\"\n\nprofile \"q\"\n    compiler {}\n    cppstd({})\n    mode {}\n    runtime {}\n",
            backends[0],
            profile["compiler"],
            profile["cppstd"],
            profile["mode"],
            profile["runtime"]
        );
        fs::write(self.root.join("almond.lua"), lua).unwrap();
    }

    fn copy_input(&self, source: &str, destination: &str) {
        let path = self.root.join(destination);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::copy(Path::new(env!("CARGO_MANIFEST_DIR")).join(source), path).unwrap();
    }

    fn export_conan_integration(&self) {
        self.run(
            "export-conan-integration",
            self.command(&self.conan)
                .arg("export")
                .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("conan/almond-build"))
                .arg("--no-remote"),
        );
    }

    fn use_ninja_for_conan_cmake(&self) {
        self.run(
            "initialize-conan",
            self.command(&self.conan).args(["config", "home"]),
        );
        use std::io::Write as _;
        fs::OpenOptions::new()
            .append(true)
            .open(self.conan_home.join("global.conf"))
            .unwrap()
            .write_all(b"\ntools.cmake.cmaketoolchain:generator=Ninja\n")
            .unwrap();
    }

    fn copy_bazel_patches(&self) {
        for name in [
            "rules_cc-msvc-utf8.patch",
            "rules_cc-clang-cl-modules.patch",
        ] {
            self.copy_input(&format!("resources/bazel/patches/{name}"), name);
        }
    }

    fn configure_bazel_packages(&self, packages: &[&str]) {
        self.copy_bazel_patches();
        self.copy_input(
            "resources/templates/almond-conan.bzl.in",
            "almond-conan.bzl",
        );
        let mut rules = String::from(
            "load(\"//:almond-conan.bzl\", \"almond_package\")\n\ndef _implementation(_ctx):\n",
        );
        for package in packages {
            rules.push_str(&format!(
                "    almond_package(name = {package:?}, package_name = {package:?})\n"
            ));
        }
        rules.push_str("\nconan_extension = module_extension(implementation = _implementation)\n");
        fs::write(self.root.join("qualification-conan.bzl"), rules).unwrap();
        let path = self.root.join("MODULE.bazel");
        let module = fs::read_to_string(&path).unwrap();
        let (prefix, _) = module.split_once("conan = use_extension(").unwrap();
        let names = packages
            .iter()
            .map(|name| format!("{name:?}"))
            .collect::<Vec<_>>()
            .join(", ");
        fs::write(path, format!("{prefix}conan = use_extension(\"//:qualification-conan.bzl\", \"conan_extension\")\nuse_repo(conan, {names})\n")).unwrap();
    }
}

#[test]
#[ignore = "requires pinned Windows quality tools"]
fn quality_tools() {
    let workspace = Workspace::new("examples/testing");
    workspace.almond(
        "adopt",
        &["project", "adopt", "--backend", "xmake", "--scaffold-only"],
    );
    assert!(
        !workspace.almond("format", &["quality", "format"])["files"]
            .as_array()
            .unwrap()
            .is_empty()
    );
    let unformatted = workspace.root.join("src/unformatted.cppm");
    let contents = "export  module   almond.unformatted;\n";
    fs::write(&unformatted, contents).unwrap();
    workspace.rejected(
        "format-negative",
        &mut workspace.almond_command(&["quality", "format"]),
        "clang-format-violations",
    );
    assert_eq!(fs::read_to_string(&unformatted).unwrap(), contents);
    fs::remove_file(unformatted).unwrap();

    let lint = workspace.almond("lint", &["quality", "lint"]);
    assert_eq!(lint["checks"].as_array().unwrap().len(), 3);
    for (file, contents, diagnostic) in [
        (
            "conanfile.py",
            "unresolved_qualification_name()\n",
            "unresolved_qualification_name",
        ),
        ("xmake.lua", "local   invalid_style=1\n", "xmake.lua"),
        (
            "BUILD.bazel",
            "alias( name = \"invalid_style\", actual=\":projection_header\" )\n",
            "BUILD.bazel",
        ),
    ] {
        let path = workspace.root.join(file);
        let original = fs::read(&path).unwrap();
        fs::write(&path, contents).unwrap();
        workspace.rejected(
            &format!("lint-negative-{file}"),
            &mut workspace.almond_command(&["quality", "lint"]),
            diagnostic,
        );
        fs::write(path, original).unwrap();
    }

    let api = workspace.report.join("api");
    let mut docs = workspace.almond_command(&["quality", "docs"]);
    docs.env("ALMOND_DOXYGEN_OUTPUT", &api);
    workspace.run("doxygen", &mut docs);
    assert!(api.join("html/index.html").is_file());
    let xml = api.join("xml");
    let modules = fs::read_to_string(xml.join("index.xml")).unwrap();
    assert!(modules.contains("kind=\"module\"><name>almond.qualification.projection</name>"));
    let landing = fs::read_to_string(xml.join("indexpage.xml")).unwrap();
    for (file, symbol, anchor) in [
        (
            "namespacealmond_1_1qualification.xml",
            "project_segment",
            "almond_qualification_header_projection",
        ),
        (
            "module__almond_8qualification_8projection.xml",
            "module_projection",
            "almond_qualification_module_projection",
        ),
    ] {
        let document = fs::read_to_string(xml.join(file)).unwrap();
        let qualified = format!("<qualifiedname>almond::qualification::{symbol}</qualifiedname>");
        assert!(
            document.split("<memberdef").any(|member| {
                member.split("</memberdef>").next().is_some_and(|body| {
                    body.contains(&qualified)
                        && body.contains("<templateparamlist>")
                        && body.contains(anchor)
                })
            }),
            "{symbol} is not documented as a template"
        );
        assert!(landing.contains(&format!("{anchor}\" kindref=\"member\">{symbol}</ref>")));
    }
    let module_link = "almond_qualification_projection_module\" kindref=\"member\">almond.qualification.projection</ref>";
    assert!(landing.contains(module_link));

    let page = workspace.root.join("API.md");
    let malformed = fs::read_to_string(&page).unwrap().replace(
        "almond_qualification_module_projection",
        "almond_qualification_removed_projection",
    );
    fs::write(page, malformed).unwrap();
    docs.env("ALMOND_DOXYGEN_OUTPUT", workspace.report.join("broken-api"));
    workspace.rejected(
        "doxygen-negative",
        &mut docs,
        "almond_qualification_removed_projection",
    );
    workspace.save(&json!({"module":"almond.qualification.projection","landing_page":"api/html/index.html","negative_probes":"passed"}));
}

fn configured_path(name: &str) -> PathBuf {
    env::current_dir()
        .unwrap()
        .join(env::var_os(name).unwrap_or_else(|| panic!("set {name} for this qualification")))
}

#[test]
#[ignore = "requires pinned Windows build tools and the consumer Conan graph"]
fn cpp_tests() {
    let workspace = Workspace::new("examples/testing");
    workspace.configure_native("almond-qual-testing", &["xmake", "bazel"]);
    for rule in ["xmake/rules/test.lua", "bazel/rules/test.bzl"] {
        workspace.copy_input(rule, rule);
    }
    workspace.configure_bazel_packages(&["eigen", "gtest"]);
    fs::write(
        workspace.root.join(".bazelrc"),
        "build --experimental_cpp_modules\n",
    )
    .unwrap();
    let expected = BTreeSet::from([
        (
            "AxisProviderContract".to_owned(),
            "ReadsExternalAxisOnce".to_owned(),
        ),
        ("Differential".to_owned(), "MatchesEigen".to_owned()),
        ("Module".to_owned(), "ExportsProjectionTemplate".to_owned()),
        ("Projection".to_owned(), "ClampsToSegmentBounds".to_owned()),
        (
            "Regression".to_owned(),
            "ScalesBySquaredAxisLength".to_owned(),
        ),
    ]);
    let profile = workspace.almond("profile", &["project", "profile", "show", "q"]);
    if profile["compiler"] == "clang-cl" {
        workspace.use_ninja_for_conan_cmake();
    }
    let lock = workspace.root.join("conan.lock");
    let original_lock = fs::read(&lock).unwrap();
    for (backend, target, negative) in [
        ("xmake", "projection_tests", "invalid_dimension"),
        ("bazel", "//:projection_tests", "//:invalid_dimension"),
    ] {
        let report = workspace.report.join(format!("{backend}.xml"));
        let options = ["--backend", backend, "--profile", "q", "--target", target];
        let mut args = vec!["test", "run", "--build-missing"];
        args.extend(options);
        let mut command = workspace.almond_command(&args);
        command.env("GTEST_OUTPUT", format!("xml:{}", report.display()));
        workspace.run(&format!("test-{backend}"), &mut command);
        let (cases, failed) = junit(&report);
        assert_eq!(cases, expected);
        assert!(!failed);
        let mut command = workspace.almond_command(&[
            "build",
            "--backend",
            backend,
            "--profile",
            "q",
            "--target",
            negative,
        ]);
        workspace.rejected(
            &format!("compile-negative-{backend}"),
            &mut command,
            "invalid_dimension.cpp",
        );
        if profile["compiler"] == "clang-cl" {
            let database = workspace.almond(
                &format!("database-{backend}"),
                &[
                    "build",
                    "configure",
                    "--backend",
                    backend,
                    "--profile",
                    "q",
                    "--target",
                    target,
                    "--database",
                    &format!("compile_commands-{backend}.json"),
                ],
            );
            let entries = load_json(database["compilation_database"].as_str().unwrap().into());
            let portable_units: Vec<_> = entries
                .as_array()
                .unwrap()
                .iter()
                .filter(|entry| {
                    Path::new(entry["file"].as_str().unwrap()).file_name()
                        == Some(OsStr::new("constexpr_test.cpp"))
                })
                .collect();
            assert!(!portable_units.is_empty());
            let analysis = workspace.report.join(format!("tidy-{backend}"));
            fs::create_dir_all(&analysis).unwrap();
            let analysis_database = analysis.join("compile_commands.json");
            write_json(&analysis_database, &json!(portable_units));
            workspace.almond(
                &format!("analysis-{backend}"),
                &[
                    "quality",
                    "analyze",
                    "--database",
                    analysis_database.to_str().unwrap(),
                ],
            );
        }
    }
    assert_eq!(fs::read(lock).unwrap(), original_lock);
    if profile["compiler"] == "msvc" && profile["cppstd"] == 20 {
        let header = workspace
            .root
            .join("include/almond/qualification/projection.hpp");
        let original = fs::read_to_string(&header).unwrap();
        let broken = original.replace("numerator / squared_length", "numerator");
        assert_ne!(original, broken);
        fs::write(&header, broken).unwrap();
        workspace.almond(
            "rebuild-regression",
            &[
                "build",
                "rebuild",
                "--backend",
                "xmake",
                "--profile",
                "q",
                "--target",
                "projection_tests",
            ],
        );
        let report = workspace.report.join("regression.xml");
        let mut command = workspace.almond_command(&[
            "test",
            "run",
            "--backend",
            "xmake",
            "--profile",
            "q",
            "--target",
            "projection_tests",
            "--",
            "--gtest_filter=Regression.ScalesBySquaredAxisLength",
        ]);
        command.env("GTEST_OUTPUT", format!("xml:{}", report.display()));
        let result = workspace.capture("regression-negative", &mut command);
        fs::write(header, original).unwrap();
        assert_eq!(result.status.code(), Some(1));
        assert_eq!(
            junit(&report),
            (
                BTreeSet::from([(
                    "Regression".to_owned(),
                    "ScalesBySquaredAxisLength".to_owned()
                )]),
                true
            )
        );
    }
    workspace.save(&json!({"profile": profile, "cases": expected}));
}

fn junit(path: &Path) -> (BTreeSet<(String, String)>, bool) {
    let source = fs::read_to_string(path).unwrap();
    let mut reader = Reader::from_str(&source);
    let mut cases = BTreeSet::new();
    let mut failed = false;
    loop {
        match reader.read_event().unwrap() {
            Event::Start(node) | Event::Empty(node) if node.name().as_ref() == "testcase" => {
                let attribute = |name| {
                    node.try_get_attribute(name)
                        .unwrap()
                        .unwrap()
                        .normalized_value(XmlVersion::Implicit1_0)
                        .unwrap()
                        .into_owned()
                };
                cases.insert((attribute("classname"), attribute("name")));
            }
            Event::Start(node) | Event::Empty(node)
                if matches!(node.name().as_ref(), "failure" | "skipped") =>
            {
                failed = true
            }
            Event::Eof => return (cases, failed),
            _ => {}
        }
    }
}

#[test]
#[ignore = "requires pinned Xmake, Bazel and Google Benchmark"]
fn benchmark_smoke() {
    let workspace = Workspace::new("examples/benchmarking");
    workspace.configure_native("benchmark-smoke", &["xmake", "bazel"]);
    workspace.copy_input("xmake/rules/benchmark.lua", "xmake/rules/benchmark.lua");
    workspace.configure_bazel_packages(&["benchmark"]);
    let lock = workspace.root.join("conan.lock");
    let original_lock = fs::read(&lock).unwrap();
    let mut reports = serde_json::Map::new();
    for (backend, target) in [
        ("xmake", "operation_benchmarks"),
        ("bazel", "//:operation_benchmarks"),
    ] {
        let report = workspace.report.join(format!("{backend}.json"));
        let result = workspace.almond(
            &format!("benchmark-{backend}"),
            &[
                "perf",
                "bench",
                "run",
                "--backend",
                backend,
                "--profile",
                "q",
                "--target",
                target,
                "--build-missing",
                "--",
                "--benchmark_min_time=0.01s",
                "--benchmark_min_warmup_time=0.01",
                "--benchmark_repetitions=1",
                "--benchmark_out_format=json",
                &format!("--benchmark_out={}", report.display()),
            ],
        );
        let measurements: Value = serde_json::from_slice(&fs::read(&report).unwrap()).unwrap();
        let names = measurements["benchmarks"]
            .as_array()
            .unwrap()
            .iter()
            .map(|case| case["name"].as_str().unwrap())
            .collect::<Vec<_>>();
        for size in ["64", "512", "4096"] {
            assert!(
                names.iter().any(|name| name
                    .split('/')
                    .any(|entry| entry.strip_prefix("size:") == Some(size))),
                "{backend} did not measure {size}"
            );
        }
        reports.insert(backend.into(), json!({"file": report, "operation": result}));
    }
    assert_eq!(fs::read(lock).unwrap(), original_lock);
    workspace.save(&json!({"backend_reports": reports}));
}

#[test]
#[ignore = "requires pinned Xmake and the selected Conan testing framework"]
fn optional_framework() {
    let workspace = Workspace::new("examples/optional");
    workspace.configure_native("optional-framework", &["xmake"]);
    let framework = env::var("ALMOND_QUALIFICATION_FRAMEWORK").unwrap();
    let recipe = workspace.root.join("conanfile.py");
    if framework == "snitch" {
        workspace.use_ninja_for_conan_cmake();
    }
    let reporter = match framework.as_str() {
        "base" => None,
        "catch2" => Some("junit"),
        "snitch" => Some("xml"),
        _ => panic!("unknown optional framework: {framework}"),
    };
    let mut args = vec![
        "test",
        "run",
        "--profile",
        "q",
        "--target",
        "optional_probe",
        "--build-missing",
    ];
    let report = workspace.report.join(format!("{framework}.xml"));
    let report_path = report.to_str().unwrap();
    if let Some(reporter) = reporter {
        let source = fs::read_to_string(&recipe).unwrap();
        assert!(source.contains("\"probe\": \"base\""));
        fs::write(
            recipe,
            source.replace(
                "\"probe\": \"base\"",
                &format!("\"probe\": \"{framework}\""),
            ),
        )
        .unwrap();
        args.extend(["--", "--reporter", reporter, "-o", report_path]);
    }
    let run = workspace.almond("test-framework", &args);
    let graph = workspace.almond("dependency-graph", &["deps", "list", "--profile", "q"]);
    let dependencies = serde_json::to_string(&graph).unwrap();
    for package in ["catch2", "snitch"] {
        assert_eq!(
            dependencies.contains(&format!("{package}/")),
            framework == package
        );
    }
    if reporter.is_some() {
        let xml = fs::read_to_string(&report).unwrap();
        let mut reader = Reader::from_str(&xml);
        let mut found = false;
        loop {
            match reader.read_event().unwrap() {
                Event::Start(node) | Event::Empty(node)
                    if matches!(node.name().as_ref(), "testcase" | "TestCase") =>
                {
                    if let Some(name) = node.try_get_attribute("name").unwrap() {
                        found |= name.normalized_value(XmlVersion::Implicit1_0).unwrap()
                            == "square qualification";
                    }
                }
                Event::Eof => break,
                _ => {}
            }
        }
        assert!(
            found,
            "the report omitted the expected optional framework test"
        );
    }
    workspace.save(
        &json!({"framework": framework, "run": run, "dependencies": graph, "reporter": reporter}),
    );
}

#[test]
#[ignore = "requires pinned Windows toolchains and LLVM instrumentation runtimes"]
fn instrumentation() {
    let workspace = Workspace::new("examples/instrumentation/consumer");
    workspace.configure_native("instrumentation-qualification", &["xmake", "bazel"]);
    workspace.configure_bazel_packages(&["almond-qual-diagnostics", "almond-qual-external"]);
    workspace.export_conan_integration();
    for package in ["external", "library"] {
        workspace.run(
            &format!("export-{package}"),
            workspace
                .command(&workspace.conan)
                .arg("export")
                .arg(
                    Path::new(env!("CARGO_MANIFEST_DIR"))
                        .join("examples/instrumentation")
                        .join(package),
                )
                .arg("--no-remote"),
        );
    }
    workspace.run(
        "conan-disable-remote",
        workspace
            .command(&workspace.conan)
            .args(["remote", "disable", "conancenter"]),
    );
    let kind = env::var("ALMOND_QUALIFICATION_INSTRUMENTATION").unwrap();
    assert!(matches!(
        kind.as_str(),
        "asan" | "ubsan" | "asan-ubsan" | "coverage"
    ));
    let package = "almond-qual-diagnostics";
    let mut reports = serde_json::Map::new();
    for (backend, target) in [("xmake", "diagnostics"), ("bazel", "//:diagnostics")] {
        let options = [
            "--backend",
            backend,
            "--profile",
            "q",
            "--target",
            target,
            "--build-missing",
        ];
        let mut baseline_args = vec!["build"];
        baseline_args.extend(options);
        let baseline = workspace.almond(&format!("baseline-{backend}"), &baseline_args);
        let normal_graph = read_conan_graph(&baseline);
        let normal = graph_node(&normal_graph, package);
        let external = graph_node(&normal_graph, "almond-qual-external");
        let mut args = if kind == "coverage" {
            vec!["test", "coverage", "build"]
        } else {
            vec!["test", "sanitize", "--kind", kind.as_str()]
        };
        args.extend(["--instrument-package", package]);
        args.extend(options);
        let build = if kind == "coverage" {
            workspace.almond(&format!("coverage-build-{backend}"), &args)
        } else {
            let mut positive = args.clone();
            positive.extend(["--", "left"]);
            let mut result = workspace.almond(&format!("sanitized-{backend}"), &positive);
            assert_eq!(result["results"].as_array().unwrap().len(), 1);
            for (probe, diagnostic) in [
                ("asan", "ERROR: AddressSanitizer: use-after-poison"),
                ("ubsan", "runtime error: signed integer overflow"),
            ] {
                if kind.contains(probe) {
                    let mut negative = args.clone();
                    negative.extend(["--", probe]);
                    let mut command = workspace.almond_command(&negative);
                    command
                        .env("ASAN_OPTIONS", "symbolize=1:abort_on_error=0")
                        .env("ASAN_VCASAN_DEBUGGING", "0")
                        .env("UBSAN_OPTIONS", "print_stacktrace=1:report_error_type=1");
                    workspace.rejected(
                        &format!("{probe}-negative-{backend}"),
                        &mut command,
                        diagnostic,
                    );
                }
            }
            result["results"][0].take()
        };
        let graph = read_conan_graph(&build);
        let instrumented = graph_node(&graph, package);
        let unchanged = graph_node(&graph, "almond-qual-external");
        assert_eq!(
            instrumented["info"]["conf"]["user.almond:instrumentation"],
            kind
        );
        assert_ne!(instrumented["package_id"], normal["package_id"]);
        assert_eq!(unchanged["package_id"], external["package_id"]);
        assert_eq!(unchanged["prev"], external["prev"]);
        assert!(unchanged["info"]["conf"]["user.almond:instrumentation"].is_null());
        let coverage = (kind == "coverage").then(|| {
            verify_source_coverage(
                &workspace,
                backend,
                build["coverage_binary"].as_str().unwrap(),
            )
        });
        reports.insert(
            backend.into(),
            json!({"normal_graph": normal_graph, "instrumented_graph":graph,"coverage":coverage}),
        );
    }
    workspace.save(&json!({"instrumentation":kind, "reports":reports}));
}

fn read_conan_graph(report: &Value) -> Value {
    serde_json::from_slice(&fs::read(report["conan"]["graph"].as_str().unwrap()).unwrap()).unwrap()
}

fn graph_node<'a>(graph: &'a Value, package: &str) -> &'a Value {
    graph["graph"]["nodes"]
        .as_object()
        .unwrap()
        .values()
        .find(|row| {
            row["context"] == "host"
                && row["ref"]
                    .as_str()
                    .is_some_and(|reference| reference.split('/').next() == Some(package))
        })
        .unwrap_or_else(|| panic!("missing Conan host package {package}"))
}

#[test]
#[ignore = "requires pinned Windows build tools and isolated Conan package caches"]
fn package_cell() {
    let phase = env::var("ALMOND_QUALIFICATION_PACKAGE_PHASE").unwrap();
    let consumer = Workspace::new("examples/consumer");
    consumer.configure_native("almond-qual-consumer", &["xmake"]);
    consumer.export_conan_integration();
    let original_lock = fs::read(consumer.root.join("conan.lock")).unwrap();
    let mut private = Workspace::new("examples/private");
    let mut native = Workspace::new("examples/native");
    private.conan_home = consumer.conan_home.clone();
    native.conan_home = consumer.conan_home.clone();
    let producers = [
        ("almond-qual-private", &private),
        ("almond-qual-native", &native),
    ];
    for (name, producer) in producers {
        producer.configure_native(name, &["xmake"]);
        consumer.run(
            &format!("export-{name}"),
            consumer
                .command(&consumer.conan)
                .arg("export")
                .arg(&producer.root)
                .arg("--no-remote"),
        );
    }

    match phase.as_str() {
        "probe" => {
            let graph = package_graph(&consumer, "graph-probe");
            let packages = package_ids(&graph);
            assert_eq!(packages.len(), 2);
            let missing = missing_packages(&graph);
            if !missing.is_empty() {
                let mut probe = consumer.almond_command(&[
                    "build",
                    "configure",
                    "--profile",
                    "q",
                    "--offline",
                    "--no-build-missing",
                ]);
                consumer.rejected("missing-install", &mut probe, "Missing binary");
            }
            write_json(
                &consumer.report.join("availability.json"),
                &json!({"packages": packages, "missing": missing, "lock": original_lock}),
            );
        }
        "build-approved" => {
            let input = configured_path("ALMOND_QUALIFICATION_PACKAGE_INPUT");
            let audited = load_json(input.join("availability.json"));
            let graph = package_graph(&consumer, "graph-before-build");
            let approved = missing_packages(&graph);
            assert!(approved.iter().all(|package| matches!(
                package.as_str(),
                "almond-qual-private" | "almond-qual-native"
            )));
            assert_eq!(audited["packages"], json!(package_ids(&graph)));
            assert_eq!(audited["missing"], json!(approved));
            assert_eq!(audited["lock"], json!(original_lock));
            for (name, producer) in producers {
                if approved.contains(name) {
                    producer.almond(
                        &format!("create-{name}"),
                        &["package", "create", "--profile", "q", "--offline"],
                    );
                }
            }
            let resolved = package_graph(&consumer, "graph-built");
            assert!(missing_packages(&resolved).is_empty());
            assert_eq!(package_ids(&resolved), package_ids(&graph));
            let archive = consumer.report.join("packages.tgz");
            consumer.almond(
                "cache-export",
                &[
                    "package",
                    "cache",
                    "export",
                    archive.to_str().unwrap(),
                    "--reference",
                    "*#*:*#*",
                ],
            );
            write_json(
                &consumer.report.join("binaries.json"),
                &json!({"packages":package_identities(&resolved), "lock": original_lock}),
            );
        }
        "packaged" => {
            let input = configured_path("ALMOND_QUALIFICATION_PACKAGE_INPUT");
            let expected = load_json(input.join("binaries.json"));
            assert_eq!(expected["lock"], json!(original_lock));
            let release = input.join("packages.tgz");
            let bazel = Workspace::new("examples/bazel-consumer");
            bazel.configure_native("almond-qual-bazel-consumer", &["bazel"]);
            fs::write(bazel.root.join("conan.lock"), &original_lock).unwrap();
            bazel.configure_bazel_packages(&["almond-qual-native", "almond-qual-private"]);
            fs::write(
                bazel.root.join(".bazelrc"),
                "build --experimental_cpp_modules\n",
            )
            .unwrap();
            for (backend, workspace, target) in [
                ("xmake", &consumer, "almond_qual_consumer"),
                ("bazel", &bazel, "//:module_consumer"),
            ] {
                workspace.almond(
                    &format!("import-{backend}"),
                    &["package", "cache", "import", release.to_str().unwrap()],
                );
                workspace.run(
                    &format!("disable-remote-{backend}"),
                    workspace
                        .command(&workspace.conan)
                        .args(["remote", "disable", "conancenter"]),
                );
                let graph = package_graph(workspace, &format!("graph-{backend}"));
                assert!(missing_packages(&graph).is_empty());
                assert_eq!(expected["packages"], json!(package_identities(&graph)));
                workspace.almond(
                    &format!("run-{backend}"),
                    &[
                        "build",
                        "run",
                        "--profile",
                        "q",
                        "--target",
                        target,
                        "--no-build-missing",
                    ],
                );
                let solution = workspace.almond(
                    &format!("solution-{backend}"),
                    &[
                        "ide",
                        "generate",
                        "visual-studio",
                        "--profile",
                        "q",
                        "--no-build-missing",
                    ],
                );
                let msbuild = configured_path("ALMOND_QUALIFICATION_MSBUILD");
                workspace.run(
                    &format!("msbuild-{backend}"),
                    workspace.command(&msbuild).args([
                        solution["solution"].as_str().unwrap(),
                        "-nologo",
                        "-target:Build",
                        "-p:Configuration=q",
                        "-p:Platform=x64",
                    ]),
                );
                assert_eq!(
                    fs::read(workspace.root.join("conan.lock")).unwrap(),
                    original_lock
                );
            }
        }
        _ => panic!("unknown package qualification phase {phase}"),
    }
    assert_eq!(
        fs::read(consumer.root.join("conan.lock")).unwrap(),
        original_lock
    );
    consumer.save(&json!({"phase":phase}));
}

#[test]
#[ignore = "requires pinned Xmake, Git and the Debug Conan package archive"]
fn editable_consumers() {
    let parent = Workspace::new("examples/consumer");
    parent.configure_native("editable-consumer", &["xmake"]);
    use std::io::Write as _;
    fs::OpenOptions::new()
        .append(true)
        .open(parent.root.join("almond.lua"))
        .unwrap()
        .write_all(b"\nprofile \"release\"\n    compiler \"msvc\"\n")
        .unwrap();
    fs::write(parent.root.join(".gitignore"), "/build/\n.xmake/\n").unwrap();
    git(
        &parent,
        "init-consumer",
        &parent.root,
        &["init", "-b", "main"],
    );
    let mut mapping = serde_json::Map::new();
    for (name, reference) in [
        ("private", "almond-qual-private/0.1"),
        ("native", "almond-qual-native/0.1"),
    ] {
        let producer = Workspace::new(&format!("examples/{name}"));
        git(
            &parent,
            &format!("init-{name}"),
            &producer.root,
            &["init", "-b", "main"],
        );
        git(
            &parent,
            &format!("add-{name}"),
            &producer.root,
            &["add", "."],
        );
        git(
            &parent,
            &format!("commit-{name}"),
            &producer.root,
            &["commit", "-m", "Qualification recipe"],
        );
        let path = format!("vendor/{name}");
        git(
            &parent,
            &format!("submodule-{name}"),
            &parent.root,
            &["submodule", "add", producer.root.to_str().unwrap(), &path],
        );
        mapping.insert(reference.into(), json!(path));
    }
    write_json(&parent.root.join("almond-editables.json"), &json!(mapping));
    git(&parent, "add-consumer", &parent.root, &["add", "."]);
    git(
        &parent,
        "commit-consumer",
        &parent.root,
        &["commit", "-m", "Qualification consumer"],
    );

    let archive = configured_path("ALMOND_QUALIFICATION_PACKAGE_INPUT").join("packages.tgz");
    let clone = |name| -> Workspace {
        let root = parent.root.parent().unwrap().join(name);
        git(
            &parent,
            &format!("clone-{name}"),
            &parent.root,
            &[
                "clone",
                "--recurse-submodules",
                parent.root.to_str().unwrap(),
                root.to_str().unwrap(),
            ],
        );
        let workspace = Workspace {
            root,
            report: parent.report.clone(),
            almond: parent.almond.clone(),
            conan: parent.conan.clone(),
            conan_home: parent.conan_home.with_file_name(format!("conan-{name}")),
        };
        workspace.almond(
            &format!("cache-import-{name}"),
            &["package", "cache", "import", archive.to_str().unwrap()],
        );
        workspace
    };
    let one = clone("one");
    let two = clone("two");
    let lock = fs::read(one.root.join("conan.lock")).unwrap();
    let before = package_graph(&one, "packaged-before");
    assert!(missing_packages(&before).is_empty());
    for (name, workspace) in [("one", &one), ("two", &two)] {
        let args = ["deps", "editable", "enable", "--offline"];
        let enabled = workspace.almond(&format!("enable-{name}"), &args);
        assert_eq!(enabled["editables"].as_array().unwrap().len(), 2);
        assert!(
            enabled["editables"]
                .as_array()
                .unwrap()
                .iter()
                .all(|row| row["registered"] == true)
        );
        verify_editable_graph(workspace, &format!("editable-graph-{name}"));
    }
    let release = editable_build(&one, "release", "editable-release", false);
    let mut unbuilt = one.almond_command(&[
        "build",
        "run",
        "--profile",
        "q",
        "--target",
        "almond_qual_consumer",
        "--offline",
        "--no-build-missing",
    ]);
    one.rejected(
        "editable-unbuilt-debug",
        &mut unbuilt,
        "almond_qual_core.lib",
    );
    let debug = editable_build(&one, "q", "editable-debug", false);
    assert!(
        editable_archives(&release)
            .iter()
            .all(|path| !editable_archives(&debug).contains(path))
    );

    let source = one.root.join("vendor/private/src/detail.cpp");
    let text = fs::read_to_string(&source).unwrap();
    let changed = text.replace("return 40;", "return 41;");
    assert_ne!(text, changed);
    std::thread::sleep(std::time::Duration::from_millis(1100));
    fs::write(&source, changed).unwrap();
    editable_build(&one, "q", "editable-changed", true);
    fs::write(source, text).unwrap();
    one.almond(
        "editable-disable",
        &["deps", "editable", "disable", "--offline"],
    );
    let restored = package_graph(&one, "packaged-restored");
    assert_eq!(package_identities(&restored), package_identities(&before));
    verify_editable_graph(&two, "second-clone-still-editable");
    assert_eq!(fs::read(one.root.join("conan.lock")).unwrap(), lock);
    one.save(&json!({"debug":debug,"release":release,"restored":package_identities(&restored)}));
}

fn git(workspace: &Workspace, label: &str, path: &Path, args: &[&str]) {
    workspace.run(
        label,
        Command::new("git")
            .current_dir(path)
            .args([
                "-c",
                "user.name=Almond Qualification",
                "-c",
                "user.email=qualification@example.invalid",
            ])
            .args(["-c", "protocol.file.allow=always"])
            .args(args),
    );
}

fn verify_editable_graph(workspace: &Workspace, label: &str) {
    let graph = package_graph(workspace, label);
    for name in ["private", "native"] {
        let package = graph_node(&graph, &format!("almond-qual-{name}"));
        assert_eq!(package["binary"], "Editable");
        let recipe = Path::new(package["recipe_folder"].as_str().unwrap())
            .canonicalize()
            .unwrap();
        assert_eq!(
            recipe,
            workspace
                .root
                .join("vendor")
                .join(name)
                .canonicalize()
                .unwrap()
        );
    }
}

fn editable_build(workspace: &Workspace, profile: &str, label: &str, changed: bool) -> Value {
    let mut args = vec![
        "build",
        "run",
        "--profile",
        profile,
        "--target",
        "almond_qual_consumer",
        "--offline",
        "--build-editable",
    ];
    if changed {
        args.extend(["--", "changed"]);
    }
    workspace.almond(label, &args)
}

fn editable_archives(report: &Value) -> Vec<PathBuf> {
    let metadata = Path::new(report["conan"]["metadata"].as_str().unwrap());
    let report = load_json(metadata.join("almond-deps.json"));
    let packages = &report["components"]["almond-qual-native::core"];
    let archives = packages["archives"]
        .as_array()
        .unwrap()
        .iter()
        .map(|path| PathBuf::from(path.as_str().unwrap()))
        .collect::<Vec<_>>();
    assert_eq!(archives.len(), 2);
    assert!(archives.iter().all(|path| path.is_file()));
    archives
}

fn write_json(path: &Path, value: &Value) {
    fs::write(path, serde_json::to_vec_pretty(value).unwrap()).unwrap();
}

fn load_json(path: PathBuf) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

fn package_graph(workspace: &Workspace, label: &str) -> Value {
    let reply = workspace.almond(label, &["deps", "list", "--profile", "q", "--offline"]);
    let graph = load_json(PathBuf::from(reply["graph"].as_str().unwrap()));
    write_json(&workspace.report.join(format!("{label}.json")), &graph);
    graph
}

fn host_nodes(graph: &Value) -> impl Iterator<Item = &Value> {
    graph["graph"]["nodes"]
        .as_object()
        .unwrap()
        .values()
        .filter(|node| {
            node["context"] == "host"
                && node["ref"]
                    .as_str()
                    .is_some_and(|reference| reference.starts_with("almond-qual-"))
        })
}

fn package_ids(graph: &Value) -> std::collections::BTreeMap<String, Value> {
    host_nodes(graph)
        .map(|node| {
            (
                node["ref"].as_str().unwrap().to_owned(),
                node["package_id"].clone(),
            )
        })
        .collect()
}

fn package_identities(graph: &Value) -> std::collections::BTreeMap<String, Value> {
    host_nodes(graph)
        .map(|node| {
            assert!(node["prev"].is_string());
            (
                node["ref"].as_str().unwrap().to_owned(),
                json!([node["package_id"], node["prev"]]),
            )
        })
        .collect()
}

fn missing_packages(graph: &Value) -> BTreeSet<String> {
    host_nodes(graph)
        .filter_map(|node| match node["binary"].as_str() {
            Some("Missing") => Some(
                node["ref"]
                    .as_str()
                    .unwrap()
                    .split('/')
                    .next()
                    .unwrap()
                    .to_owned(),
            ),
            Some("Cache") => None,
            kind => panic!("unexpected binary status {kind:?} for {}", node["ref"]),
        })
        .collect()
}

fn verify_source_coverage(workspace: &Workspace, backend: &str, binary: &str) -> Value {
    let mut manifests = Vec::new();
    for branch in ["left", "right"] {
        let directory = workspace.report.join(format!("{backend}-{branch}"));
        let collected = workspace.almond(
            &format!("collect-{backend}-{branch}"),
            &[
                "test",
                "coverage",
                "run",
                "--binary",
                binary,
                "--profile",
                "q",
                "--output",
                directory.to_str().unwrap(),
                "--",
                branch,
            ],
        );
        manifests.push(collected["manifest"].as_str().unwrap().to_owned());
    }
    let directory = workspace.report.join(format!("{backend}-coverage"));
    let args = [
        "test",
        "coverage",
        "report",
        "--binary",
        binary,
        "--profile",
        &manifests[0],
        "--profile",
        &manifests[1],
        "--output",
        directory.to_str().unwrap(),
        "--exclude",
        r"(^|[/\\])external[/\\]coefficient\.hpp$",
    ];
    let exported = workspace.almond(&format!("coverage-report-{backend}"), &args);
    let report: Value =
        serde_json::from_slice(&fs::read(exported["coverage"].as_str().unwrap()).unwrap()).unwrap();
    let files = report["data"][0]["files"].as_array().unwrap();
    let source = files
        .iter()
        .find(|file| {
            file["filename"]
                .as_str()
                .is_some_and(|s| s.ends_with("diagnostic_probe.cpp"))
        })
        .unwrap();
    assert!(source["branches"].as_array().unwrap().iter().any(|branch| {
        branch[4].as_u64().unwrap_or(0) > 0 && branch[5].as_u64().unwrap_or(0) > 0
    }));
    assert!(!files.iter().any(|file| {
        file["filename"]
            .as_str()
            .is_some_and(|s| s.ends_with("coefficient.hpp"))
    }));
    let expected = serde_json::from_slice::<Value>(&fs::read(&manifests[0]).unwrap()).unwrap();
    assert_eq!(report["almond"]["binary_sha256"], expected["binary_sha256"]);
    let other = workspace.report.join(format!("{backend}-different.exe"));
    let mut bytes = fs::read(binary).unwrap();
    bytes.push(0);
    fs::write(&other, bytes).unwrap();
    let mut wrong = workspace.almond_command(&[
        "test",
        "coverage",
        "report",
        "--binary",
        other.to_str().unwrap(),
        "--profile",
        &manifests[0],
    ]);
    workspace.rejected(
        &format!("coverage-wrong-binary-{backend}"),
        &mut wrong,
        "coverage inputs do not match",
    );
    exported
}

#[test]
#[ignore = "requires pinned Windows build tools, MSBuild and Conan"]
fn managed_bazel() {
    let workspace = Workspace::new("examples/managed-almond-math");
    let msbuild = configured_path("ALMOND_QUALIFICATION_MSBUILD");
    workspace.run(
        "conan-export",
        workspace
            .command(&workspace.conan)
            .args(["export", "provider", "--no-remote"]),
    );
    workspace.run(
        "conan-disable-remote",
        workspace
            .command(&workspace.conan)
            .args(["remote", "disable", "conancenter"]),
    );

    let mut profiles = serde_json::Map::new();
    for (profile, target) in [("debug", "cpp-probe"), ("release-shared-ffi", "c-probe")] {
        let built = workspace.almond(
            &format!("build-{profile}"),
            &[
                "build",
                "--backend",
                "bazel",
                "--profile",
                profile,
                "--target",
                target,
                "--build-missing",
            ],
        );
        let ran = workspace.almond(
            &format!("run-{profile}"),
            &[
                "build",
                "run",
                "--backend",
                "bazel",
                "--profile",
                profile,
                "--target",
                target,
            ],
        );
        profiles.insert(profile.into(), json!({ "build": built, "run": ran }));
    }
    let lock = workspace.root.join("conan.lock");
    let locked = fs::read(&lock).unwrap();
    let bzlmod = workspace.root.join("MODULE.bazel.lock");
    let locked_modules = fs::read(&bzlmod).unwrap();
    let prepared = workspace.almond(
        "check-generated",
        &[
            "project",
            "generate",
            "--backend",
            "bazel",
            "--profile",
            "debug",
            "--check",
        ],
    );
    assert_eq!(prepared["ready"], true);
    let configured = workspace.almond(
        "database",
        &[
            "build",
            "configure",
            "--backend",
            "bazel",
            "--profile",
            "release-shared-ffi",
            "--target",
            "//consumers:c-probe",
            "--database",
            "IDE/compile_commands.json",
        ],
    );
    assert_eq!(
        configured["resolved_bazel_targets"][0]["label"],
        "//consumers:c-probe"
    );
    let database = fs::read(configured["compilation_database"].as_str().unwrap()).unwrap();
    let compile_commands: Vec<Value> = serde_json::from_slice(&database).unwrap();
    assert!(compile_commands.len() >= 3);

    let mut solutions = serde_json::Map::new();
    for format in ["sln", "slnx"] {
        let arguments = [
            "ide",
            "generate",
            "visual-studio",
            "--backend",
            "bazel",
            "--solution-format",
            format,
            "--profile",
            "release-shared-ffi",
            "--target-query",
            "name=c-probe",
        ];
        let solution = workspace.almond(&format!("solution-{format}"), &arguments);
        assert_eq!(solution["selected_targets"], json!(["c-probe"]));
        assert!(solution["project_files"]["math"].as_str().is_some());
        let repeated = workspace.almond(&format!("solution-{format}-unchanged"), &arguments);
        assert_eq!(repeated["cache"], "inputs-match");
        assert_eq!(repeated["changed_outputs"], 0);
        let path = solution["solution"].as_str().unwrap();
        assert!(Path::new(path).is_file());
        for action in ["Build", "Rebuild", "Clean"] {
            let mut command = workspace.command(&msbuild);
            command
                .args([path, "-nologo", &format!("-target:{action}")])
                .args(["-p:Configuration=release-shared-ffi", "-p:Platform=x64"])
                .env_remove("CONAN_HOME")
                .env_remove("ALMOND_CONAN_PATH")
                .env_remove("ALMOND_XMAKE_PATH")
                .env_remove("ALMOND_CLANG_CL_PATH")
                .env_remove("ALMOND_VS_ROOT")
                .env(
                    "PATH",
                    configured_path("SystemRoot").join(OsStr::new("System32")),
                );
            workspace.run(&format!("msbuild-{format}-{action}"), &mut command);
        }
        solutions.insert(format.into(), solution);
    }
    assert_eq!(fs::read(lock).unwrap(), locked);
    assert_eq!(fs::read(bzlmod).unwrap(), locked_modules);
    workspace
        .save(&json!({ "profiles": profiles, "solutions": solutions, "database": configured }));
}
