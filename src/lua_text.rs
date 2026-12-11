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
