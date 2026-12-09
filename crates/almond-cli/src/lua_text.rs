use serde_json::Value;
use std::fmt::Write;

pub fn quoted(text: &str) -> String {
    let mut output = String::new();
    push_string(&mut output, text);
    output
}

pub fn push_string(lua: &mut String, text: &str) {
    lua.push('"');
    for ch in text.chars() {
        match ch {
            '\\' => lua.push_str("\\\\"),
            '"' => lua.push_str("\\\""),
            '\n' => lua.push_str("\\n"),
            '\r' => lua.push_str("\\r"),
            '\t' => lua.push_str("\\t"),
            control if control.is_ascii_control() => {
                write!(lua, "\\{:03}", control as u32).expect("writing to a string cannot fail");
            }
            plain => lua.push(plain),
        }
    }
    lua.push('"');
}

pub fn push_value(lua: &mut String, value: &Value, indent: usize) {
    match value {
        Value::Null => lua.push_str("nil"),
        Value::Bool(value) => lua.push_str(if *value { "true" } else { "false" }),
        Value::Number(value) => lua.push_str(&value.to_string()),
        Value::String(value) => push_string(lua, value),
        Value::Array(values) => {
            lua.push_str("{ ");
            for (index, item) in values.iter().enumerate() {
                if index > 0 {
                    lua.push_str(", ");
                }
                push_value(lua, item, indent);
            }
            lua.push_str(" }");
        }
        Value::Object(object) => {
            lua.push('{');
            for (key, value) in object.iter().filter(|(_, row)| !row.is_null()) {
                lua.push('\n');
                lua.extend(std::iter::repeat_n(' ', indent + 4));
                lua.push('[');
                push_string(lua, key);
                lua.push_str("] = ");
                push_value(lua, value, indent + 4);
                lua.push(',');
            }
            lua.push('\n');
            lua.extend(std::iter::repeat_n(' ', indent));
            lua.push('}');
        }
    }
}
