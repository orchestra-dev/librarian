#[cfg(feature = "discount")]
#[path = "discount.rs"]
mod pricing;
#[cfg(not(feature = "discount"))]
#[path = "standard.rs"]
mod pricing;

#[cfg(target_feature = "sse4.2")]
#[path = "sse42.rs"]
mod target;
#[cfg(not(target_feature = "sse4.2"))]
#[path = "baseline.rs"]
mod target;

macro_rules! macro_input {
    () => {
        *include_bytes!("macro-input.txt").first().unwrap()
    };
}

include!(concat!(env!("OUT_DIR"), "/generated.rs"));

pub fn total() -> u8 {
    pricing::price() + target::adjustment() + macro_input!() - b'0' + GENERATED
}

#[test]
fn standard_total() {
    assert_eq!(total(), 7);
}
