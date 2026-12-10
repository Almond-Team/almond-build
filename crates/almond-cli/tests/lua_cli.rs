use serde_json::Value;
use std::fs;
use std::path::Path;
use std::process::{Command, Output};

const MANAGED: &str =
    include_str!("../../../tests/qualification/fixtures/cli-migration/managed/almond.lua");
const NATIVE: &str =
    include_str!("../../../tests/qualification/fixtures/cli-migration/native/almond.lua");
const LEGACY: &str =
    include_str!("../../../examples/qualification/managed-almond-math/almond.toml");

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
fn legacy_extension_inputs_participate_in_the_migration_review() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let source = format!(
        "{LEGACY}\n[conan.extensions.note]\npath = 'note.py'\nsymbol = 'note'\ninputs = ['note.txt']\noutputs = ['package.txt']\ntargets = ['math']\n"
    );
    fs::write(root.join("almond.toml"), &source).unwrap();
    fs::write(root.join("note.py"), "def note(context): pass\n").unwrap();
    fs::write(root.join("note.txt"), "reviewed").unwrap();
    let preview = report(call(root, &["project", "migrate", "preview"]));
    let id = preview["id"].as_str().unwrap();
    fs::write(root.join("note.txt"), "changed").unwrap();
    let stale = call(root, &["project", "migrate", "apply", id]);
    assert!(!stale.status.success());
    assert!(!root.join("almond.lua").exists());
    fs::write(root.join("note.txt"), "reviewed").unwrap();
    report(call(root, &["project", "migrate", "apply", id]));
    let info = report(call(root, &["project", "info"]));
    assert_eq!(info["extensions"]["note"]["backend"], "conan");
    assert_eq!(info["extensions"]["note"]["outputs"][0], "package.txt");
    report(call(root, &["project", "migrate", "rollback", id]));
    assert_eq!(
        fs::read_to_string(root.join("almond.toml")).unwrap(),
        source
    );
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
fn reports_invalid_scopes_cycles_and_conflicting_manifests() {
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
    fs::write(temp.path().join("almond.toml"), "").unwrap();
    let conflict = call(temp.path(), &["project", "info"]);
    assert!(String::from_utf8_lossy(&conflict.stderr).contains("both almond.lua and almond.toml"));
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
fn migration_review_is_byte_exact_and_rejects_stale_and_conflicting_inputs() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let toml = root.join("almond.toml");
    let lua = root.join("almond.lua");
    let lock = root.join("conan.lock");
    let local = root.join("almond.local.toml");
    let local_bytes = b"[tools.xmake]\r\npath = 'tools/xmake.exe'\r\n";
    fs::write(&local, local_bytes).unwrap();
    fs::write(&lock, b"reviewed lock").unwrap();
    let original = LEGACY
        .replace("\r\n", "\n")
        .replace(
            "mode = \"release\"\ncppstd = 23\n\n[profiles.release-shared]",
            "cppstd = 23\n\n[profiles.release-shared]",
        )
        .replace('\n', "\r\n");
    fs::write(&toml, &original).unwrap();
    let guid = "{FB4D0D95-D3F3-4E44-BA3A-1DA17AC57BF2}";
    fs::write(root.join("previous.sln"), format!(concat!(
        "Microsoft Visual Studio Solution File, Format Version 12.00\r\n",
        "Project(\"{{8BC9CEB8-8B4A-11D0-8D11-00A0C91BC942}}\") = \"math\", \"math.vcxproj\", \"{}\"\r\n",
        "EndProject\r\n"
    ), guid)).unwrap();
    let preview = report(call(
        root,
        &[
            "project",
            "migrate",
            "preview",
            "--solution",
            "previous.sln",
        ],
    ));
    let id = preview["id"].as_str().unwrap();
    assert!(!root.join("build").exists() && !lua.exists());
    assert_eq!(
        preview["project_guids"]["math"],
        guid.trim_matches(['{', '}'])
    );
    fs::write(&lock, b"different lock").unwrap();
    let stale = call(
        root,
        &[
            "project",
            "migrate",
            "apply",
            id,
            "--solution",
            "previous.sln",
        ],
    );
    assert!(String::from_utf8_lossy(&stale.stderr).contains("migration inputs changed"));
    assert_eq!(fs::read_to_string(&toml).unwrap(), original);
    fs::write(&lock, b"reviewed lock").unwrap();
    fs::write(&lua, "-- user code").unwrap();
    assert!(
        !call(
            root,
            &[
                "project",
                "migrate",
                "apply",
                id,
                "--solution",
                "previous.sln"
            ]
        )
        .status
        .success()
    );
    assert_eq!(fs::read_to_string(&lua).unwrap(), "-- user code");
    fs::remove_file(&lua).unwrap();
    let applied = report(call(
        root,
        &[
            "project",
            "migrate",
            "apply",
            id,
            "--solution",
            "previous.sln",
        ],
    ));
    assert!(!toml.exists());
    assert_eq!(
        fs::read_to_string(applied["backup"].as_str().unwrap()).unwrap(),
        original
    );
    assert_eq!(fs::read(&local).unwrap(), local_bytes);
    assert_eq!(fs::read(&lock).unwrap(), b"reviewed lock");
    assert_eq!(
        report(call(root, &["project", "profile", "show", "release"]))["mode"],
        "debug"
    );
    let resolved = report(call(
        root,
        &[
            "project",
            "resolve",
            "--profile",
            "release-shared-ffi",
            "--backend",
            "bazel",
        ],
    ));
    assert_eq!(resolved["targets"]["math"]["kind"], "shared");
    assert_eq!(resolved["targets"]["ffi"]["name"], "almond-math-ffi");
    assert_eq!(
        resolved["targets"]["math"]["public_defines"][0],
        "ALMOND_MATH_SHARED"
    );
    let defaults = report(call(root, &["project", "resolve", "--profile", "debug"]));
    assert!(defaults["targets"].get("ffi").is_none());
    assert_eq!(defaults["targets"]["math"]["kind"], "static");
    let override_ = report(call(
        root,
        &["project", "resolve", "--option", "shared=true"],
    ));
    assert_eq!(override_["targets"]["math"]["kind"], "shared");
    let lua_source = fs::read_to_string(&lua).unwrap();
    fs::write(&lua, format!("{lua_source}\n-- user changes")).unwrap();
    let denied = call(root, &["project", "migrate", "rollback", id]);
    assert!(
        String::from_utf8_lossy(&denied.stderr).contains("rollback would replace user changes")
    );
    assert!(!toml.exists());
    fs::write(&lua, lua_source).unwrap();
    report(call(root, &["project", "migrate", "rollback", id]));
    assert!(!lua.exists());
    assert_eq!(fs::read_to_string(&toml).unwrap(), original);
}

#[test]
fn migration_preserves_schema_two_launches_and_resumes_a_switched_manifest() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let source = r#"
schema = 2
[project]
backends = ["xmake"]
[package]
name = "launch-sample"
version = "0.1.0"
main_target = "app"
[profiles.debug]
ide_name = "Debug Sample"
[profiles.release]
[targets.app]
kind = "executable"
[ide]
solution_dir = "./"
[launch.sample]
target = "app"
working_dir = "."
args = ["white space", "", "-flag", 'a"b', "café"]
env = { Test_Name = "value" }
"#;
    fs::write(root.join("almond.toml"), source).unwrap();
    let preview = report(call(root, &["project", "migrate", "preview"]));
    let id = preview["id"].as_str().unwrap();
    report(call(root, &["project", "migrate", "apply", id]));
    let info = report(call(root, &["project", "info"]));
    assert_eq!(info["solution_directory"], ".");
    assert_eq!(info["profiles"]["debug"]["ide_name"], "Debug Sample");
    assert_eq!(info["profiles"]["release"]["mode"], "release");
    assert_eq!(
        info["launches"]["sample"]["environment"]["TEST_NAME"],
        "value"
    );
    assert_eq!(
        info["launches"]["sample"]["arguments"],
        serde_json::json!(["white space", "", "-flag", "a\"b", "café"])
    );
    let journal = root.join("build/almond/migrations/pending.json");
    fs::remove_file(root.join("almond.lua")).unwrap();
    fs::write(
        &journal,
        serde_json::to_vec(&serde_json::json!({"id": id, "direction": "apply"})).unwrap(),
    )
    .unwrap();
    report(call(root, &["project", "migrate", "apply", id]));
    assert!(!journal.exists());
    report(call(root, &["project", "migrate", "rollback", id]));
    assert_eq!(
        fs::read_to_string(root.join("almond.toml")).unwrap(),
        source
    );
}

#[test]
fn migration_preserves_native_registration_and_refuses_unsupported_fields() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let toml = root.join("almond.toml");
    let native = "[project]\nname = 'native-test'\nbackend = 'xmake'\nkind = 'library'\ndefault_profile = 'DebugNet'\n[profiles.DebugNet]\n";
    fs::write(&toml, native).unwrap();
    fs::write(root.join("xmake.lua"), b"-- author content").unwrap();
    let preview = report(call(root, &["project", "migrate", "preview"]));
    let id = preview["id"].as_str().unwrap();
    report(call(root, &["project", "migrate", "apply", id]));
    let project = report(call(root, &["project", "info"]));
    assert_eq!(project["native"], true);
    assert_eq!(project["native_kind"], "library");
    assert_eq!(project["profiles"]["DebugNet"]["mode"], "debug");
    report(call(root, &["project", "migrate", "rollback", id]));
    assert_eq!(fs::read_to_string(&toml).unwrap(), native);
    assert_eq!(
        fs::read(root.join("xmake.lua")).unwrap(),
        b"-- author content"
    );
    fs::write(&toml, format!("{native}\n[extensions]\nunknown = true\n")).unwrap();
    let rejected = call(root, &["project", "migrate", "preview"]);
    assert!(String::from_utf8_lossy(&rejected.stderr).contains("extensions"));
    assert!(!root.join("almond.lua").exists());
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
fn legacy_toml_inspection_matches_the_previous_profile_defaults() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("almond.toml");
    let source = LEGACY.replace("\r\n", "\n");
    let without_release_mode = source.replace("mode = \"release\"\ncppstd = 23", "cppstd = 23");
    fs::write(&path, &without_release_mode).unwrap();
    let legacy = report(call(temp.path(), &["project", "info"]));
    assert_eq!(legacy["legacy"]["schema"], 1);
    assert_eq!(legacy["legacy"]["target_names"]["math"], "almond-math");
    assert!(
        legacy["lockfiles"]["bzlmod"]
            .as_str()
            .unwrap()
            .ends_with("MODULE.bazel.lock")
    );
    assert_eq!(legacy["profiles"]["release"]["mode"], "debug");

    let converted = without_release_mode.replacen("schema = 1", "schema = 2", 1);
    fs::write(&path, &converted).unwrap();
    let rejected = call(temp.path(), &["project", "profile", "show", "release"]);
    assert_eq!(rejected.status.code(), Some(1));
    assert!(
        String::from_utf8_lossy(&rejected.stderr).contains("custom profiles must declare a mode")
    );

    fs::write(
        &path,
        source.replacen("schema = 1", "schema = 2", 1).replacen(
            "[profiles.release]\nmode = \"release\"",
            "[profiles.release]",
            1,
        ),
    )
    .unwrap();
    let effective = report(call(
        temp.path(),
        &["project", "profile", "show", "release"],
    ));
    assert_eq!(effective["mode"], "release");
    assert_eq!(effective["cppstd"], 23);
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 1);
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
            "--offline",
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
    let second = report(call(temp.path(), &["project", "init", "app with spaces"]));
    assert_eq!(second["created"].as_array().unwrap().len(), 0);

    let native = temp.path().join("native");
    fs::create_dir(&native).unwrap();
    fs::write(native.join("xmake.lua"), "-- existing Xmake file").unwrap();
    fs::write(native.join("conanfile.py"), "# existing Conan file").unwrap();
    let adopted = report(call(temp.path(), &["project", "adopt", "native"]));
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
fn init_retains_the_existing_mode_and_supports_explicit_toml() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let created = report(call(
        root,
        &[
            "project",
            "init",
            "managed",
            "--manifest-format",
            "toml",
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
    assert_eq!(info["legacy"]["schema"], 2);
    assert_eq!(info["backends"], serde_json::json!(["xmake", "bazel"]));
    let original = fs::read(managed.join("almond.toml")).unwrap();
    let repeated = report(call(&managed, &["project", "init", "--scaffold-only"]));
    assert_eq!(repeated["created"], serde_json::json!([]));
    let mismatch = call(
        &managed,
        &["project", "init", "--native", "--scaffold-only"],
    );
    assert!(!mismatch.status.success());
    assert_eq!(fs::read(managed.join("almond.toml")).unwrap(), original);

    let native = root.join("native");
    fs::create_dir(&native).unwrap();
    fs::write(native.join("conanfile.txt"), "[requires]\n").unwrap();
    fs::write(native.join("BUILD.bazel"), "# native").unwrap();
    fs::write(native.join("MODULE.bazel"), "module(name = \"native\")").unwrap();
    let refused = call(&native, &["project", "init", "--scaffold-only"]);
    assert!(!refused.status.success());
    let adopted = report(call(
        &native,
        &[
            "project",
            "adopt",
            "--manifest-format",
            "toml",
            "--scaffold-only",
        ],
    ));
    assert_eq!(adopted["native"], true);
    let info = report(call(&native, &["project", "info"]));
    assert!(info["legacy"]["schema"].is_null());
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
