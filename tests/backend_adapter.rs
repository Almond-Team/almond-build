use serde_json::Value;
use std::ffi::OsString;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;
use std::process::Command;

const LOG_ENV: &str = "ALMOND_TEST_ADAPTER_LOG";
const INPUT_ENV: &str = "ALMOND_TEST_ADAPTER_INPUT";
const ARGUMENTS: &[&str] = &["--verbose", "two words", "Русский", "a\"b", "", "-leading"];

fn main() {
    if let Some(log) = std::env::var_os(LOG_ENV) {
        backend(Path::new(&log));
    } else {
        verify_cache();
    }
}

fn backend(log: &Path) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::System::Diagnostics::Debug::{
            GetErrorMode, SEM_FAILCRITICALERRORS, SEM_NOGPFAULTERRORBOX,
        };
        let console_mode = SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX;
        // Verify the mock backend inherits the CLI's process-wide error mode.
        assert_eq!(unsafe { GetErrorMode() } & console_mode, console_mode);
    }
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    let action = args.first().and_then(|arg| arg.to_str()).unwrap();
    let mut trace = OpenOptions::new()
        .create(true)
        .append(true)
        .open(log)
        .unwrap();
    writeln!(trace, "{action}").unwrap();
    match action {
        "config" if args.get(1).is_some_and(|verb| verb == "home") => {
            let home = std::path::PathBuf::from(std::env::var_os("CONAN_HOME").unwrap());
            fs::create_dir_all(&home).unwrap();
            fs::write(home.join("global.conf"), b"").unwrap();
            fs::write(home.join("settings.yml"), b"{}").unwrap();
            println!("{}", home.display());
        }
        "remote" if args.get(1).is_some_and(|verb| verb == "list") => {
            let home = std::path::PathBuf::from(std::env::var_os("CONAN_HOME").unwrap());
            fs::write(home.join("remotes.json"), "{\"remotes\":[]}").unwrap();
        }
        "lock" => {
            let output = args.iter().position(|arg| arg == "--lockfile-out").unwrap();
            fs::write(
                Path::new(&args[output + 1]),
                r#"{"version":"0.5","requires":[],"build_requires":[]}"#,
            )
            .unwrap();
        }
        "install" => {
            let output = args.iter().position(|arg| arg == "--out-file").unwrap();
            fs::write(Path::new(&args[output + 1]), r#"{"graph":{"nodes":{}}}"#).unwrap();
            println!("the native recipe wrote an ordinary build diagnostic");
        }
        "build" => {
            println!("\x1b[32mbackend stdout\x1b[0m");
            eprintln!("backend stderr");
            record_arguments("backend-argv.json", &args);
        }
        "argv" => record_arguments("tool-argv.json", &args[1..]),
        "graph" | "f" => {}
        unknown => panic!("unexpected backend action {unknown:?}"),
    }
}

fn record_arguments(path: &str, values: &[OsString]) {
    let values = values
        .iter()
        .map(|value| value.to_str().expect("UTF-8 argument in fixture"))
        .collect::<Vec<_>>();
    fs::write(path, serde_json::to_vec(&values).unwrap()).unwrap();
}

fn verify_cache() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let log = root.join("processes.txt");
    let stub = std::env::current_exe().unwrap();
    fs::write(root.join("almond.lua"), format!("workspace 'probe'\nlocal _ = env('{INPUT_ENV}')\nprofile 'debug'\nprofile 'release'\nproject 'main'\nkind 'static'\n")).unwrap();

    let invoke = |profile: &str, value: &str| -> Value {
        let output = Command::new(env!("CARGO_BIN_EXE_almond"))
            .current_dir(root)
            .env(LOG_ENV, &log)
            .env(INPUT_ENV, value)
            .env("CONAN_HOME", root.join("conan-home"))
            .env("ALMOND_CONAN_PATH", &stub)
            .env("ALMOND_XMAKE_PATH", &stub)
            .args(["build", "--profile", profile, "--offline"])
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        serde_json::from_slice(&output.stdout).unwrap()
    };
    let first = invoke("debug", "one");
    let lock = fs::read(root.join("conan.lock")).unwrap();
    assert_eq!(first["conan"]["reused"], false);
    assert_eq!(invoke("debug", "one")["conan"]["reused"], true);
    let changed = invoke("debug", "two");
    assert_eq!(changed["conan"]["reused"], false);
    assert_eq!(
        changed["conan"]["cache"]["changed_inputs"],
        serde_json::json!([format!("environment:{INPUT_ENV}")])
    );
    assert_eq!(invoke("release", "two")["conan"]["reused"], false);
    assert_eq!(fs::read(root.join("conan.lock")).unwrap(), lock);

    let trace = fs::read_to_string(&log).unwrap();
    assert_eq!(trace.lines().filter(|line| *line == "install").count(), 3);
    assert_eq!(trace.lines().filter(|line| *line == "build").count(), 4);
    let machine = Command::new(env!("CARGO_BIN_EXE_almond"))
        .current_dir(root)
        .env(LOG_ENV, &log)
        .env(INPUT_ENV, "two")
        .env("CONAN_HOME", root.join("conan-home"))
        .env("ALMOND_CONAN_PATH", &stub)
        .env("ALMOND_XMAKE_PATH", &stub)
        .args([
            "--format",
            "json",
            "--color",
            "always",
            "--non-interactive",
            "build",
            "--profile",
            "debug",
            "--offline",
        ])
        .arg("--")
        .args(ARGUMENTS)
        .output()
        .unwrap();
    assert!(machine.status.success());
    assert!(machine.stderr.is_empty() && !machine.stdout.contains(&0x1b));
    let event: Value = serde_json::from_slice(&machine.stdout).unwrap();
    let output = fs::read_to_string(event["artifacts"]["stdout"].as_str().unwrap()).unwrap();
    assert!(output.contains("\x1b[32mbackend stdout\x1b[0m"));
    let backend = root.join("build/almond/xmake/profile-debug/backend-argv.json");
    let args: Vec<String> = serde_json::from_slice(&fs::read(backend).unwrap()).unwrap();
    assert_eq!(&args[args.len() - ARGUMENTS.len()..], ARGUMENTS);

    let direct = Command::new(env!("CARGO_BIN_EXE_almond"))
        .current_dir(root)
        .env(LOG_ENV, &log)
        .args(["tool", "run"])
        .arg(&stub)
        .args(["--", "argv"])
        .args(ARGUMENTS)
        .output()
        .unwrap();
    assert!(
        direct.status.success(),
        "{}",
        String::from_utf8_lossy(&direct.stderr)
    );
    let args: Vec<String> =
        serde_json::from_slice(&fs::read(root.join("tool-argv.json")).unwrap()).unwrap();
    assert_eq!(args, ARGUMENTS);
}
