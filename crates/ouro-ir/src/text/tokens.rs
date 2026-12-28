//! The words and signs a text is made of.

use std::fmt;
use std::str::Bytes;

use logos::{Lexer, Logos};

/// One word or sign. Blanks and comments are passed over.
#[derive(Logos, Clone, Debug, PartialEq, Eq)]
#[logos(error = &'static str)]
#[logos(skip r"\s+")]
#[logos(skip(r"//[^\n]*", allow_greedy = true))]
pub(super) enum Token<'a> {
    /// A value: `%name`.
    #[regex(r"%[0-9A-Za-z_$.]+")]
    Value(&'a str),
    /// A block: `^name`.
    #[regex(r"\^[0-9A-Za-z_$.]+")]
    Block(&'a str),
    /// A function: `@name`.
    #[regex(r"@[0-9A-Za-z_$.]+")]
    Symbol(&'a str),
    /// What a dialect's own attribute begins with: `#name`. After a value,
    /// `#1` is one of several results.
    #[regex(r"#[0-9A-Za-z_$.]+")]
    Hash(&'a str),
    /// Any other name: of an operation, a property or a type.
    #[regex(r"[A-Za-z_$][0-9A-Za-z_$.]*")]
    Word(&'a str),
    /// A whole number.
    #[regex(r"-?[0-9]+")]
    Whole(&'a str),
    /// A number in another form: a fraction, or one in hexadecimal.
    #[regex(r"-?[0-9]+[.ex][0-9A-Za-z_.+-]*")]
    OtherNumber(&'a str),
    /// What is in quotes, with each escape as what it stands for.
    #[regex(r#""([^"\\]|\\.)*""#, unquoted)]
    #[token("\"", |_| Err("a text without an end"))]
    Text(String),
    /// An arrow, a bracket, a comma, or whatever else there is.
    #[token("->")]
    #[regex(".", priority = 0)]
    Sign(&'a str),
}

impl fmt::Display for Token<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Value(text)
            | Self::Block(text)
            | Self::Symbol(text)
            | Self::Hash(text)
            | Self::Word(text)
            | Self::Whole(text)
            | Self::OtherNumber(text)
            | Self::Sign(text) => f.write_str(text),
            Self::Text(text) => write!(f, "{text:?}"),
        }
    }
}

fn unquoted<'a>(lexer: &mut Lexer<'a, Token<'a>>) -> Result<String, &'static str> {
    let quoted = lexer.slice();
    let mut left = quoted[1..quoted.len() - 1].bytes();
    let mut bytes = Vec::new();
    while let Some(byte) = left.next() {
        bytes.push(match byte {
            b'\\' => escaped(&mut left).ok_or("an escape that is none")?,
            plain => plain,
        });
    }
    String::from_utf8(bytes).map_err(|_| "a text that is no UTF-8")
}

/// The byte that what follows a backslash stands for.
fn escaped(left: &mut Bytes<'_>) -> Option<u8> {
    let digit = |byte: u8| char::from(byte).to_digit(16);
    Some(match left.next()? {
        b'n' => b'\n',
        b't' => b'\t',
        plain @ (b'\\' | b'"') => plain,
        high => (digit(high)? * 16 + digit(left.next()?)?) as u8,
    })
}
