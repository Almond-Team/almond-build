//! Match only records present in Almond's previous export. Keep the actual lines
//! (including their terminators) for everything the user or editor supplied.
use std::collections::{BTreeMap, BTreeSet};

type Result<T> = std::result::Result<T, String>;

#[derive(Clone, Debug, Eq, Ord, PartialEq, PartialOrd)]
enum Key {
    Document,
    Global,
    Project(String),
    Section(String),
    Entry(String),
    Other,
}

#[derive(Debug)]
struct Block<'a> {
    key: Key,
    line: &'a str,
    children: Vec<Block<'a>>,
    end: &'a str,
}

fn guid(text: &str) -> Result<String> {
    let value = text.trim().trim_matches('"');
    if value.len() != 38
        || !value.starts_with('{')
        || !value.ends_with('}')
        || !value[1..37].bytes().enumerate().all(|(i, b)| {
            if matches!(i, 8 | 13 | 18 | 23) {
                b == b'-'
            } else {
                b.is_ascii_hexdigit()
            }
        })
    {
        return Err(format!("invalid project GUID {value:?}"));
    }
    Ok(value.to_ascii_uppercase())
}

fn managed_section(name: &str) -> bool {
    matches!(
        name,
        "SolutionConfigurationPlatforms"
            | "ProjectConfigurationPlatforms"
            | "NestedProjects"
            | "SolutionItems"
            | "ProjectDependencies"
    )
}

impl<'a> Block<'a> {
    fn parse(text: &'a str) -> Result<Self> {
        let mut lines = text.trim_start_matches('\u{feff}').split_inclusive('\n');
        let header = lines.next().ok_or("empty solution")?;
        if !header
            .trim()
            .starts_with("Microsoft Visual Studio Solution File, Format Version ")
        {
            return Err("unrecognized solution header".into());
        }
        let doc = Self::read(Key::Document, header, "", &mut lines)?;
        if !doc.children.iter().any(|b| b.key == Key::Global) {
            return Err("missing Global block".into());
        }
        Ok(doc)
    }

    fn read(
        key: Key,
        line: &'a str,
        terminator: &str,
        lines: &mut impl Iterator<Item = &'a str>,
    ) -> Result<Self> {
        let mut block = Self {
            key,
            line,
            children: Vec::new(),
            end: "",
        };
        let mut seen = BTreeSet::new();
        while let Some(raw) = lines.next() {
            let text = raw.trim();
            if !terminator.is_empty() && text == terminator {
                block.end = raw;
                return Ok(block);
            }
            let (key, end) = match &block.key {
                Key::Document if text == "Global" => (Key::Global, "EndGlobal"),
                Key::Document if text.starts_with("Project(") => {
                    let (_, id) = text.rsplit_once(',').ok_or("invalid Project declaration")?;
                    (Key::Project(guid(id)?), "EndProject")
                }
                Key::Global | Key::Project(_)
                    if text.starts_with("GlobalSection(")
                        || text.starts_with("ProjectSection(") =>
                {
                    let (prefix, end) = if block.key == Key::Global {
                        ("GlobalSection(", "EndGlobalSection")
                    } else {
                        ("ProjectSection(", "EndProjectSection")
                    };
                    let (name, phase) = text
                        .strip_prefix(prefix)
                        .and_then(|s| s.split_once(')'))
                        .ok_or_else(|| format!("invalid section {text}"))?;
                    if name.is_empty() || !phase.trim().starts_with('=') {
                        return Err(format!("invalid section {text}"));
                    }
                    (Key::Section(name.into()), end)
                }
                _ if matches!(
                    text,
                    "EndGlobal"
                        | "EndProject"
                        | "EndGlobalSection"
                        | "EndProjectSection"
                        | "Global"
                ) || text.starts_with("Project(")
                    || text.starts_with("ProjectSection(")
                    || text.starts_with("GlobalSection(") =>
                {
                    return Err(format!("unexpected {text} in {:?}", block.key));
                }
                Key::Section(name) if managed_section(name) && !text.starts_with(['#', ';']) => {
                    let pair = if name == "SolutionItems" {
                        text.split_once(" = ").or_else(|| text.split_once('='))
                    } else {
                        text.split_once('=')
                    };
                    match pair {
                        Some((k, _)) => (Key::Entry(k.trim().to_ascii_uppercase()), ""),
                        None => (Key::Other, ""),
                    }
                }
                _ => (Key::Other, ""),
            };
            let child = if end.is_empty() {
                Self {
                    key,
                    line: raw,
                    children: Vec::new(),
                    end: "",
                }
            } else {
                Self::read(key, raw, end, lines)?
            };
            if child.key != Key::Other && !seen.insert(child.key.clone()) {
                return Err(format!("duplicate {:?} in {:?}", child.key, block.key));
            }
            block.children.push(child);
        }
        if terminator.is_empty() {
            Ok(block)
        } else {
            Err(format!("missing {terminator} for {:?}", block.key))
        }
    }

    fn index(&self) -> BTreeMap<&Key, &Self> {
        self.children
            .iter()
            .filter(|row| row.key != Key::Other)
            .map(|row| (&row.key, row))
            .collect()
    }

    fn emit(&self, out: &mut String, eol: Option<&str>) {
        write_line(out, self.line, eol);
        for child in &self.children {
            child.emit(out, eol);
        }
        write_line(out, self.end, eol);
    }

    fn matches_line(&self, other: &Self) -> bool {
        let a = self.line.trim();
        let b = other.line.trim();
        if a == b {
            return true;
        }
        match &self.key {
            Key::Document => true,
            Key::Entry(_) | Key::Section(_) => {
                let value = |s: &str| s.split_once('=').map(|(_, v)| v.trim().to_owned());
                let (Some(a), Some(b)) = (value(a), value(b)) else {
                    return false;
                };
                a == b || (a.starts_with('{') && a.eq_ignore_ascii_case(&b))
            }
            Key::Project(_) => {
                // Preserve whitespace and GUID case without folding a path or name.
                let fields = |s: &str| {
                    s.split('"')
                        .enumerate()
                        .map(|(i, part)| match i {
                            1 | 7 => part.to_ascii_uppercase(),
                            0 | 2 | 4 | 6 | 8 => part.replace([' ', '\t'], ""),
                            _ => part.to_owned(),
                        })
                        .collect::<Vec<_>>()
                };
                fields(a) == fields(b)
            }
            _ => false,
        }
    }

    fn merge(&self, old: &Self, next: Option<&Self>, out: &mut String) -> Result<()> {
        let eol = if self.line.ends_with("\r\n") {
            "\r\n"
        } else {
            "\n"
        };
        if let Some(new) = next.filter(|new| !self.matches_line(new)) {
            if !self.matches_line(old) {
                return Err(format!("edited {:?}", self.key));
            }
            out.push_str(&self.line[..self.line.len() - self.line.trim_start().len()]);
            write_line(out, new.line.trim_start(), Some(eol));
        } else if next.is_some() {
            out.push_str(self.line);
        } else if !self.matches_line(old) {
            return Err(format!("edited {:?}", self.key));
        }
        let mut previous = old.index();
        let mut desired = next.map(Self::index).unwrap_or_default();
        let mut insertions = Vec::new();
        if let Some(new) = next {
            let current = self.index();
            for row in &new.children {
                if row.key != Key::Other && !current.contains_key(&row.key) {
                    if previous.contains_key(&row.key) {
                        return Err(format!("deleted {:?} in {:?}", row.key, self.key));
                    }
                    insertions.push(row);
                }
            }
        }
        for row in &self.children {
            if row.key == Key::Global {
                for addition in insertions.drain(..) {
                    addition.emit(out, Some(eol));
                }
            }
            let wanted = desired.remove(&row.key);
            if let Some(base) = previous.remove(&row.key) {
                // A shared section may outlive its last generated entry.
                let empty;
                let wanted = if wanted.is_none()
                    && next.is_some()
                    && matches!(row.key, Key::Section(_))
                    && {
                        let entries = base.index();
                        row.children
                            .iter()
                            .any(|entry| !entries.contains_key(&entry.key))
                    } {
                    empty = Self {
                        key: base.key.clone(),
                        line: base.line,
                        children: Vec::new(),
                        end: base.end,
                    };
                    Some(&empty)
                } else {
                    wanted
                };
                row.merge(base, wanted, out)
                    .map_err(|why| format!("{:?}: {why}", self.key))?;
            } else if let Some(new) = wanted
                && let Key::Section(name) = &row.key
                && managed_section(name)
            {
                let empty = Self {
                    key: row.key.clone(),
                    line: new.line,
                    children: Vec::new(),
                    end: new.end,
                };
                row.merge(&empty, Some(new), out)?;
            } else if wanted.is_some() || next.is_none() {
                return Err(format!(
                    "cannot preserve external {:?} in {:?}",
                    row.key, self.key
                ));
            } else {
                row.emit(out, None);
            }
        }
        for addition in insertions {
            addition.emit(out, Some(eol));
        }
        if next.is_some() {
            out.push_str(self.end);
        }
        Ok(())
    }
}

fn write_line(out: &mut String, line: &str, eol: Option<&str>) {
    if let Some(eol) = eol
        && !line.is_empty()
    {
        out.push_str(line.trim_end_matches(['\r', '\n']));
        out.push_str(eol);
    } else {
        out.push_str(line);
    }
}

pub(super) fn merge(previous: &str, current: &str, desired: &str) -> Result<String> {
    let base = Block::parse(previous)?;
    let document = Block::parse(current)?;
    let new = Block::parse(desired)?;
    let mut out = String::with_capacity(current.len());
    if current.starts_with('\u{feff}') {
        out.push('\u{feff}');
    }
    document.merge(&base, Some(&new), &mut out)?;
    let after = Block::parse(&out)?;
    let remaining = after.index();
    let uppercase = std::cell::LazyCell::new(|| out.to_ascii_uppercase());
    for row in &base.children {
        if let Key::Project(id) = &row.key
            && !remaining.contains_key(&row.key)
            && uppercase.contains(id)
        {
            return Err(format!("external reference to removed project {id}"));
        }
    }
    Ok(out)
}

pub(super) fn legacy(text: &str, expected: &str) -> Result<String> {
    let mut doc = Block::parse(text)?;
    if blake3::hash(text.as_bytes()).to_hex().as_str() == expected {
        return Ok(text.to_owned());
    }
    for global in &mut doc.children {
        if global.key == Key::Global {
            global
                .children
                .retain(|row| !matches!(&row.key,Key::Section(name) if !managed_section(name)));
        }
    }
    let mut canonical = String::new();
    doc.emit(&mut canonical, Some("\r\n"));
    if blake3::hash(canonical.as_bytes()).to_hex().as_str() != expected {
        return Err("cannot verify original solution against its inventory".into());
    }
    Ok(canonical)
}

pub(super) fn validate(text: &str) -> Result<()> {
    Block::parse(text).map(|_| ())
}
