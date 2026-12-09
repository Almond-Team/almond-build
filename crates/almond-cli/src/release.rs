use clap::Subcommand;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;
use std::fs::{self, File};
use std::io::{BufReader, Read};
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

const RC: &[&str] = &[
    "rust-msrv",
    "rust-stable",
    "archive-start",
    "cargo-install",
    "managed-xmake-msvc",
    "managed-xmake-clang-cl",
    "native-xmake-msvc",
    "native-xmake-clang-cl",
    "managed-bazel-msvc",
    "native-bazel-msvc",
    "native-bazel-clang-cl",
    "package-conan",
    "migration",
    "clean-windows-runtime",
];

const STABLE: &[&str] = &[
    "platform/2.5",
    "platform/10.6",
    "platform/11.14",
    "platform/13.10",
    "platform/15.1",
    "platform/15.10",
    "platform/15.11",
    "platform/16.3",
    "platform/16.4",
    "platform/16.5",
    "platform/16.6",
    "platform/16.7",
    "platform/16.9",
    "platform/16.10",
    "platform/16.11",
    "platform/16.13",
    "platform/16.14",
    "platform/17.4",
    "platform/18.9",
    "cli/8.3",
];

#[derive(Subcommand)]
pub enum Command {
    /// Print the checks required by a release tag.
    Requirements { tag: String },
    /// Hash a binary or release archive and bind it to a source commit.
    Describe {
        #[arg(long)]
        artifact: PathBuf,
        #[arg(long)]
        commit: String,
    },
    /// Verify that all required evidence matches the release archive and commit.
    Verify {
        #[arg(long)]
        tag: String,
        #[arg(long)]
        artifact: PathBuf,
        #[arg(long)]
        commit: String,
        /// Files containing a schema version 1 evidence document.
        #[arg(long, required = true, num_args = 1..)]
        evidence: Vec<PathBuf>,
    },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Evidence {
    schema_version: u32,
    commit: String,
    archive_sha256: String,
    checks: Vec<Check>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Check {
    id: String,
    status: String,
    environment: String,
    method: String,
    receipt: String,
    receipt_sha256: String,
}

pub fn execute(command: Command) -> Result<Value> {
    match command {
        Command::Requirements { tag } => {
            let (prerelease, checks) = requirements(&tag)?;
            Ok(json!({"tag": tag, "prerelease": prerelease, "checks": checks}))
        }
        Command::Describe { artifact, commit } => {
            validate_commit(&commit)?;
            Ok(
                json!({"schema_version": 1, "version": env!("CARGO_PKG_VERSION"), "commit": commit,
                      "artifact": artifact, "sha256": sha256(&artifact)?, "target": std::env::consts::ARCH}),
            )
        }
        Command::Verify {
            tag,
            artifact,
            commit,
            evidence,
        } => {
            let (prerelease, required) = requirements(&tag)?;
            validate_commit(&commit)?;
            if tag.strip_prefix('v') != Some(env!("CARGO_PKG_VERSION")) {
                return Err(format!(
                    "release tag {tag:?} differs from CLI version {}",
                    env!("CARGO_PKG_VERSION")
                )
                .into());
            }
            let sha256 = sha256(&artifact)?;
            verify_evidence(
                &commit,
                &sha256,
                &required,
                evidence.iter().map(|path| read_evidence(path)),
            )?;
            Ok(
                json!({"status": "verified", "commit": commit, "sha256": sha256, "prerelease": prerelease,
                      "tag": tag, "qualified": required}),
            )
        }
    }
}

fn validate_commit(commit: &str) -> Result<()> {
    if commit.len() != 40 || !commit.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err("expected a full 40-digit Git commit SHA".into());
    }
    Ok(())
}

fn requirements(tag: &str) -> Result<(bool, Vec<&'static str>)> {
    if tag == "v1.0.0" {
        return Ok((false, RC.iter().chain(STABLE).copied().collect()));
    }
    if tag.strip_prefix("v1.0.0-rc.").is_some_and(|number| {
        !number.starts_with('0')
            && number.parse::<u32>().is_ok_and(|value| value > 0)
            && number.bytes().all(|byte| byte.is_ascii_digit())
    }) {
        return Ok((true, RC.to_vec()));
    }
    Err("expected v1.0.0 or a candidate tag of the form v1.0.0-rc.N".into())
}

fn read_evidence(path: &Path) -> Result<Evidence> {
    let evidence: Evidence = serde_json::from_slice(&fs::read(path)?)
        .map_err(|error| format!("invalid evidence {}: {error}", path.display()))?;
    let directory = dunce::canonicalize(path)?
        .parent()
        .ok_or("evidence has no directory")?
        .to_owned();
    for check in &evidence.checks {
        if check.status != "pass" {
            continue;
        }
        let receipt = Path::new(&check.receipt);
        if receipt.as_os_str().is_empty()
            || receipt
                .components()
                .any(|part| !matches!(part, std::path::Component::Normal(_)))
        {
            return Err(format!("invalid receipt path for {:?}", check.id).into());
        }
        let receipt = dunce::canonicalize(directory.join(receipt)).map_err(|error| {
            format!(
                "missing receipt for {:?} in {}: {error}",
                check.id,
                path.display()
            )
        })?;
        if !receipt.starts_with(&directory)
            || !receipt.is_file()
            || fs::metadata(&receipt)?.len() == 0
            || !sha256(&receipt)?.eq_ignore_ascii_case(&check.receipt_sha256)
        {
            return Err(format!("empty or mismatched release receipt for {:?}", check.id).into());
        }
    }
    Ok(evidence)
}

fn verify_evidence(
    commit: &str,
    hash: &str,
    required: &[&str],
    evidence: impl IntoIterator<Item = Result<Evidence>>,
) -> Result<()> {
    let mut supplied = BTreeMap::new();
    let mut invalid = BTreeSet::new();
    for document in evidence {
        let document = document?;
        if document.schema_version != 1
            || !document.commit.eq_ignore_ascii_case(commit)
            || !document.archive_sha256.eq_ignore_ascii_case(hash)
        {
            return Err(
                "release evidence targets a different schema, commit or archive checksum".into(),
            );
        }
        for check in document.checks {
            if check.status != "pass"
                || [
                    check.environment,
                    check.method,
                    check.receipt,
                    check.receipt_sha256,
                ]
                .iter()
                .any(|text| text.trim().is_empty())
            {
                invalid.insert(check.id.clone());
            }
            if supplied.insert(check.id.clone(), ()).is_some() {
                return Err(format!("duplicate evidence for {:?}", check.id).into());
            }
        }
    }
    let missing: Vec<_> = required
        .iter()
        .filter(|&&id| !supplied.contains_key(id) || invalid.contains(id))
        .copied()
        .collect();
    if !missing.is_empty() {
        return Err(format!(
            "missing or incomplete release checks: {}",
            missing.join(", ")
        )
        .into());
    }
    Ok(())
}

pub(crate) fn sha256(path: &Path) -> Result<String> {
    let mut file = BufReader::new(File::open(path)?);
    let mut hash = Sha256::new();
    let mut bytes = [0; 32 * 1024];
    loop {
        let length = file.read(&mut bytes)?;
        if length == 0 {
            break;
        }
        hash.update(&bytes[..length]);
    }
    let mut checksum = String::with_capacity(64);
    for byte in hash.finalize() {
        write!(checksum, "{byte:02x}")?;
    }
    Ok(checksum)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn document(checks: &[&str], status: &str) -> Evidence {
        Evidence {
            schema_version: 1,
            commit: "a".repeat(40),
            archive_sha256: "b".repeat(64),
            checks: checks
                .iter()
                .map(|&id| Check {
                    id: id.into(),
                    status: status.into(),
                    environment: "test VM".into(),
                    method: "contract".into(),
                    receipt: "receipt.json".into(),
                    receipt_sha256: "c".repeat(64),
                })
                .collect(),
        }
    }

    #[test]
    fn release_evidence_checks_the_receipt_contents() {
        let temp = tempfile::tempdir().unwrap();
        let receipt = temp.path().join("contract.json");
        fs::write(&receipt, br#"{"qualification":"passed"}"#).unwrap();
        let path = temp.path().join("fixture-evidence.json");
        let evidence = json!({
            "schema_version": 1,
            "commit": "a".repeat(40),
            "archive_sha256": "b".repeat(64),
            "checks": [{
                "id": "managed-xmake-msvc",
                "status": "pass",
                "environment": "test VM",
                "method": "contract",
                "receipt": "contract.json",
                "receipt_sha256": sha256(&receipt).unwrap()
            }]
        });
        fs::write(&path, serde_json::to_vec(&evidence).unwrap()).unwrap();
        assert!(read_evidence(&path).is_ok());
        fs::write(&receipt, b"different content").unwrap();
        assert!(read_evidence(&path).is_err());
        fs::remove_file(&receipt).unwrap();
        assert!(read_evidence(&path).is_err());
    }

    #[test]
    fn rc_gate_accepts_missing_or_unsuccessful_interactive_ide_checks() {
        let (_, required) = requirements("v1.0.0-rc.2").unwrap();
        let commit = "a".repeat(40);
        let checksum = "b".repeat(64);
        let automated: Vec<_> = required
            .iter()
            .copied()
            .filter(|id| !matches!(*id, "visual-studio" | "rider"))
            .collect();

        let evidence = document(&automated, "pass");
        assert!(verify_evidence(&commit, &checksum, &required, [Ok(evidence)]).is_ok());
        assert!(
            verify_evidence(
                &commit,
                &checksum,
                &required,
                [
                    Ok(document(&automated, "pass")),
                    Ok(document(&["visual-studio", "rider"], "fail")),
                ]
            )
            .is_ok()
        );
    }

    #[test]
    fn stable_gate_demands_platform_proof_and_a_matching_artifact() {
        let (_, stable) = requirements("v1.0.0").unwrap();
        let (_, rc) = requirements("v1.0.0-rc.2").unwrap();
        let commit = "a".repeat(40);
        let checksum = "b".repeat(64);
        assert!(verify_evidence(&commit, &checksum, &stable, [Ok(document(&rc, "pass"))]).is_err());
        assert!(
            verify_evidence(
                &commit,
                &checksum,
                &stable,
                [Ok(document(&stable, "blocked"))]
            )
            .is_err()
        );
        assert!(
            verify_evidence(
                &commit,
                &"c".repeat(64),
                &stable,
                [Ok(document(&stable, "pass"))]
            )
            .is_err()
        );
        assert!(
            verify_evidence(&commit, &checksum, &stable, [Ok(document(&stable, "pass"))]).is_ok()
        );
        assert!(requirements("v1.0.0-rc.+1").is_err());
    }
}
