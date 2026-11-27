// Embeds the solc-compiled bytecode into the binary so `deploy` stays in
// sync with contracts/build.json (regenerate that with bin/solc).
use std::{env, fs, path::Path};

fn main() {
    println!("cargo:rerun-if-changed=contracts/build.json");
    let raw = fs::read_to_string("contracts/build.json")
        .expect("contracts/build.json missing — run bin/solc first");
    let v: serde_json::Value = serde_json::from_str(&raw).unwrap();
    let c = &v["contracts"];

    let token_bin = c["contracts/MockToken.sol:MockToken"]["bin"]
        .as_str()
        .expect("MockToken bin");
    let pool_bin = c["contracts/MiniPool.sol:MiniPool"]["bin"]
        .as_str()
        .expect("MiniPool bin");

    let out = format!(
        "pub const MOCKTOKEN_BIN: &str = \"{token_bin}\";\n\
         pub const MINIPOOL_BIN: &str = \"{pool_bin}\";\n"
    );
    let dest = Path::new(&env::var("OUT_DIR").unwrap()).join("bytecode.rs");
    fs::write(dest, out).unwrap();
}
