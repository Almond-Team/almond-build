use serde_json::Value;
use std::fs;
use std::path::Path;
use std::process::{Command, Output};

const MANAGED: &str = include_str!("qualification/fixtures/cli-migration/managed/almond.lua");
const NATIVE: &str = include_str!("qualification/fixtures/cli-migration/native/almond.lua");

fn almond(root: &Path) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_almond"));
    command
        .current_dir(root)
        .env_remove("ALMOND_FIXTURE_VERSION");
    command
}

fn call(root: &Path, args: &[&str]) -> Output {
    almond(root).args(args).output().unwrap()
}

fn report(output: Output) -> Value {
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

#[test]
fn lua_check_parses_lua54_without_executing_project_code() {
    let temp = tempfile::tempdir().unwrap();
    let manifest = temp.path().join("almond.lua");
    let source = "local answer <const> = 42\nerror('must not execute')\n";
    fs::write(&manifest, source).unwrap();
    let checked = report(call(temp.path(), &["project", "check-lua"]));
    assert_eq!(checked["lua"], "5.4");
    assert_eq!(fs::read_to_string(&manifest).unwrap(), source);

    fs::write(&manifest, "-- Lua file\nlocal answer = )\n").unwrap();
    let invalid = call(temp.path(), &["--format", "json", "project", "check-lua"]);
    assert!(!invalid.status.success());
    let event: Value = serde_json::from_slice(&invalid.stdout).unwrap();
    assert!(
        event["diagnostic"]
            .as_str()
            .unwrap()
            .contains("almond.lua:2:")
    );
}

#[test]
fn tools_luals_installs_editor_files_from_a_nested_directory() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let nested = root.join("nested");
    fs::create_dir(&nested).unwrap();
    fs::write(root.join("almond.lua"), "not valid Lua )").unwrap();

    let installed = report(call(&nested, &["tools", "luals"]));
    assert_eq!(installed["changed_outputs"], 2);
    let config_bytes = fs::read(root.join(".luarc.json")).unwrap();
    let config: Value = serde_json::from_slice(&config_bytes).unwrap();
    assert_eq!(config["runtime.version"], "Lua 5.4");
    assert_eq!(config["workspace.library"][0], ".almond/luals");
    assert!(config.get("runtime.builtin").is_none());
    let definitions = fs::read_to_string(root.join(".almond/luals/almond-build.lua")).unwrap();
    assert!(definitions.starts_with("---@meta"));
    assert!(definitions.contains("function package(settings)"));

    let repeated = report(call(root, &["tool", "luals"]));
    assert_eq!(repeated["changed_outputs"], 0);
    assert_eq!(fs::read(root.join(".luarc.json")).unwrap(), config_bytes);
}

#[test]
fn tools_luals_merges_jsonc_and_preserves_project_edits() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    fs::write(root.join("almond.lua"), MANAGED).unwrap();
    let config = root.join(".luarc.jsonc");
    let original = r#"{
  // Keep the project settings.
  "Lua": {
    "runtime.version": "Lua 5.4",
    "workspace": {
      "library": [
        "vendor/lua", // Existing definitions.
      ],
    },
  },
  "hint.enable": false,
}
"#;
    fs::write(&config, original).unwrap();
    let installed = report(call(root, &["tools", "luals"]));
    assert_eq!(installed["changed_outputs"], 2);
    assert!(!root.join(".luarc.json").is_file());
    let updated = fs::read_to_string(&config).unwrap();
    assert!(updated.contains("// Keep the project settings."));
    assert!(updated.contains("\"vendor/lua\", // Existing definitions."));
    assert!(updated.contains("\"hint.enable\": false"));
    assert_eq!(updated.matches("\"runtime.version\"").count(), 1);
    assert_eq!(updated.matches("\".almond/luals\"").count(), 1);
    assert_eq!(
        report(call(root, &["tools", "luals"]))["changed_outputs"],
        0
    );

    let definitions = root.join(".almond/luals/almond-build.lua");
    fs::write(&definitions, "-- locally edited\n").unwrap();
    fs::write(&config, original).unwrap();
    let collision = call(root, &["tools", "luals"]);
    assert!(!collision.status.success());
    assert!(String::from_utf8_lossy(&collision.stderr).contains("unowned changes"));
    assert_eq!(fs::read_to_string(&config).unwrap(), original);
    assert_eq!(
        fs::read_to_string(definitions).unwrap(),
        "-- locally edited\n"
    );
}

#[test]
fn tools_luals_rejects_invalid_existing_config_before_installing() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    fs::write(root.join("almond.lua"), MANAGED).unwrap();
    let config = root.join(".luarc.json");
    for invalid in [
        r#"{"workspace.library": }"#,
        r#"{"workspace.library": "wrong"}"#,
    ] {
        fs::write(&config, invalid).unwrap();
        let output = call(root, &["tools", "luals"]);
        assert!(!output.status.success());
        assert!(String::from_utf8_lossy(&output.stderr).contains(".luarc.json"));
        assert_eq!(fs::read_to_string(&config).unwrap(), invalid);
        assert!(!root.join(".almond/luals/almond-build.lua").exists());
    }
}

#[test]
fn human_errors_keep_paths_and_machine_errors_keep_events() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("almond.lua");
    fs::write(&path, "workspace \"demo\"\ninvalid = )\n").unwrap();
    let human = call(
        temp.path(),
        &["ide", "refresh", "--format", "human", "--color", "never"],
    );
    let text = String::from_utf8(human.stderr).unwrap();
    assert_eq!(human.status.code(), Some(1));
    assert!(
        human.stdout.is_empty()
            && text.contains("ide.refresh")
            && text.contains("almond.lua:2:")
            && !text.contains('\x1b'),
        "{text}"
    );
    fs::write(&path,"workspace \"demo\"\n backend \"xmake\"\n defaultprofile \"debug\"\nprofile \"debug\"\nproject \"app\"\n kind \"executable\"\n files {\"main.cpp\"}\n").unwrap();
    let id = "b".repeat(64);
    let human = call(
        temp.path(),
        &["--format", "human", "ide", "refresh", "--request", &id],
    );
    assert!(
        String::from_utf8(human.stderr)
            .unwrap()
            .contains(&format!("{id}.json"))
    );
    let invalid = call(
        temp.path(),
        &[
            "--format",
            "json",
            "build",
            "--build-missing",
            "--no-build-missing",
        ],
    );
    assert_eq!(invalid.status.code(), Some(2));
    assert_eq!(
        serde_json::from_slice::<Value>(&invalid.stdout).unwrap()["diagnostic_code"],
        "ALMOND-CLI-ARGUMENT"
    );
    for format in ["json", "ndjson"] {
        let result = call(
            temp.path(),
            &[
                "ide",
                "refresh",
                "--request",
                &id,
                "--format",
                format,
                "--color",
                "always",
            ],
        );
        assert_eq!(result.status.code(), Some(1));
        assert!(result.stderr.is_empty() && !result.stdout.contains(&27));
        let events = String::from_utf8(result.stdout)
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str::<Value>(line).unwrap())
            .collect::<Vec<_>>();
        assert_eq!(events.len(), if format == "ndjson" { 2 } else { 1 });
        let last = events.last().unwrap();
        assert_eq!(last["diagnostic_code"], "ALMOND-OPERATION");
        assert_eq!(last["status"], "failed");
        assert_eq!(last["task_id"], events[0]["task_id"]);
    }
}

#[test]
fn managed_reads_lua_from_nested_directory_and_preserves_dependency_context() {
    let temp = tempfile::tempdir().unwrap();
    fs::write(temp.path().join("almond.lua"), MANAGED).unwrap();
    let nested = temp.path().join("nested directory");
    fs::create_dir(&nested).unwrap();
    let info = report(call(&nested, &["project", "info"]));
    assert_eq!(info["name"], "almond-migration-managed");
    assert_eq!(info["native"], false);
    assert_eq!(info["targets"]["app"]["deps"][0], "core");
    assert_eq!(info["targets"]["app"]["syslinks"][0], "ws2_32");
    assert_eq!(
        info["dependencies"]["host"][0]["reference"],
        "almond-cli-fixture/1.0"
    );
    assert_eq!(
        info["dependencies"]["host"][0]["bindings"][0]["visibility"],
        "public"
    );
    assert_eq!(
        info["dependencies"]["build"][0]["reference"],
        "almond-cli-generator/1.0"
    );
    assert_eq!(info["environment_inputs"][0], "ALMOND_FIXTURE_VERSION");
    let effective = report(call(&nested, &["project", "profile", "show"]));
    assert_eq!(effective["name"], "release");
    assert_eq!(effective["cppstd"], 23);
    assert_eq!(effective["mode"], "release");
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 2);
}

#[test]
fn native_profiles_keep_registration_separate_from_backend_targets() {
    let temp = tempfile::tempdir().unwrap();
    fs::write(temp.path().join("almond.lua"), NATIVE).unwrap();
    fs::write(
        temp.path().join("MODULE.bazel"),
        "module(name = \"native_fixture\")",
    )
    .unwrap();
    let info = report(call(temp.path(), &["project", "info"]));
    assert_eq!(info["native"], true);
    assert!(info["targets"].as_object().unwrap().is_empty());
    assert_eq!(info["backend"], "bazel");
    assert_eq!(
        info["dependencies"]["host"][0]["bindings"][0]["visibility"],
        "private"
    );
    assert!(
        info["lockfiles"]["bzlmod"]
            .as_str()
            .unwrap()
            .ends_with("MODULE.bazel.lock")
    );
    let profiles = report(call(temp.path(), &["project", "profile", "list"]));
    assert_eq!(profiles["default"], "debug");
    assert_eq!(profiles["profiles"]["debug"]["compiler"], "clang-cl");
    assert_eq!(
        profiles["profiles"]["release-debug-info"]["runtime"],
        "static"
    );
}

#[test]
fn reports_invalid_scopes_and_cycles() {
    let temp = tempfile::tempdir().unwrap();
    let manifest = temp.path().join("almond.lua");
    for (source, expected) in [
        ("workspace 'x'\nkind 'static'", "expected a target setting"),
        (
            "workspace 'x'\nprofile 'debug'\nproject 'x'\nkind 'static'\ntargetdeps {'x'}",
            "dependency cycle",
        ),
        ("while true do end", "instruction limit exceeded"),
    ] {
        fs::write(&manifest, source).unwrap();
        let output = call(temp.path(), &["project", "info"]);
        assert_eq!(output.status.code(), Some(1));
        let diagnostic = String::from_utf8_lossy(&output.stderr);
        assert!(
            diagnostic.contains("almond.lua") && diagnostic.contains(expected),
            "{diagnostic}"
        );
        assert!(output.stdout.is_empty());
    }
}

#[test]
fn help_works_before_workspace_discovery() {
    let temp = tempfile::tempdir().unwrap();
    let output = call(temp.path(), &["project", "profile", "show", "--help"]);
    assert!(output.status.success());
    assert!(String::from_utf8_lossy(&output.stdout).contains("Usage: almond project profile show"));
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[test]
fn effective_settings_explain_precedence_and_reject_local_project_changes() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let local = root.join("almond.local.toml");
    fs::write(
        root.join("almond.lua"),
        "workspace 'settings'\ntools { xmake_path = 'project/xmake.exe' }\nsolutiondir 'project-ide'\nlocal _ = env('PRIVATE_VALUE')\nprofile 'debug'\nproject 'main'\nkind 'static'\n",
    )
    .unwrap();
    let explain = |flags: &[&str]| {
        report(
            almond(root)
                .env("ALMOND_XMAKE_PATH", "environment-xmake.exe")
                .env("PRIVATE_VALUE", "sensitive-value")
                .args(["project", "explain-config"])
                .args(flags)
                .output()
                .unwrap(),
        )
    };
    assert_eq!(explain(&[])["tools"]["xmake_path"]["source"], "project");
    fs::write(
        &local,
        "[tools]\nxmake_path = 'local/xmake.exe'\n[ide]\nsolution_dir = 'local-ide'\n",
    )
    .unwrap();
    let selected = explain(&["--xmake-path", "cli/xmake.exe"]);
    assert_eq!(selected["tools"]["xmake_path"]["source"], "cli");
    assert!(
        Path::new(selected["tools"]["xmake_path"]["value"].as_str().unwrap())
            .ends_with("cli/xmake.exe")
    );
    let local_selected = explain(&[]);
    assert_eq!(local_selected["tools"]["xmake_path"]["source"], "local");
    assert_eq!(local_selected["solution_directory"]["source"], "local");
    assert_eq!(local_selected["runtime"]["value"], "dynamic");
    assert_eq!(local_selected["runtime"]["source"], "default");
    assert_eq!(local_selected["environment_inputs"][0], "PRIVATE_VALUE");
    assert!(!local_selected.to_string().contains("sensitive-value"));
    let unset_paths = report(
        almond(root)
            .env_remove("ALMOND_CONAN_PATH")
            .args(["project", "explain-config"])
            .output()
            .unwrap(),
    );
    assert_eq!(unset_paths["tools"]["conan_path"]["source"], "default");
    let environment = report(
        almond(root)
            .env("ALMOND_CONAN_PATH", "env-conan.exe")
            .args(["project", "explain-config"])
            .output()
            .unwrap(),
    );
    assert_eq!(environment["tools"]["conan_path"]["source"], "environment");
    assert_eq!(environment["tools"]["conan_path"]["value"], "env-conan.exe");
    fs::write(&local, "[profile.debug]\ncompiler = 'clang-cl'\n").unwrap();
    let denied = call(root, &["project", "explain-config"]);
    assert_eq!(denied.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&denied.stderr).contains("almond.local.toml"));
    assert!(!root.join("build").exists());
}

#[test]
fn explicit_json_formats_preserve_parse_errors_and_event_correlation() {
    let temp = tempfile::tempdir().unwrap();
    let invalid = call(
        temp.path(),
        &["--format", "json", "--color", "always", "invalid"],
    );
    assert_eq!(invalid.status.code(), Some(2));
    assert!(invalid.stderr.is_empty());
    assert!(!invalid.stdout.contains(&0x1b));
    let event: Value = serde_json::from_slice(&invalid.stdout).unwrap();
    assert_eq!(event["schema_version"], 1);
    assert_eq!(event["status"], "failed");
    assert_eq!(event["diagnostic_code"], "ALMOND-CLI-ARGUMENT");

    fs::write(temp.path().join("almond.lua"), MANAGED).unwrap();
    let captured = report(call(temp.path(), &["project", "info"]));
    assert_eq!(captured["name"], "almond-migration-managed");
    assert!(captured.get("schema_version").is_none());
    let json = report(call(temp.path(), &["--format", "json", "project", "info"]));
    assert_eq!(json["schema_version"], 1);
    assert_eq!(json["event"], "operation_finished");
    assert_eq!(json["result"], captured);

    let result = call(
        temp.path(),
        &["--format", "ndjson", "--non-interactive", "project", "info"],
    );
    assert!(result.status.success());
    assert!(result.stderr.is_empty());
    let events = std::str::from_utf8(&result.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str::<Value>(line).unwrap())
        .collect::<Vec<_>>();
    assert_eq!(events.len(), 2);
    assert_eq!(events[0]["event"], "operation_started");
    assert_eq!(events[1]["event"], "operation_finished");
    assert_eq!(events[0]["task_id"], events[1]["task_id"]);
    assert_eq!(events[1]["operation"], "project.info");
    assert_eq!(events[1]["result"], captured);
}

#[test]
fn included_files_are_recorded_and_return_to_the_caller_scope() {
    let temp = tempfile::tempdir().unwrap();
    fs::create_dir(temp.path().join("config")).unwrap();
    fs::write(
        temp.path().join("almond.lua"),
        "workspace 'root'\ninclude 'config/profiles.lua'\ncppstd(23)\nproject 'main'\nkind 'static'",
    ).unwrap();
    let profiles = temp.path().join("config/profiles.lua");
    fs::write(&profiles, "profile 'debug'").unwrap();
    let info = report(call(temp.path(), &["project", "info"]));
    assert_eq!(info["profiles"]["debug"]["cppstd"], 23);
    assert_eq!(info["manifest_inputs"].as_array().unwrap().len(), 2);
    fs::write(&profiles, "profile 'debug'\ncppstd(20)").unwrap();
    let updated = report(call(temp.path(), &["project", "info"]));
    assert_eq!(updated["profiles"]["debug"]["cppstd"], 20);
    fs::write(profiles, "include 'profiles.lua'").unwrap();
    let cycle = call(temp.path(), &["project", "info"]);
    assert_eq!(cycle.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&cycle.stderr).contains("Lua include cycle"));
}

#[test]
fn env_distinguishes_unset_empty_and_nonempty_values() {
    let temp = tempfile::tempdir().unwrap();
    fs::write(
        temp.path().join("almond.lua"),
        "workspace 'env-inputs'\nprofile 'debug'\nproject 'main'\nkind 'static'\n\
         local value = env('ALMOND_FIXTURE_VERSION')\n\
         if value == nil then files {'unset.cpp'}\n\
         elseif value == '' then files {'empty.cpp'}\n\
         else files {'present.cpp'} end",
    )
    .unwrap();
    let unset = report(call(temp.path(), &["project", "info"]));
    assert_eq!(unset["targets"]["main"]["sources"][0], "unset.cpp");
    for (value, file) in [("", "empty.cpp"), ("local-test-value", "present.cpp")] {
        let output = almond(temp.path())
            .env("ALMOND_FIXTURE_VERSION", value)
            .args(["project", "info"])
            .output()
            .unwrap();
        assert!(!String::from_utf8_lossy(&output.stdout).contains("local-test-value"));
        let info = report(output);
        assert_eq!(info["targets"]["main"]["sources"][0], file);
        assert_eq!(info["environment_inputs"], unset["environment_inputs"]);
    }
}

#[test]
fn workspace_and_external_paths_compose_without_publishing_on_evaluation_errors() {
    let temp = tempfile::tempdir().unwrap();
    let config = temp.path().join("almond.lua");
    fs::write(&config, "workspace 'paths'\nprofile 'debug'\nproject 'app'\nkind 'executable'\n\
        local sdk = workspacepath('SDK directory')\nexternalincludedirs {pathjoin(sdk, 'Include', 'api')}\n\
        externallibdirs {pathjoin(sdk, 'Lib')}\n").unwrap();
    let result = report(call(temp.path(), &["project", "info"]));
    let root = dunce::canonicalize(temp.path()).unwrap();
    assert_eq!(
        result["targets"]["app"]["external_includes"][0].as_str(),
        root.join("SDK directory")
            .join("Include")
            .join("api")
            .to_str()
    );
    assert_eq!(
        result["targets"]["app"]["library_dirs"][0].as_str(),
        root.join("SDK directory").join("Lib").to_str()
    );

    fs::write(&config, "while true do end\n").unwrap();
    let failed = call(temp.path(), &["build", "configure"]);
    assert_eq!(failed.status.code(), Some(1));
    assert!(!root.join("build").exists());
    assert!(!root.join("conan.lock").exists());
}

#[test]
fn init_and_adopt_register_lua_without_overwriting_existing_files() {
    let temp = tempfile::tempdir().unwrap();
    let created = report(call(
        temp.path(),
        &[
            "project",
            "init",
            "app with spaces",
            "--managed",
            "--scaffold-only",
        ],
    ));
    assert_eq!(created["native"], false);
    assert_eq!(created["project"], "app-with-spaces");
    let app = temp.path().join("app with spaces");
    assert!(app.join("src/main.cpp").is_file());
    assert_eq!(
        report(call(&app, &["project", "info"]))["package"]["main_target"],
        "app-with-spaces"
    );
    let second = report(call(
        temp.path(),
        &["project", "init", "app with spaces", "--scaffold-only"],
    ));
    assert_eq!(second["created"].as_array().unwrap().len(), 0);

    let native = temp.path().join("native");
    fs::create_dir(&native).unwrap();
    fs::write(native.join("xmake.lua"), "-- existing Xmake file").unwrap();
    fs::write(native.join("conanfile.py"), "# existing Conan file").unwrap();
    let adopted = report(call(
        temp.path(),
        &["project", "adopt", "native", "--scaffold-only"],
    ));
    assert_eq!(adopted["native"], true);
    assert_eq!(
        fs::read_to_string(native.join("xmake.lua")).unwrap(),
        "-- existing Xmake file"
    );
    assert_eq!(
        fs::read_to_string(native.join("conanfile.py")).unwrap(),
        "# existing Conan file"
    );
    assert_eq!(report(call(&native, &["project", "info"]))["native"], true);
}

#[test]
fn lua_init_retains_mode_and_native_adopt_preserves_bazel_inputs() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let created = report(call(
        root,
        &[
            "project",
            "init",
            "managed",
            "--scaffold-only",
            "--also-backend",
            "bazel",
            "--cppstd",
            "23",
            "--name",
            "named-project",
        ],
    ));
    assert_eq!(created["native"], false);
    assert_eq!(created["prepared"], false);
    let managed = root.join("managed");
    let info = report(call(&managed, &["project", "info"]));
    assert_eq!(info["backends"], serde_json::json!(["xmake", "bazel"]));
    let original = fs::read(managed.join("almond.lua")).unwrap();
    let repeated = report(call(&managed, &["project", "init", "--scaffold-only"]));
    assert_eq!(repeated["created"], serde_json::json!([]));
    let mismatch = call(
        &managed,
        &["project", "init", "--native", "--scaffold-only"],
    );
    assert!(!mismatch.status.success());
    assert_eq!(fs::read(managed.join("almond.lua")).unwrap(), original);

    let native = root.join("native");
    fs::create_dir(&native).unwrap();
    fs::write(native.join("conanfile.txt"), "[requires]\n").unwrap();
    fs::write(native.join("BUILD.bazel"), "# native").unwrap();
    fs::write(native.join("MODULE.bazel"), "module(name = \"native\")").unwrap();
    let refused = call(&native, &["project", "init", "--scaffold-only"]);
    assert!(!refused.status.success());
    let adopted = report(call(&native, &["project", "adopt", "--scaffold-only"]));
    assert_eq!(adopted["native"], true);
    let info = report(call(&native, &["project", "info"]));
    assert_eq!(info["backend"], "bazel");
    assert_eq!(
        fs::read_to_string(native.join("BUILD.bazel")).unwrap(),
        "# native"
    );
    let repeated = report(call(&native, &["project", "init", "--scaffold-only"]));
    assert_eq!(repeated["native"], true);
}

#[test]
fn init_and_adopt_accept_repeated_integrations_with_scaffold_only() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let native = root.join("native");
    fs::create_dir(&native).unwrap();
    fs::write(native.join("conanfile.txt"), "[requires]\n").unwrap();
    fs::write(native.join("xmake.lua"), "-- existing native project\n").unwrap();

    for (command, name) in [("init", "managed"), ("adopt", "native")] {
        let project = root.join(name);
        fs::create_dir_all(project.join("openspec")).unwrap();
        let config = project.join("openspec/config.yaml");
        fs::write(&config, "schema: spec-driven\n").unwrap();
        let args = [
            "project",
            command,
            name,
            "--scaffold-only",
            "--with",
            "agents",
            "--with",
            "graphify",
            "--with",
            "openspec",
        ];
        let created = report(call(root, &args));
        assert_eq!(created["prepared"], false);
        assert_eq!(
            report(call(&project, &["project", "feature", "status"])),
            serde_json::json!({"agents": true, "graphify": true, "openspec": true})
        );
        assert!(project.join(".graphifyignore").is_file());
        let agents = project.join("AGENTS.md");
        assert!(agents.is_file());
        fs::write(&agents, "# Project instructions\n").unwrap();
        report(call(root, &args));
        assert_eq!(
            fs::read_to_string(agents).unwrap(),
            "# Project instructions\n"
        );
        assert_eq!(fs::read_to_string(config).unwrap(), "schema: spec-driven\n");
    }
}
