use super::*;
use crate::storage;
use clap::Parser;

const ORIGINAL: &str = "Microsoft Visual Studio Solution File, Format Version 12.00\nGlobal\n\tGlobalSection(SolutionConfigurationPlatforms) = preSolution\n\t\tdebug|x64 = debug|x64\n\tEndGlobalSection\nEndGlobal\n";
const RIDER: &str = "\tGlobalSection(RiderSharedRunConfigurations) = postSolution\n\t\tFile = .run\\first.run.xml\n\t\tFile = .run\\second.run.xml\n\tEndGlobalSection\n\tGlobalSection(OtherIDE) = postSolution\n\t\tNote = λ\n\tEndGlobalSection\n";

#[test]
fn msbuild_mode_flags_are_exclusive() -> Result<()> {
    for action in ["generate", "open", "refresh"] {
        let mut args = vec!["almond", "ide", action];
        if action != "refresh" {
            args.push("rider");
        }
        for (flag, mode) in [
            ("--builtin-msbuild", MsbuildMode::Builtin),
            ("--native-msbuild", MsbuildMode::Native),
        ] {
            let cli = crate::Cli::try_parse_from(args.iter().copied().chain([flag]))?;
            let crate::Command::Ide { action } = cli.command else {
                panic!("expected an IDE command");
            };
            let flags = match action {
                Command::Generate(options) | Command::Open { options, .. } => options.msbuild_flags,
                Command::Refresh { msbuild_flags, .. } => msbuild_flags,
                _ => panic!("unexpected IDE command"),
            };
            assert_eq!(flags.mode(), Some(mode));
        }
        let conflict = crate::Cli::try_parse_from(
            args.into_iter()
                .chain(["--builtin-msbuild", "--native-msbuild"]),
        )
        .err()
        .expect("conflicting MSBuild modes");
        assert_eq!(conflict.kind(), clap::error::ErrorKind::ArgumentConflict);
    }
    Ok(())
}

#[test]
fn msbuild_mode_defaults_and_saved_overrides() -> Result<()> {
    for (editor, default, saved_mode, override_flag) in [
        ("rider", MsbuildMode::Builtin, "native", "--builtin-msbuild"),
        (
            "visual-studio",
            MsbuildMode::Native,
            "builtin",
            "--native-msbuild",
        ),
    ] {
        let cli = crate::Cli::try_parse_from(["almond", "ide", "generate", editor])?;
        let crate::Command::Ide {
            action: Command::Generate(options),
        } = cli.command
        else {
            panic!("expected IDE generate");
        };
        assert_eq!(options.effective_msbuild_mode(), default);

        let mut request = serde_json::json!({"ide": editor, "offline": false});
        let old: Generate = serde_json::from_value(request.clone())?;
        assert_eq!(old.msbuild_mode, None);
        assert_eq!(old.effective_msbuild_mode(), default);

        request["msbuild_mode"] = saved_mode.into();
        let mut saved: Generate = serde_json::from_value(request)?;
        assert_ne!(saved.effective_msbuild_mode(), default);
        let cli = crate::Cli::try_parse_from(["almond", "ide", "refresh", override_flag])?;
        let crate::Command::Ide {
            action: Command::Refresh { msbuild_flags, .. },
        } = cli.command
        else {
            panic!("expected IDE refresh");
        };
        saved.msbuild_flags = msbuild_flags;
        assert_eq!(saved.effective_msbuild_mode(), default);
    }
    Ok(())
}

#[test]
fn refresh_preserves_rider_bytes_and_timestamp() -> Result<()> {
    for eol in ["\r\n", "\n"] {
        let temp = tempfile::tempdir()?;
        let root = dunce::canonicalize(temp.path())?;
        let path = root.join("demo.sln");
        let inventory = root.join("inventory.json");
        let original = ORIGINAL.replace('\n', "\r\n").into_bytes();
        let request = request_id(Path::new("demo.sln"))?;
        let outputs = BTreeMap::from([
            (path.clone(), original.clone()),
            (
                root.join(format!("build/rider/almond/requests/{request}.json")),
                b"{}".to_vec(),
            ),
        ]);
        storage::publish(&root, &inventory, outputs.clone())?;
        let edited = format!(
            "\u{feff}{}",
            ORIGINAL.replace("EndGlobal\n", &format!("{RIDER}EndGlobal\n"))
        )
        .replace('\n', eol);
        fs::write(&path, &edited)?;
        let timestamp = fs::metadata(&path)?.modified()?;
        for index in 0..2 {
            let base = baseline::Baseline::load(&root, &inventory, &path, true)?;
            assert_eq!(base.reusable(), index > 0);
            let mut updates = BTreeMap::new();
            let mut reviewed = BTreeMap::new();
            base.stage(
                &root,
                String::from_utf8(original.clone())?,
                &mut updates,
                &mut reviewed,
            )?;
            storage::publish_with_baseline(&root, &inventory, updates, &reviewed)?;
            assert_eq!(fs::read(&path)?, edited.as_bytes());
            assert_eq!(fs::metadata(&path)?.modified()?, timestamp);
        }
    }
    Ok(())
}

#[test]
fn old_requests_and_one_time_overrides() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let root = temp.path();
    let dir = root.join("build/rider/almond/requests");
    fs::create_dir_all(&dir)?;
    let id = request_id(Path::new("x.sln"))?;
    let file = dir.join(format!("{id}.json"));
    for legacy in [true, false] {
        let json = serde_json::json!({"ide":"rider","profile":"debug","targets":["app"],"offline":true,"build_missing":legacy});
        fs::write(&file, serde_json::to_vec(&json)?)?;
        let mut saved = saved_request(root, Some(id.clone()))?;
        assert!(saved.packages.enabled() && saved.offline);
        assert_eq!(saved.targets, ["app"]);
        assert_eq!(saved.request_version, 2);
        for strict in [true, false] {
            saved.packages = PackageBuild {
                build_missing: !strict,
                no_build_missing: strict,
            };
            fs::write(&file, serde_json::to_vec(&saved)?)?;
            let saved = saved_request(root, Some(id.clone()))?;
            for flag in [None, Some(true), Some(false)] {
                let mode = PackageBuild {
                    build_missing: flag == Some(true),
                    no_build_missing: flag == Some(false),
                };
                let build =
                    build::Options::from_ide(&saved, "debug".into(), "demo".into(), false, mode);
                assert!(build.offline);
                assert_eq!(
                    build.package_mode("run").argument(),
                    if flag.unwrap_or(!strict) {
                        "--build=missing"
                    } else {
                        "--build=never"
                    }
                );
                assert_eq!(
                    saved_request(root, Some(id.clone()))?.packages.enabled(),
                    !strict
                );
            }
        }
    }
    Ok(())
}

const A: &str = "{11111111-0000-0000-0000-000000000000}";
const B: &str = "{22222222-0000-0000-0000-000000000000}";
const C: &str = "{33333333-0000-0000-0000-000000000000}";

fn model(id: &str, profile: &str) -> String {
    format!(
        "Microsoft Visual Studio Solution File, Format Version 12.00\n\
Project(\"{A}\") = \"App\", \"a.vcxproj\", \"{A}\"\n\
\tProjectSection(ProjectDependencies) = postProject\n\t\t{id} = {id}\n\tEndProjectSection\nEndProject\n\
Project(\"{A}\") = \"Folder\", \"Folder\", \"{id}\"\n\
\tProjectSection(SolutionItems) = preProject\n\t\t{profile}.md = {profile}.md\n\tEndProjectSection\nEndProject\n\
Global\n\tGlobalSection(NestedProjects) = preSolution\n\t\t{A} = {id}\n\tEndGlobalSection\n\
\tGlobalSection(SolutionConfigurationPlatforms) = preSolution\n\t\t{profile}|x64 = {profile}|x64\n\tEndGlobalSection\n\
\tGlobalSection(ProjectConfigurationPlatforms) = postSolution\n\t\t{A}.{profile}|x64.ActiveCfg = {profile}|x64\n\tEndGlobalSection\nEndGlobal\n"
    )
}
fn personalize(s: &str) -> String {
    s.replacen("\nEndProject\n","\n\tProjectSection(Private) = postProject\n\t\tflag = true\n\tEndProjectSection\nEndProject\n",1)
        .replace("\nGlobal\n",&format!("\n# personal\nProject(\"{A}\") = \"Me\", \"m.vcxproj\", \"{C}\"\nEndProject\nGlobal\n{RIDER}"))
        .replace("Platforms) = postSolution\n",&format!("Platforms) = postSolution\n    {C}.own|x64.ActiveCfg = own|x64\n"))
}
#[test]
fn updates_owned_rows_without_losing_foreign_projects_or_sections() {
    let old = model(B, "debug");
    let new = model("{44444444-0000-0000-0000-000000000000}", "release");
    let merged = sln::merge(&old, &personalize(&old), &new).unwrap();
    assert!(merged.contains(&format!("\"a.vcxproj\", \"{A}\"")));
    assert!(!merged.contains("debug"));
    assert!(merged.contains("release.md"));
    assert!(merged.contains("ProjectSection(Private)"));
    assert!(merged.contains(&format!("    {C}.own|x64.ActiveCfg = own|x64")));
    assert!(merged.contains(RIDER));
    assert_eq!(sln::merge(&new, &merged, &new).unwrap(), merged);
    let next = new.replace("release.md", "changelog.md");
    let added = merged.replace("\t\trelease.md", "\t\tother = other\n\t\trelease.md");
    assert_eq!(
        sln::merge(&new, &added, &next).unwrap(),
        added.replace("release.md", "changelog.md")
    );
}
#[test]
fn rejects_edited_or_ambiguous_owned_records() {
    let old = model(B, "debug");
    for (broken, location) in [
        (old.replace("a.vcxproj", "me.vcxproj"), A),
        (old.replace(B, A), A),
        (old.replace("EndGlobalSection\n", ""), "Section"),
        (
            old.replace("= debug|x64", "= mine|x64"),
            "SolutionConfigurationPlatforms",
        ),
    ] {
        let why = sln::merge(&old, &broken, &old).unwrap_err();
        assert!(why.contains(location), "{why}");
    }
}

#[test]
fn legacy_request_with_changed_model_is_bound_to_the_export() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let root = dunce::canonicalize(temp.path())?;
    let inventory = root.join("xmake/inventory.json");
    let mut ids = Vec::new();
    for relative in ["demo.sln", "build/rider/demo.sln"] {
        let path = root.join(relative);
        let id = request_id(Path::new(relative))?;
        let request = root.join(format!("build/rider/almond/requests/{id}.json"));
        ids.push(id);
        let old = model(B, "debug").replace('\n', "\r\n");
        assert!(baseline::Baseline::load(&root, &inventory, &path, true).is_err());
        assert!(baseline::Baseline::load(&root, &inventory, &path, false).is_ok());
        storage::publish(
            &root,
            &inventory,
            BTreeMap::from([(path.clone(), old.into_bytes()), (request, b"{}".to_vec())]),
        )?;
        fs::write(
            &path,
            format!(
                "\u{feff}{}",
                model(B, "debug").replace("EndGlobal\n", &format!("{RIDER}EndGlobal\n"))
            ),
        )?;
        assert!(
            baseline::Baseline::load(&root, &root.join("bazel/inventory.json"), &path, false)
                .is_err()
        );
        let base = baseline::Baseline::load(&root, &inventory, &path, true)?;
        let mut outputs = BTreeMap::new();
        let mut reviewed = BTreeMap::new();
        base.stage(&root, model(B, "release"), &mut outputs, &mut reviewed)?;
        storage::publish_with_baseline(&root, &inventory, outputs.clone(), &reviewed)?;
        let bytes = fs::read_to_string(&path)?;
        assert!(
            bytes.contains(RIDER) && bytes.starts_with('\u{feff}') && bytes.contains("release.md")
        );
        fs::write(&path, bytes.replace("λ", "Ω"))?;
        let cached = baseline::Baseline::load(&root, &inventory, &path, true)?;
        let receipt = root.join("receipt.json");
        let report = Report {
            solution: path.clone(),
            profiles: BTreeMap::new(),
            changed_outputs: 1,
            timing_ms: Timing {
                files: 0,
                metadata: 0,
                render_and_publish: 0,
            },
            cache: "prepared".into(),
            request: request_id(Path::new(relative))?,
            refresh_project: root.join("refresh"),
            project_files: BTreeMap::new(),
            selected_targets: BTreeSet::new(),
            compilation_database: None,
            msbuild: None,
            msbuild_mode: MsbuildMode::Native,
            vc_targets_path: None,
        };
        cache::save(
            &receipt,
            "unchanged".into(),
            cache::outputs(&outputs),
            &report,
        )?;
        let stamp = fs::metadata(&path)?.modified()?;
        let hit = cache::load(&root, &receipt, "unchanged", Some(&cached))?.unwrap();
        assert_eq!(hit.cache, "inputs-match");
        assert_eq!(hit.changed_outputs, 0);
        assert_eq!(fs::metadata(&path)?.modified()?, stamp);
        fs::write(&path, bytes.replace("a.vcxproj", "hand.vcxproj"))?;
        let base = baseline::Baseline::load(&root, &inventory, &path, true)?;
        let why = base
            .stage(
                &root,
                model(B, "release"),
                &mut BTreeMap::new(),
                &mut BTreeMap::new(),
            )
            .unwrap_err()
            .to_string();
        assert!(
            why.contains(A) && why.contains("demo.sln") && why.contains("--solution-dir"),
            "{why}"
        );
    }
    assert_ne!(ids[0], ids[1]);
    Ok(())
}

#[test]
fn export_rejects_late_save_and_unowned_siblings_before_publication() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let root = dunce::canonicalize(temp.path())?;
    let inventory = root.join("inventory.json");
    let database = root.join("compile_commands.json");
    let db_inventory = root.join("db.json");
    let latest = root.join("latest");
    let solution = root.join("demo.sln");
    let files = [
        "demo.vcxproj",
        "demo.vcxproj.filters",
        "snapshots/v1/base.sln",
        "request.json",
        "other.slnx",
    ];
    let prepare = |value: &[u8]| {
        files
            .iter()
            .map(|name| (root.join(name), value.to_vec()))
            .collect::<BTreeMap<_, _>>()
    };
    let db = |bytes: &[u8]| {
        Some(storage::Database {
            path: database.clone(),
            inventory: db_inventory.clone(),
            bytes: bytes.to_vec(),
        })
    };
    let mut original = prepare(b"old");
    original.insert(solution.clone(), ORIGINAL.as_bytes().to_vec());
    storage::publish_export(
        &root,
        &inventory,
        original,
        BTreeMap::new(),
        db(b"old"),
        &latest,
        "first",
    )?;
    let reviewed = BTreeMap::from([(PathBuf::from("demo.sln"), storage::current_hash(&solution)?)]);
    for file in [
        "demo.sln",
        "demo.vcxproj",
        "other.slnx",
        "compile_commands.json",
    ] {
        let path = root.join(file);
        let original = fs::read(&path)?;
        fs::write(&path, b"manual")?;
        let mut outputs = prepare(b"new");
        outputs.insert(solution.clone(), ORIGINAL.as_bytes().to_vec());
        let why = storage::publish_export(
            &root,
            &inventory,
            outputs,
            reviewed.clone(),
            db(b"new"),
            &latest,
            "second",
        )
        .unwrap_err();
        assert!(why.to_string().contains(file), "{why}");
        assert_eq!(fs::read(&path)?, b"manual");
        fs::write(&path, original)?;
        for (path, bytes) in prepare(b"old") {
            assert_eq!(fs::read(path)?, bytes);
        }
        assert_eq!(fs::read(&database)?, b"old");
        assert_eq!(fs::read(&latest)?, b"first");
    }
    storage::publish(
        &root,
        &db_inventory,
        BTreeMap::from([(database, b"standalone".to_vec())]),
    )?;
    Ok(())
}
