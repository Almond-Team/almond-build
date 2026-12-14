use crate::process::CommandOutput;
use std::fs::File;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::Path;

const MAX_LINE_BYTES: u64 = 64 * 1024;

pub(crate) fn report(output: &CommandOutput, directory: &Path) {
    let mut stderr = io::stderr().lock();
    for path in [&output.stdout, &output.stderr] {
        let result = File::open(path)
            .and_then(|file| write_diagnostics(BufReader::new(file), directory, &mut stderr));
        if let Err(error) = result {
            let _ = writeln!(stderr, "Almond could not read {}: {error}", path.display());
        }
    }
}

fn write_diagnostics(
    mut input: impl BufRead,
    directory: &Path,
    output: &mut impl Write,
) -> io::Result<()> {
    let mut line = Vec::new();
    loop {
        line.clear();
        if (&mut input)
            .take(MAX_LINE_BYTES)
            .read_until(b'\n', &mut line)?
            == 0
        {
            return Ok(());
        }
        if line.len() as u64 == MAX_LINE_BYTES && !line.ends_with(b"\n") {
            input.skip_until(b'\n')?;
            continue;
        }
        if let Some(text) = crate::output::diagnostic::safe_line(&line)
            && let Some(message) = diagnostic(&text, directory)
        {
            writeln!(output, "{message}")?;
        }
    }
}

pub(crate) fn diagnostic(line: &str, directory: &Path) -> Option<String> {
    let (location, message) = line.split_once(": ")?;
    let category = message.split_once(':')?.0;
    if !["error", "fatal error", "warning", "note"]
        .iter()
        .any(|kind| {
            category == *kind
                || category
                    .strip_prefix(kind)
                    .is_some_and(|s| s.starts_with(' '))
        })
    {
        return None;
    }
    // MSBuild accepts file(line,column) for both MSVC and clang diagnostics.
    let (file, position) = if let Some(location) = location.strip_suffix(')') {
        location.rsplit_once('(')?
    } else if let Some((file_and_line, column)) = location.rsplit_once(':') {
        let (file, line) = file_and_line.rsplit_once(':')?;
        return at_file(directory, file, &format!("{line},{column}"), message);
    } else {
        // Linker and driver diagnostics can have a tool name without a source file.
        return Some(line.to_owned());
    };
    at_file(directory, file, position, message)
}

fn at_file(directory: &Path, file: &str, position: &str, message: &str) -> Option<String> {
    if !position
        .split(',')
        .all(|number| number.parse::<u32>().is_ok())
    {
        return None;
    }
    let path = directory.join(file.trim_matches('"'));
    let path = dunce::canonicalize(&path)
        .or_else(|_| std::path::absolute(&path))
        .unwrap_or(path);
    Some(format!("{}({position}): {message}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renders_msvc_and_clang_locations_and_preserves_linker_codes() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("source (test).cpp");
        File::create(&path).unwrap();
        let path = dunce::canonicalize(&path).unwrap();
        let report = b"xmake: building target\n\
            source (test).cpp(4): warning C4996: deprecated\r\n\
            source (test).cpp:7:2: error: invalid operand\n\
            LINK : fatal error LNK1104: cannot open file\n";
        let mut output = Vec::new();
        write_diagnostics(report.as_slice(), directory.path(), &mut output).unwrap();
        assert_eq!(
            String::from_utf8(output).unwrap(),
            format!(
                "{0}(4): warning C4996: deprecated\n{0}(7,2): error: invalid operand\n\
                 LINK : fatal error LNK1104: cannot open file\n",
                path.display(),
            )
        );
    }
}
