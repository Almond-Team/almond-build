use crate::model::{Compiler, Mode, Profile, Runtime};
use crate::process::{Cancellation, CommandSpec};
use crate::settings::Settings;
use clap::ValueEnum;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::time::Duration;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const ASAN_RUNTIME: &str = "clang_rt.asan_dynamic-x86_64.dll";

#[derive(Clone, Copy, ValueEnum)]
pub enum Sanitizer {
    Asan,
    Ubsan,
    AsanUbsan,
}

impl Sanitizer {
    pub fn name(self) -> &'static str {
        match self {
            Self::Asan => "asan",
            Self::Ubsan => "ubsan",
            Self::AsanUbsan => "asan-ubsan",
        }
    }
}

pub struct Instrumentation {
    compile: Vec<String>,
    link: Vec<String>,
    pub runtime: Option<PathBuf>,
}

impl Instrumentation {
    pub fn new(
        root: &Path,
        settings: &Settings,
        profile: &Profile,
        sanitizer: Sanitizer,
        cancellation: &Cancellation,
    ) -> Result<Self> {
        let address = matches!(sanitizer, Sanitizer::Asan | Sanitizer::AsanUbsan);
        let undefined = matches!(sanitizer, Sanitizer::Ubsan | Sanitizer::AsanUbsan);
        let mut link = vec!["/INCREMENTAL:NO".to_owned()];
        if matches!(profile.compiler, Compiler::Msvc) {
            if undefined {
                return Err("UBSan requires a clang-cl profile".into());
            }
            let compiler = crate::toolchain::visual_studio(root, settings, cancellation)?.driver;
            let directory = compiler
                .parent()
                .ok_or("MSVC executable has no directory")?;
            require(directory, &[ASAN_RUNTIME])?;
            return Ok(Self {
                compile: vec!["/fsanitize=address".into()],
                link,
                runtime: Some(directory.into()),
            });
        }
        let runtime = if matches!(profile.runtime, Some(Runtime::Static)) {
            "static"
        } else {
            "dynamic"
        };
        if address && matches!(profile.mode, Mode::Debug) {
            return Err("clang-cl ASan requires a release CRT; choose a release-debug-info or release profile".into());
        }
        if matches!(sanitizer, Sanitizer::Ubsan) && runtime != "static" {
            return Err("Standalone UBSan requires a static CRT profile".into());
        }
        let compiler = crate::toolchain::clang(root, settings, cancellation)?.driver;
        let spec = CommandSpec {
            executable: compiler,
            directory: root.into(),
            args: vec!["-print-resource-dir".into()],
            environment: Default::default(),
            timeout: Duration::from_secs(30),
        };
        let output = spec
            .run(
                &root.join("build/almond/logs"),
                "clang-runtime-",
                cancellation,
            )?
            .require_success(&spec.executable)?;
        let directory =
            PathBuf::from(std::fs::read_to_string(output.stdout)?.trim()).join("lib/windows");
        if !directory.is_absolute() {
            return Err("clang-cl did not return an absolute runtime directory".into());
        }
        let names = match sanitizer {
            Sanitizer::Asan => "address",
            Sanitizer::Ubsan => "undefined",
            Sanitizer::AsanUbsan => "address,undefined",
        };
        let mut compile = vec![
            format!("/clang:-fsanitize={names}"),
            "/clang:-fno-omit-frame-pointer".into(),
        ];
        link.push(format!("/LIBPATH:{}", directory.display()));
        if undefined {
            require(
                &directory,
                &[
                    "clang_rt.ubsan_standalone-x86_64.lib",
                    "clang_rt.ubsan_standalone_cxx-x86_64.lib",
                ],
            )?;
            compile.push("/clang:-fno-sanitize-recover=undefined".into());
        }
        if address {
            let import = "clang_rt.asan_dynamic-x86_64.lib";
            let thunk = format!("clang_rt.asan_{runtime}_runtime_thunk-x86_64.lib");
            require(&directory, &[ASAN_RUNTIME, import, &thunk])?;
            link.extend([
                "/INFERASANLIBS:NO".into(),
                import.into(),
                format!("/WHOLEARCHIVE:{thunk}"),
            ]);
            if runtime == "dynamic" {
                link.push("/INCLUDE:__asan_seh_interceptor".into());
            }
        }
        Ok(Self {
            compile,
            link,
            runtime: address.then_some(directory),
        })
    }

    pub fn bazel(&self) -> impl Iterator<Item = OsString> + '_ {
        self.compile
            .iter()
            .map(|flag| format!("--copt={flag}").into())
            .chain(
                self.link
                    .iter()
                    .map(|flag| format!("--linkopt={flag}").into()),
            )
    }

    pub fn xmake(&self) -> [OsString; 4] {
        let compile = joined_flags(&self.compile);
        let link = joined_flags(&self.link);
        [
            format!("--cflags={compile}").into(),
            format!("--cxxflags={compile}").into(),
            format!("--ldflags={link}").into(),
            format!("--shflags={link}").into(),
        ]
    }
}

fn joined_flags(flags: &[String]) -> String {
    flags
        .iter()
        .map(|flag| {
            if flag.contains(' ') {
                format!("\"{flag}\"")
            } else {
                flag.clone()
            }
        })
        .collect::<Vec<_>>()
        .join(" ")
}

fn require(directory: &Path, files: &[&str]) -> Result<()> {
    if let Some(name) = files.iter().find(|name| !directory.join(name).is_file()) {
        return Err(format!(
            "missing sanitizer runtime {}",
            directory.join(name).display()
        )
        .into());
    }
    Ok(())
}
