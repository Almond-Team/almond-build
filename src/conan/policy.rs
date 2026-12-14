use clap::Args;
use serde::{Deserialize, Serialize};

/// Keep "unspecified" distinct from an explicit override in a saved solution.
#[derive(Args, Clone, Copy, Default, Deserialize, Serialize)]
pub struct PackageBuild {
    /// Build missing Conan binaries (development default). Checks, listing and Clean stay strict.
    #[arg(long, conflicts_with = "no_build_missing")]
    #[serde(default)]
    pub build_missing: bool,
    /// Require ready Conan binaries, overriding the development default or saved policy.
    #[arg(long)]
    #[serde(default)]
    pub no_build_missing: bool,
}

impl PackageBuild {
    pub fn enabled(self) -> bool {
        !self.no_build_missing
    }

    pub fn override_or(self, saved: Self) -> Self {
        if self.build_missing || self.no_build_missing {
            self
        } else {
            saved
        }
    }

    pub fn mode(self, operation: &str, editable: bool) -> BuildMode {
        if matches!(operation, "clean" | "targets" | "list") {
            BuildMode::Never
        } else if editable {
            BuildMode::Editable
        } else {
            BuildMode::for_missing(self.enabled())
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum BuildMode {
    Missing,
    Never,
    Editable,
}

impl BuildMode {
    pub fn for_missing(allowed: bool) -> Self {
        if allowed { Self::Missing } else { Self::Never }
    }
    pub fn argument(self) -> &'static str {
        match self {
            Self::Missing => "--build=missing",
            Self::Never => "--build=never",
            Self::Editable => "--build=editable",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::Parser;

    #[derive(Parser)]
    struct Test {
        #[command(flatten)]
        options: crate::build::Options,
    }

    #[test]
    fn package_modes_and_remote_selection() {
        for (flag, expected) in [
            ("", "--build=missing"),
            ("--build-missing", "--build=missing"),
            ("--no-build-missing", "--build=never"),
            ("--build-editable", "--build=editable"),
        ] {
            for offline in [false, true] {
                let args = ["build", flag, if offline { "--offline" } else { "" }];
                let test =
                    Test::try_parse_from(args.into_iter().filter(|s| !s.is_empty())).unwrap();
                assert_eq!(test.options.offline, offline);
                assert_eq!(test.options.package_mode("build").argument(), expected);
            }
        }
        for args in [
            ["--build-missing", "--no-build-missing"],
            ["--build-editable", "--no-build-missing"],
            ["--build-editable", "--build-missing"],
        ] {
            assert!(Test::try_parse_from(["build", args[0], args[1]]).is_err());
        }
        for operation in ["clean", "targets", "list"] {
            assert_eq!(
                PackageBuild::default().mode(operation, false).argument(),
                "--build=never"
            );
        }
    }
}
