use super::Result;
use clap::{Args, Subcommand};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;

#[derive(Args)]
pub struct Options {
    /// Restrict the catalog to this category.
    #[arg(long)]
    category: Option<String>,
    /// Include entries without qualification evidence.
    #[arg(long)]
    include_unverified: bool,
    #[command(subcommand)]
    action: Option<Command>,
}

#[derive(Subcommand)]
enum Command {
    /// Show evidence and reported versions for one entry.
    Show {
        /// Name or alias of the dependency.
        name: String,
    },
}

#[derive(Deserialize, Serialize)]
struct Entry {
    name: String,
    category: String,
    level: String,
    role: String,
    status: String,
    source: String,
    versions: Vec<String>,
    evidence: String,
    reports: Vec<String>,
    aliases: Vec<String>,
}

pub fn execute(options: Options) -> Result<Value> {
    let rows: Vec<Entry> = serde_json::from_str(include_str!(
        "../../../../resources/config/dependency-catalog.json"
    ))?;
    if let Some(Command::Show { name }) = options.action {
        let query = name.to_lowercase();
        let mut matches = rows.into_iter().filter(|row| {
            row.name.to_lowercase() == query
                || row
                    .aliases
                    .iter()
                    .any(|alias| alias.to_lowercase() == query)
        });
        if let Some(entry) = matches.next()
            && matches.next().is_none()
        {
            return Ok(serde_json::to_value(entry)?);
        }
        return Err(format!("no unique catalog entry for {name:?}; run deps catalog").into());
    }
    let mut groups = BTreeMap::<String, Vec<Entry>>::new();
    for row in rows {
        if options
            .category
            .as_ref()
            .is_none_or(|name| name == &row.category)
            && (options.include_unverified || row.level != "unverified")
        {
            groups.entry(row.category.clone()).or_default().push(row);
        }
    }
    if groups.is_empty()
        && let Some(category) = options.category
    {
        return Err(format!("no matching catalog entries in category {category:?}").into());
    }
    Ok(serde_json::to_value(groups)?)
}
