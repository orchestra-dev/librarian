use std::{env, fs, path::PathBuf};

fn main() {
    println!("cargo::rerun-if-changed=build-input.txt");
    let input = fs::read_to_string("build-input.txt").unwrap();
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let value: u8 = input.trim().parse().unwrap();
    fs::write(out.join("generated.rs"), format!("const GENERATED: u8 = {value};\n")).unwrap();
}
