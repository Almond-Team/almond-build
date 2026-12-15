use super::{Workspace, configured_path, export_recipes, profile, workspace};
use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};

const IMPORTS: [&str; 3] = [
    "Microsoft.Cpp.Default.props",
    "Microsoft.Cpp.props",
    "Microsoft.Cpp.targets",
];
const PROJECT: &str = r#"<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003" />"#;

#[test]
#[ignore = "requires pinned Xmake, Visual Studio MSBuild and Conan"]
fn refresh_tracks_vc_targets_move() {
    let workspace = workspace("managed-xmake");
    let setup = profile(&workspace, None);
    export_recipes(&workspace);
    let real_studio = Path::new(setup["windows"]["visual_studio"].as_str().unwrap());
    let installation = workspace.root.parent().unwrap().join("vs");
    let msbuild = installation.join("MSBuild/Current/Bin/amd64/MSBuild.exe");
    fs::create_dir_all(msbuild.parent().unwrap()).unwrap();
    setup_probe(&workspace, real_studio, &installation, &msbuild);
    let properties = msbuild.with_file_name("properties.json");
    let first = vc_targets(&installation, "first");
    let moved = vc_targets(&installation, "moved 日本 & Bob's $(path); @x%25");
    write_properties(&properties, &first);
    let executable = snapshot(&msbuild);
    let cli = |label, args: &[&str]| {
        let mut command = workspace.almond_command(args);
        command.arg("--vs-root").arg(&installation);
        command.env("VCTargetsPath", installation.join("inherited"));
        serde_json::from_slice::<Value>(&workspace.run(label, &mut command)).unwrap()["result"]
            .take()
    };

    let initial = cli(
        "builtin-before-move",
        &["ide", "generate", "rider", "--solution-dir", "Rider"],
    );
    assert_eq!(initial["msbuild_mode"], "builtin");
    assert_eq!(initial["vc_targets_path"], first.to_str().unwrap());
    assert_eq!(PathBuf::from(initial["msbuild"].as_str().unwrap()), msbuild);
    fs::remove_file(&properties).unwrap();
    let native = cli(
        "native-without-probe",
        &[
            "ide",
            "generate",
            "rider",
            "--solution-dir",
            "Native",
            "--native-msbuild",
        ],
    );
    assert_eq!(native["msbuild_mode"], "native");
    assert!(native.get("vc_targets_path").is_none());
    assert_ne!(
        native["project_files"]["app"],
        initial["project_files"]["app"]
    );
    let native_project = Path::new(native["project_files"]["app"].as_str().unwrap());
    let native_bytes = snapshot(native_project);
    assert!(
        !fs::read_to_string(native_project)
            .unwrap()
            .contains("<VCTargetsPath")
    );

    write_properties(&properties, &first);
    let request = initial["request"].as_str().unwrap();
    let refresh = ["ide", "refresh", "--request", request];
    let warm = cli("builtin-warm", &refresh);
    assert_eq!(warm["cache"], "inputs-match");
    let solution = Path::new(initial["solution"].as_str().unwrap());
    let solution_bytes = snapshot(solution);
    let app = Path::new(initial["project_files"]["app"].as_str().unwrap());
    let before = snapshot(app);
    let initial_xml = fs::read_to_string(app).unwrap();
    assert!(!initial_xml.contains("moved 日本"));

    write_properties(&properties, &moved);
    let after = cli("builtin-after-move", &refresh);
    assert_eq!(snapshot(&msbuild), executable);
    assert_eq!(after["msbuild"], initial["msbuild"]);
    assert_eq!(after["project_files"], initial["project_files"]);
    assert_eq!(after["vc_targets_path"], moved.to_str().unwrap());
    assert_ne!(snapshot(app).0, before.0);
    assert_eq!(snapshot(solution), solution_bytes);
    assert_eq!(snapshot(native_project), native_bytes);
    for path in [app, Path::new(after["refresh_project"].as_str().unwrap())] {
        let xml = fs::read_to_string(path).unwrap();
        let property = xml.find("<VCTargetsPath Condition=").unwrap();
        assert!(property < xml.find("Microsoft.Cpp.Default.props\"").unwrap());
        assert!(xml.contains("moved 日本 &amp; Bob%27s %24%28path%29%3B %40x%2525"));
    }

    let actual_msbuild = configured_path("ALMOND_QUALIFICATION_MSBUILD");
    let partial = installation.join("partial");
    fs::create_dir_all(&partial).unwrap();
    fs::write(partial.join(IMPORTS[0]), PROJECT).unwrap();
    assert_eq!(
        evaluated_path(&workspace, &actual_msbuild, app, Some(&partial), None),
        dunce::canonicalize(&moved).unwrap()
    );
    let native_path = evaluated_path(&workspace, &actual_msbuild, native_project, None, None);
    assert_eq!(
        evaluated_path(&workspace, &actual_msbuild, app, None, None),
        native_path
    );
    assert_eq!(
        evaluated_path(&workspace, &actual_msbuild, app, None, Some(&first)),
        dunce::canonicalize(&first).unwrap()
    );

    let moved_bytes = snapshot(app);
    let repeated = cli("builtin-unchanged", &refresh);
    assert_eq!(repeated["changed_outputs"], 0);
    assert_eq!(repeated["cache"], "inputs-match");
    assert_eq!(snapshot(app), moved_bytes);
    let saved = workspace
        .root
        .join(format!("build/rider/almond/requests/{request}.json"));
    let request_bytes = snapshot(&saved);

    fs::remove_file(moved.join(IMPORTS[2])).unwrap();
    let mut command = workspace.almond_command(&refresh);
    command.arg("--vs-root").arg(&installation);
    let output = workspace.capture("builtin-missing-import", &mut command);
    assert_eq!(output.status.code(), Some(1));
    let failure: Value = serde_json::from_slice(&output.stdout).unwrap();
    let diagnostic = failure["diagnostic"].as_str().unwrap();
    assert!(
        diagnostic.contains(installation.to_str().unwrap()),
        "{diagnostic}"
    );
    assert!(diagnostic.contains(IMPORTS[2]), "{diagnostic}");
    assert_eq!(snapshot(app), moved_bytes);
    assert_eq!(snapshot(solution), solution_bytes);
    assert_eq!(snapshot(&saved), request_bytes);
}

fn setup_probe(workspace: &Workspace, real_studio: &Path, installation: &Path, msbuild: &Path) {
    // Let Xmake and Conan use the real compiler while the MSBuild property result can move.
    let powershell =
        configured_path("SystemRoot").join("System32/WindowsPowerShell/v1.0/powershell.exe");
    workspace.run(
        "setup-vc-targets-probe",
        workspace
            .command(&powershell)
            .args(["-NoProfile", "-NonInteractive", "-Command"])
            .arg(
                r#"
$ErrorActionPreference = 'Stop'
foreach ($directory in 'VC', 'Common7') {
    $null = New-Item -ItemType Junction -Path (Join-Path $env:FIXTURE_VS $directory) -Target (Join-Path $env:FIXTURE_REAL_VS $directory)
}
Add-Type -OutputAssembly $env:FIXTURE_MSBUILD -OutputType ConsoleApplication -TypeDefinition @'
using System;
using System.IO;
public static class Probe {
    public static int Main(string[] args) {
        if (Environment.GetEnvironmentVariable("VCTargetsPath") != null ||
            Array.IndexOf(args, "-noAutoResponse") < 0 ||
            Array.IndexOf(args, "-getProperty:VCTargetsPath,MSBuildProjectFullPath") < 0) {
            return 1;
        }
        Console.Write(File.ReadAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "properties.json")));
        return 0;
    }
}
'@
"#,
            )
            .env("FIXTURE_VS", installation)
            .env("FIXTURE_REAL_VS", real_studio)
            .env("FIXTURE_MSBUILD", msbuild),
    );
}

fn vc_targets(installation: &Path, leaf: &str) -> PathBuf {
    let directory = installation.join(leaf);
    fs::create_dir_all(&directory).unwrap();
    for file in IMPORTS {
        fs::write(directory.join(file), PROJECT).unwrap();
    }
    dunce::canonicalize(directory).unwrap()
}

fn write_properties(path: &Path, directory: &Path) {
    // MSBuild emits ASCII JSON escape sequences for non-ASCII paths.
    let data = json!({"Properties":{"VCTargetsPath":directory}});
    let mut ascii = String::new();
    for unit in data.to_string().encode_utf16() {
        if unit <= 127 {
            ascii.push(char::from_u32(u32::from(unit)).unwrap());
        } else {
            use std::fmt::Write as _;
            write!(ascii, "\\u{unit:04x}").unwrap();
        }
    }
    fs::write(path, ascii).unwrap();
}

fn evaluated_path(
    workspace: &Workspace,
    executable: &Path,
    project: &Path,
    inherited: Option<&Path>,
    global: Option<&Path>,
) -> PathBuf {
    let mut command = workspace.command(executable);
    command
        .arg(project)
        .args([
            "-nologo",
            "-noAutoResponse",
            "-nodeReuse:false",
            "-getProperty:VCTargetsPath,MSBuildProjectFullPath",
        ])
        .env_remove("VCTargetsPath");
    if let Some(path) = inherited {
        command.env("VCTargetsPath", path);
    }
    if let Some(path) = global {
        command.arg(format!("-p:VCTargetsPath={}", path.display()));
    }
    let output: Value =
        serde_json::from_slice(&workspace.run("evaluate-vc-targets", &mut command)).unwrap();
    dunce::canonicalize(output["Properties"]["VCTargetsPath"].as_str().unwrap()).unwrap()
}

fn snapshot(path: &Path) -> (blake3::Hash, std::time::SystemTime) {
    (
        blake3::hash(&fs::read(path).unwrap()),
        fs::metadata(path).unwrap().modified().unwrap(),
    )
}
