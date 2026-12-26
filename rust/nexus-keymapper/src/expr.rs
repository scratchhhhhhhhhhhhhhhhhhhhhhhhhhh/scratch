//! Visibility and enable conditions.
//!
//! A profile gates controls on what the game is showing: an `EnableCondition` of
//! `(WiFi1 || WiFi2) && !Bag1` means "only when one of the WiFi icons is on
//! screen and the bag icon is not". The grammar is small on purpose:
//!
//! ```text
//! expr    := or
//! or      := and ( "||" and )*
//! and     := unary ( "&&" unary )*
//! unary   := "!" unary | "(" expr ")" | ident
//! ident   := [A-Za-z0-9_.:-]+      (an ImageId)
//! ```
//!
//! An empty condition is true, which is the common case: most controls are
//! always available.

use std::fmt;

/// A parsed condition tree.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Expr {
    /// An empty condition: always true.
    True,
    Ident(String),
    Not(Box<Expr>),
    And(Box<Expr>, Box<Expr>),
    Or(Box<Expr>, Box<Expr>),
}

/// A parse failure, with the offset where it went wrong.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParseError {
    pub offset: usize,
    pub message: String,
}

impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} at offset {}", self.message, self.offset)
    }
}

impl std::error::Error for ParseError {}

/// Parse a condition. An empty (or whitespace-only) string is `Expr::True`.
pub fn parse(text: &str) -> Result<Expr, ParseError> {
    let bytes = text.as_bytes();
    let mut p = Parser { text, bytes, pos: 0 };
    if text.trim().is_empty() {
        return Ok(Expr::True);
    }
    let expr = p.parse_or()?;
    p.skip_space();
    if p.pos != bytes.len() {
        return Err(p.error("trailing input"));
    }
    Ok(expr)
}

/// Parse a condition, treating a malformed one as `true`.
///
/// A control with a condition this parser cannot read should still be usable;
/// refusing the whole profile over one expression would be worse.
pub fn parse_lossy(text: &str) -> Expr {
    parse(text).unwrap_or(Expr::True)
}

struct Parser<'a> {
    text: &'a str,
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> Parser<'a> {
    fn error(&self, message: &str) -> ParseError {
        ParseError { offset: self.pos, message: message.to_string() }
    }

    fn skip_space(&mut self) {
        while self.pos < self.bytes.len() && self.bytes[self.pos].is_ascii_whitespace() {
            self.pos += 1;
        }
    }

    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.pos).copied()
    }

    fn eat(&mut self, token: &str) -> bool {
        self.skip_space();
        if self.text[self.pos..].starts_with(token) {
            self.pos += token.len();
            true
        } else {
            false
        }
    }

    fn parse_or(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_and()?;
        loop {
            if self.eat("||") {
                let right = self.parse_and()?;
                left = Expr::Or(Box::new(left), Box::new(right));
            } else {
                return Ok(left);
            }
        }
    }

    fn parse_and(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_unary()?;
        loop {
            if self.eat("&&") {
                let right = self.parse_unary()?;
                left = Expr::And(Box::new(left), Box::new(right));
            } else {
                return Ok(left);
            }
        }
    }

    fn parse_unary(&mut self) -> Result<Expr, ParseError> {
        self.skip_space();
        // `!` is unary negation; `!=` never appears in this grammar, so a bare
        // `!` is unambiguous.
        if self.peek() == Some(b'!') {
            self.pos += 1;
            let inner = self.parse_unary()?;
            return Ok(Expr::Not(Box::new(inner)));
        }
        if self.eat("(") {
            let inner = self.parse_or()?;
            if !self.eat(")") {
                return Err(self.error("expected ')'"));
            }
            return Ok(inner);
        }
        self.parse_ident()
    }

    fn parse_ident(&mut self) -> Result<Expr, ParseError> {
        self.skip_space();
        let start = self.pos;
        while let Some(b) = self.peek() {
            let ok = b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b':' | b'-' | b'+');
            if !ok {
                break;
            }
            self.pos += 1;
        }
        if self.pos == start {
            return Err(self.error("expected an image name"));
        }
        Ok(Expr::Ident(self.text[start..self.pos].to_string()))
    }
}

/// What the expression needs to know about the game's screen.
pub trait ImageStateProvider {
    /// Whether the template `image_id` is currently matched.
    fn is_visible(&self, image_id: &str) -> bool;
}

/// Reports every image as visible. The default, so an expression never hides a
/// control just because no matcher is wired up yet.
pub struct AllVisible;

impl ImageStateProvider for AllVisible {
    fn is_visible(&self, _image_id: &str) -> bool {
        true
    }
}

/// Reports no image as visible.
pub struct NoneVisible;

impl ImageStateProvider for NoneVisible {
    fn is_visible(&self, _image_id: &str) -> bool {
        false
    }
}

/// A fixed set of visible images, for tests and for the studio's preview.
pub struct VisibleSet(pub std::collections::BTreeSet<String>);

impl VisibleSet {
    pub fn new<I, S>(names: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        Self(names.into_iter().map(Into::into).collect())
    }
}

impl ImageStateProvider for VisibleSet {
    fn is_visible(&self, image_id: &str) -> bool {
        self.0.contains(image_id)
    }
}

impl Expr {
    /// Evaluate against a provider.
    pub fn eval(&self, provider: &dyn ImageStateProvider) -> bool {
        match self {
            Expr::True => true,
            Expr::Ident(name) => provider.is_visible(name),
            Expr::Not(inner) => !inner.eval(provider),
            Expr::And(a, b) => a.eval(provider) && b.eval(provider),
            Expr::Or(a, b) => a.eval(provider) || b.eval(provider),
        }
    }

    /// Evaluate condition text, with an empty string meaning true.
    pub fn eval_text(text: &str, provider: &dyn ImageStateProvider) -> bool {
        parse_lossy(text).eval(provider)
    }

    /// Every image name the expression mentions, so the studio can show which
    /// triggers a control depends on.
    pub fn identifiers(&self) -> Vec<String> {
        let mut out = Vec::new();
        self.collect(&mut out);
        out
    }

    fn collect(&self, out: &mut Vec<String>) {
        match self {
            Expr::True => {}
            Expr::Ident(n) => {
                if !out.contains(n) {
                    out.push(n.clone())
                }
            }
            Expr::Not(i) => i.collect(out),
            Expr::And(a, b) | Expr::Or(a, b) => {
                a.collect(out);
                b.collect(out);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn vis(names: &[&str]) -> VisibleSet {
        VisibleSet::new(names.iter().copied())
    }

    #[test]
    fn empty_is_true() {
        assert_eq!(parse("").unwrap(), Expr::True);
        assert!(parse("   ").unwrap().eval(&NoneVisible));
    }

    #[test]
    fn precedence_not_then_and_then_or() {
        // `a || b && c` must group as `a || (b && c)`.
        let e = parse("a || b && c").unwrap();
        assert_eq!(
            e,
            Expr::Or(
                Box::new(Expr::Ident("a".into())),
                Box::new(Expr::And(
                    Box::new(Expr::Ident("b".into())),
                    Box::new(Expr::Ident("c".into()))
                ))
            )
        );
        assert!(e.eval(&vis(&["a"])));
        assert!(!e.eval(&vis(&["b"])));
        assert!(e.eval(&vis(&["b", "c"])));
    }

    #[test]
    fn the_documented_expression_evaluates() {
        let text = "(WiFi1 || WiFi2 || WiFi3) && !(ThumbsUp1 || (ThumbsUp2 && !Bag1)) && RShoot";
        let e = parse(text).unwrap();
        // WiFi on, no thumbs, shooting: visible.
        assert!(e.eval(&vis(&["WiFi1", "RShoot"])));
        // A thumbs-up icon hides it.
        assert!(!e.eval(&vis(&["WiFi1", "RShoot", "ThumbsUp1"])));
        // ...unless the bag icon is also up and the second thumbs is the one on.
        assert!(e.eval(&vis(&["WiFi1", "RShoot", "ThumbsUp2", "Bag1"])));
        assert!(!e.eval(&vis(&["WiFi1", "RShoot", "ThumbsUp2"])));
        // No WiFi and no shooting mode: hidden.
        assert!(!e.eval(&vis(&["RShoot"])));
        assert_eq!(e.identifiers().len(), 7);
    }

    #[test]
    fn malformed_conditions_fall_back_to_true() {
        assert_eq!(parse_lossy("a &&"), Expr::True);
        assert_eq!(parse_lossy("(a"), Expr::True);
        assert!(parse("a b").is_err());
    }
}
