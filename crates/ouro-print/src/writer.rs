//! A function written as C or C++.

use ouro_core::Opcode;
use ouro_core::number::Number;
use ouro_tree::{
    BlockId, CallId, Callee, ExprId, ExprKind, Exprs, Intrinsic, Label, Language, Operator, Prefix,
    StmtId, StmtKind, SwitchId, Tree, Ty, Type, UNNAMED, VarId, VarName, is_unset,
};

use crate::number;
use crate::text::{fitting, quote};
use crate::ty::Kinds;

/// What the program calls what it has at an address. Each name has to be one
/// that the language can write.
pub trait Names {
    /// Write the name of the function at an address.
    fn function(&self, address: u64, out: &mut String);

    /// Write the name of what is kept at an address.
    fn global(&self, address: u64, out: &mut String);
}

/// How tightly an expression binds, the tightest first.
const PRIMARY: u8 = 0;
const UNARY: u8 = 1;
const MULTIPLY: u8 = 2;
const ADD: u8 = 3;
const SHIFT: u8 = 4;
const RELATION: u8 = 5;
const EQUALITY: u8 = 6;
const AND: u8 = 7;
const XOR: u8 = 8;
const OR: u8 = 9;
const LOGIC_AND: u8 = 10;
const LOGIC_OR: u8 = 11;
const CHOICE: u8 = 12;
const ASSIGN: u8 = 13;

/// How many levels a line is indented at most. A program can have 100,000
/// `if`s one in the other, and the blanks before them would take 20 GB.
const DEEPEST: usize = 64;

/// How many bytes of C a function may have. Of all that were seen, one has 69 MB
/// and the next one 8. A program can ask for very many more than it has itself,
/// as by a long name that it uses again and again.
pub const LONGEST: usize = 1 << 27;

const fn level_of(op: Operator) -> u8 {
    match op {
        Operator::Mul | Operator::Div | Operator::Rem => MULTIPLY,
        Operator::Add | Operator::Sub => ADD,
        Operator::Left | Operator::Right => SHIFT,
        Operator::Less | Operator::LessEqual | Operator::Greater | Operator::GreaterEqual => {
            RELATION
        }
        Operator::Equal | Operator::NotEqual => EQUALITY,
        Operator::And => AND,
        Operator::Xor => XOR,
        Operator::Or => OR,
        Operator::Both => LOGIC_AND,
        Operator::Either => LOGIC_OR,
    }
}

/// What a function is written from.
#[derive(Clone, Copy)]
pub struct Printer<'a> {
    /// The function.
    pub tree: &'a Tree,
    /// What the program calls what it has at an address.
    pub names: &'a dyn Names,
    /// The language to write.
    pub language: Language,
}

impl Printer<'_> {
    /// Write the function by this name: its heading, its variables and its
    /// statements. Once that is longer than [`LONGEST`], the rest is left out.
    pub fn write(self, name: &str, out: &mut String) {
        let mut writer = Writer {
            how: self,
            out,
            depth: 1,
        };
        writer.heading(name);
        writer.out.push_str("\n{\n");
        writer.body();
        writer.out.push_str("}\n");
    }

    /// Write the name of a variable.
    fn write_var(self, var: VarId, out: &mut String) {
        let (start, at) = match self.tree[var].name {
            VarName::Param(at) => ("param_", at),
            VarName::Local(at) => ("local_", at),
            VarName::Frame(at) => {
                out.push_str("frame_");
                // Without the `0x` that such a number has elsewhere.
                let start = out.len();
                number::hexadecimal(out, at);
                out.replace_range(start..start + 2, "");
                return;
            }
            VarName::Known(name) => {
                return out.push_str(&fitting(self.tree.texts.get(name), self.language));
            }
        };
        out.push_str(start);
        number::decimal(out, u64::from(at));
    }
}

/// Write a type.
pub fn write_type(tree: &Tree, ty: Ty, out: &mut String) {
    let (types, texts) = (&tree.types, &tree.texts);
    Kinds { types, texts }.spell(out, ty);
}

struct Writer<'a> {
    how: Printer<'a>,
    out: &'a mut String,
    depth: usize,
}

impl Writer<'_> {
    fn put(&mut self, text: &str) {
        self.out.push_str(text);
    }

    fn spell(&mut self, ty: Ty) {
        let (types, texts) = (&self.how.tree.types, &self.how.tree.texts);
        Kinds { types, texts }.spell(self.out, ty);
    }

    /// Write what `name` writes declared as a type.
    fn declare(&mut self, ty: Ty, name: impl FnOnce(&mut String)) {
        let (types, texts) = (&self.how.tree.types, &self.how.tree.texts);
        Kinds { types, texts }.declare(self.out, ty, name);
    }

    fn declare_var(&mut self, var: VarId) {
        let how = self.how;
        self.declare(how.tree[var].ty, |out| how.write_var(var, out));
    }

    fn heading(&mut self, name: &str) {
        self.declare(self.how.tree.gives, |out| out.push_str(name));
        self.put("(");
        for (index, param) in self.how.tree.params.iter().enumerate() {
            self.put(if index == 0 { "" } else { ", " });
            self.declare_var(*param);
        }
        self.put(
            match (self.how.tree.params.is_empty(), self.how.tree.takes_more) {
                (true, false) => "void)",
                (true, true) => "...)",
                (false, false) => ")",
                (false, true) => ", ...)",
            },
        );
    }

    // The statements.

    fn body(&mut self) {
        let tree = self.how.tree;
        let Some(body) = tree.body else {
            return;
        };
        let stmts = &tree[body];
        let work = stmts.iter().position(|stmt| !self.only_declares(*stmt));
        let (first, work) = stmts.split_at(work.unwrap_or(stmts.len()));
        let start = self.out.len();
        self.left_over();
        for stmt in first {
            self.stmt(*stmt, None);
        }
        if self.out.len() > start && !work.is_empty() {
            // A blank line between the declarations and the work.
            self.put("\n");
        }
        if has_goto(tree, body) {
            self.indent();
            self.put(
                "/* not structured: a jump leaves several loops or passes what comes next */\n",
            );
        }
        self.block_at(work);
    }

    /// Declare what the function reads that was in a register or on the stack
    /// when it was entered and is no parameter, each once.
    fn left_over(&mut self) {
        let tree = self.how.tree;
        // Few functions name one, and a walk takes long.
        if !tree.texts.iter().any(is_unset) {
            return;
        }
        let mut found = Vec::new();
        for expr in tree.all_exprs() {
            let (ExprKind::Name(name) | ExprKind::Outside(name)) = tree[expr].kind else {
                continue;
            };
            let text = tree.texts.get(name);
            if is_unset(text) {
                match found.iter_mut().find(|(known, _)| *known == name) {
                    Some((_, ty)) => *ty = tree[expr].ty,
                    None => found.push((name, tree[expr].ty)),
                }
            }
        }
        let mut unnamed = 0;
        for (name, ty) in found {
            let text = tree.texts.get(name);
            if let Some(index) = text.strip_prefix(UNNAMED) {
                unnamed = unnamed.max(index.parse().unwrap_or(0));
                continue;
            }
            self.indent();
            self.declare(ty, |out| out.push_str(text));
            self.put(";\n");
        }
        self.unnamed(unnamed);
    }

    /// Take so many arguments from behind those that have a name.
    fn unnamed(&mut self, count: u32) {
        let how = self.how;
        let Some(last) = how.tree.params.last().filter(|_| count > 0) else {
            return;
        };
        self.indent();
        self.put("va_list unnamed;\n");
        self.indent();
        self.put("va_start(unnamed, ");
        how.write_var(*last, self.out);
        self.put(");\n");
        for index in 1..=count {
            self.indent();
            let one = format!("uint64_t {UNNAMED}{index} = va_arg(unnamed, uint64_t);\n");
            self.put(&one);
        }
    }

    /// Whether a statement only declares: a variable with no first value, or
    /// an array, which starts as a constant where it starts as anything.
    fn only_declares(&self, stmt: StmtId) -> bool {
        let StmtKind::Local(var) = self.how.tree[stmt].kind else {
            return false;
        };
        let var = &self.how.tree[var];
        var.first.is_none() || matches!(self.how.tree.types.get(var.ty), Type::Array(..))
    }

    fn indent(&mut self) {
        for _ in 0..self.depth.min(DEEPEST) {
            self.put("    ");
        }
    }

    fn block(&mut self, block: BlockId) {
        self.depth += 1;
        self.block_at(&self.how.tree[block]);
        self.depth -= 1;
    }

    /// Write some statements, one after the other.
    fn block_at(&mut self, stmts: &[StmtId]) {
        for (index, stmt) in stmts.iter().enumerate() {
            self.stmt(*stmt, stmts.get(index + 1).copied());
        }
    }

    /// Write a statement on lines of its own. `next` is the one after it.
    fn stmt(&mut self, stmt: StmtId, next: Option<StmtId>) {
        match self.how.tree[stmt].kind {
            StmtKind::Label(label) => self.label(label, next),
            StmtKind::If(..) => self.branch(stmt),
            StmtKind::Switch(by, ways) => self.switch(by, ways),
            StmtKind::While(test, body) => {
                self.indent();
                self.put("while (");
                self.expr(test);
                self.put(")");
                self.turns(body);
                self.put("\n");
            }
            StmtKind::Do(body, test) => {
                self.indent();
                self.put("do");
                self.turns(body);
                self.put(" while (");
                self.expr(test);
                self.put(");\n");
            }
            StmtKind::For { body, .. } => {
                self.indent();
                self.put("for (");
                self.counted(stmt);
                self.put(")");
                self.turns(body);
                self.put("\n");
            }
            _ => {
                self.indent();
                self.simple(stmt);
                self.put("\n");
            }
        }
    }

    /// Write the statements of a loop in their braces, after what stands
    /// before these.
    fn turns(&mut self, body: BlockId) {
        self.put(" {\n");
        self.block(body);
        self.indent();
        self.put("}");
    }

    /// Write what stands in the brackets of a `for`.
    fn counted(&mut self, stmt: StmtId) {
        let StmtKind::For {
            first, test, step, ..
        } = self.how.tree[stmt].kind
        else {
            return;
        };
        match first.map(|first| self.how.tree[first].kind) {
            Some(StmtKind::Local(var)) => self.declaration(var),
            Some(StmtKind::Expr(expr)) => self.expr(expr),
            _ => {}
        }
        for part in [test, step] {
            self.put("; ");
            if let Some(part) = part {
                self.expr(part);
            }
        }
    }

    /// Write a statement that fits in a line, without its end.
    fn simple(&mut self, stmt: StmtId) {
        match self.how.tree[stmt].kind {
            StmtKind::Local(var) => self.declaration(var),
            StmtKind::Expr(expr) => self.expr(expr),
            StmtKind::Return(None) => self.put("return"),
            StmtKind::Return(Some(value)) => {
                self.put("return ");
                self.expr(value);
            }
            StmtKind::Break => self.put("break"),
            StmtKind::Continue => self.put("continue"),
            StmtKind::Goto(label) => {
                self.put("goto ");
                self.label_name(label);
            }
            StmtKind::Jump(to) => {
                self.put("goto *");
                self.wrap(to, UNARY);
            }
            StmtKind::Comment(text) => {
                self.put("/* ");
                self.put(self.how.tree.texts.get(text));
                return self.put(" */");
            }
            _ => unreachable!("the others have lines of their own"),
        }
        self.put(";");
    }

    /// Write the declaration of a variable, with what it starts as.
    fn declaration(&mut self, var: VarId) {
        if self.how.tree[var].constant {
            self.put("static const ");
        }
        self.declare_var(var);
        if let Some(first) = self.how.tree[var].first {
            self.put(" = ");
            self.wrap(first, ASSIGN);
        }
    }

    /// Before C23 a label stands before a statement, which a declaration is
    /// not.
    fn label(&mut self, label: Label, next: Option<StmtId>) {
        self.depth -= 1;
        self.indent();
        self.depth += 1;
        self.label_name(label);
        let next = next.map(|next| self.how.tree[next].kind);
        let alone = matches!(next, None | Some(StmtKind::Local(_)));
        self.put(if alone { ":;\n" } else { ":\n" });
    }

    fn label_name(&mut self, label: Label) {
        self.put("L");
        number::decimal(self.out, u64::from(label.0));
    }

    /// The one statement of a block, where it goes elsewhere.
    fn leaving(&self, block: BlockId) -> Option<StmtId> {
        let [stmt] = self.how.tree[block][..] else {
            return None;
        };
        let leaves = matches!(
            self.how.tree[stmt].kind,
            StmtKind::Return(_)
                | StmtKind::Break
                | StmtKind::Continue
                | StmtKind::Goto(_)
                | StmtKind::Jump(_)
        );
        leaves.then_some(stmt)
    }

    /// The test and the statement of an `if` that fits in a line.
    fn short(&self, stmt: StmtId) -> Option<(ExprId, StmtId)> {
        let StmtKind::If(test, then, other) = self.how.tree[stmt].kind else {
            return None;
        };
        let then = self.leaving(then)?;
        self.how.tree[other].is_empty().then_some((test, then))
    }

    fn branch(&mut self, mut stmt: StmtId) {
        let tree = self.how.tree;
        self.indent();
        if let Some((test, then)) = self.short(stmt) {
            self.put("if (");
            self.expr(test);
            self.put(") ");
            self.simple(then);
            return self.put("\n");
        }
        while let StmtKind::If(test, then, other) = tree[stmt].kind {
            self.put("if (");
            self.expr(test);
            self.put(") {\n");
            self.block(then);
            self.indent();
            if tree[other].is_empty() {
                break;
            }
            self.put("} else ");
            // An `if` alone in an `else` reads as one more arm of a chain.
            if let [next] = tree[other][..]
                && matches!(tree[next].kind, StmtKind::If(..))
            {
                stmt = next;
                continue;
            }
            self.put("{\n");
            self.block(other);
            self.indent();
            break;
        }
        self.put("}\n");
    }

    fn switch(&mut self, by: ExprId, ways: SwitchId) {
        let tree = self.how.tree;
        let ways = &tree[ways];
        self.indent();
        self.put("switch (");
        self.expr(by);
        self.put(") {\n");
        for arm in &ways.arms {
            for number in &arm.numbers {
                self.indent();
                self.put(if *number < 0 { "case -" } else { "case " });
                number::decimal(self.out, number.unsigned_abs() as u64);
                self.put(":\n");
            }
            self.case(arm.body);
        }
        if !tree[ways.default].is_empty() {
            self.indent();
            self.put("default:\n");
            self.case(ways.default);
        }
        self.indent();
        self.put("}\n");
    }

    /// The statements of a case, in braces where it declares a variable: a
    /// label cannot stand right before that in C, and a jump to the next one
    /// must not pass it.
    fn case(&mut self, body: BlockId) {
        let tree = self.how.tree;
        let declares = |stmt: &StmtId| matches!(tree[*stmt].kind, StmtKind::Local(_));
        if !tree[body].iter().any(declares) {
            return self.block(body);
        }
        self.depth += 1;
        self.indent();
        self.put("{\n");
        self.block(body);
        self.indent();
        self.put("}\n");
        self.depth -= 1;
    }

    // The expressions.

    /// How tightly an expression binds as it is written.
    fn level(&self, expr: ExprId) -> u8 {
        match self.how.tree[expr].kind {
            ExprKind::Const(number) => match self.how.tree[expr].ty.real_bits() {
                Some(bits @ 1..=64) if number >> (bits - 1) & 1 == 1 => UNARY,
                _ => PRIMARY,
            },
            // A named constant may be several joined with `|`.
            ExprKind::Name(name) if self.how.tree.texts.get(name).contains(" | ") => OR,
            ExprKind::Read(inner) | ExprKind::Implied(inner) => self.level(inner),
            ExprKind::Cast(_) if self.is_named_cast(expr) => PRIMARY,
            ExprKind::Address(_)
            | ExprKind::Deref(_)
            | ExprKind::Unary(..)
            | ExprKind::Cast(_)
            | ExprKind::Step { after: false, .. } => UNARY,
            ExprKind::Binary(op, ..) => level_of(op),
            ExprKind::Choose(..) => CHOICE,
            ExprKind::Assign(..) => ASSIGN,
            _ => PRIMARY,
        }
    }

    /// Whether a cast is one that C++ has a name of its own for: one to an
    /// address.
    fn is_named_cast(&self, expr: ExprId) -> bool {
        let ty = self.how.tree[expr].ty;
        self.how.language == Language::Cxx
            && matches!(self.how.tree.types.get(ty), Type::Pointer(_))
    }

    /// Write an expression, in brackets where it binds more loosely than
    /// `level`.
    fn wrap(&mut self, expr: ExprId, level: u8) {
        if self.level(expr) > level {
            self.put("(");
            self.expr(expr);
            self.put(")");
        } else {
            self.expr(expr);
        }
    }

    fn expr(&mut self, expr: ExprId) {
        if self.out.len() > LONGEST {
            return;
        }
        match self.how.tree[expr].kind {
            ExprKind::Const(_) | ExprKind::Wide(_) => self.constant(expr, false),
            ExprKind::Read(value) | ExprKind::Implied(value) => self.expr(value),
            ExprKind::Address(value) => self.prefixed("&", value),
            ExprKind::Deref(value) => self.prefixed("*", value),
            ExprKind::Unary(op, value) => self.unary(op, value),
            ExprKind::Cast(value) => self.cast(expr, value),
            ExprKind::Compound(value) => self.compound(expr, value),
            ExprKind::Binary(op, left, right) => self.binary(op, [left, right]),
            ExprKind::Assign(op, left, right) => self.assign(op, [left, right]),
            ExprKind::Element(left, right) => {
                self.wrap(left, PRIMARY);
                self.put("[");
                self.expr(right);
                self.put("]");
            }
            ExprKind::Choose(test, left, right) => {
                self.wrap(test, CHOICE - 1);
                self.put(" ? ");
                self.wrap(left, CHOICE);
                self.put(" : ");
                self.wrap(right, CHOICE);
            }
            ExprKind::Intrinsic(Intrinsic::FromBits, given) => {
                let bits = self.how.tree[expr].ty.real_bits();
                number::from_bits(self.out, bits.unwrap_or(64));
                self.listed(given);
                self.put(")");
            }
            ExprKind::Intrinsic(name, given) => self.intrinsic(name, given),
            ExprKind::Call(call) => self.call(call),
            _ => self.other(expr),
        }
    }

    /// Write an expression that is no computation of others: a name, a step,
    /// a field or a list.
    fn other(&mut self, expr: ExprId) {
        match self.how.tree[expr].kind {
            ExprKind::String(text) => quote(self.out, self.how.tree.texts.get(text)),
            ExprKind::Name(text) | ExprKind::Outside(text) => {
                self.put(self.how.tree.texts.get(text));
            }
            ExprKind::Function(address) => self.how.names.function(address, self.out),
            ExprKind::Global(address) => self.how.names.global(address, self.out),
            ExprKind::Var(var) => self.how.write_var(var, self.out),
            // Any number will do for a value nothing gave.
            ExprKind::Undefined => self.put("0 /* undefined */"),
            ExprKind::List(list) => {
                self.put("{");
                self.listed(list);
                self.put("}");
            }
            ExprKind::Step { place, down, after } => self.step(place, down, after),
            ExprKind::Member(place, text) => self.member(place, self.how.tree.texts.get(text)),
            _ => unreachable!("the others are computations"),
        }
    }

    fn prefixed(&mut self, sign: &str, value: ExprId) {
        self.put(sign);
        self.wrap(value, UNARY);
    }

    fn compound(&mut self, expr: ExprId, value: ExprId) {
        self.put("(");
        self.spell(self.how.tree[expr].ty);
        self.put("){");
        self.expr(value);
        self.put("}");
    }

    fn assign(&mut self, op: Option<Operator>, [place, value]: [ExprId; 2]) {
        self.expr(place);
        self.put(" ");
        self.put(op.map_or("", Operator::symbol));
        self.put("= ");
        self.wrap(value, ASSIGN);
    }

    fn step(&mut self, place: ExprId, down: bool, after: bool) {
        let twice = if down { "--" } else { "++" };
        if after {
            // `*p++` would step the pointer.
            self.wrap(place, PRIMARY);
            self.put(twice);
        } else {
            self.prefixed(twice, place);
        }
    }

    fn member(&mut self, base: ExprId, field: &str) {
        if let ExprKind::Deref(address) = self.how.tree[base].kind {
            self.wrap(address, PRIMARY);
            self.put("->");
        } else {
            self.wrap(base, PRIMARY);
            self.put(".");
        }
        self.put(field);
    }

    /// Write a number. A mask is written in hexadecimal.
    fn constant(&mut self, expr: ExprId, is_mask: bool) {
        let ty = self.how.tree.types.bare(self.how.tree[expr].ty);
        if ty == Ty::BOOL {
            let holds = self.how.tree.constant_of(expr) != Some(Number::ZERO);
            return self.put(if holds { "true" } else { "false" });
        }
        let number = || self.how.tree.constant_of(expr).unwrap_or_default();
        if let Some(bits) = ty.real_bits()
            && let Ok(number) = number().try_into()
        {
            return number::real(self.out, number, bits);
        }
        let signed = matches!(ty.whole(), Some((_, true)));
        if let Some(number) = self.how.tree.number_of(expr) {
            return number::whole(self.out, number, signed, is_mask);
        }
        let (number, low) = (number(), Number::from(u64::MAX));
        let part = |number: Number| u64::try_from(number & low).unwrap_or_default();
        number::wide(self.out, part(number >> 64), part(number));
    }

    fn listed(&mut self, list: Exprs) {
        for (index, expr) in self.how.tree.listed(list).iter().enumerate() {
            self.put(if index == 0 { "" } else { ", " });
            self.expr(*expr);
        }
    }

    fn binary(&mut self, op: Operator, [left, right]: [ExprId; 2]) {
        let level = level_of(op);
        let (first, second) = match level {
            // A comparison of comparisons reads like a chain, which it is not.
            RELATION | EQUALITY => (SHIFT, SHIFT),
            // These bind in ways people misread, so what is not simple is put
            // in brackets.
            SHIFT | AND | XOR | OR => (UNARY, PRIMARY),
            _ => (level, level - 1),
        };
        self.wrap(left, first);
        self.put(" ");
        self.put(op.symbol());
        self.put(" ");
        let is_mask = matches!(op, Operator::And | Operator::Or | Operator::Xor);
        if is_mask && self.how.tree.constant_of(right).is_some() {
            self.constant(right, true);
        } else {
            self.wrap(right, second);
        }
    }

    fn unary(&mut self, op: Prefix, value: ExprId) {
        self.put(match op {
            Prefix::Minus => "-",
            Prefix::Not => "~",
            Prefix::IsFalse => "!",
        });
        let start = self.out.len();
        self.wrap(value, UNARY);
        // Two minus signs together would be read as a decrement.
        if op == Prefix::Minus && self.out[start..].starts_with('-') {
            self.out.insert(start, '(');
            self.put(")");
        }
    }

    fn cast(&mut self, expr: ExprId, value: ExprId) {
        let ty = self.how.tree[expr].ty;
        if self.is_named_cast(expr) {
            self.put("reinterpret_cast<");
            self.spell(ty);
            self.put(">(");
            self.expr(value);
            return self.put(")");
        }
        self.put("(");
        self.spell(ty);
        self.put(")");
        self.wrap(value, UNARY);
    }

    fn call(&mut self, call: CallId) {
        let call = self.how.tree[call];
        match call.callee {
            Callee::Named(name) => {
                let name = fitting(self.how.tree.texts.get(name), self.how.language);
                self.put(&name);
            }
            Callee::Function(address) => self.how.names.function(address, self.out),
            Callee::Value(value) => {
                let to = self.how.tree.types.pointee(self.how.tree[value].ty);
                let is_function =
                    to.is_some_and(|to| matches!(self.how.tree.types.get(to), Type::Function(..)));
                if is_function {
                    // A pointer to a function is called as it is.
                    self.wrap(value, PRIMARY);
                } else {
                    self.put("(*");
                    self.wrap(value, UNARY);
                    self.put(")");
                }
            }
        }
        self.put("(");
        self.listed(call.arguments);
        self.put(")");
    }

    /// An operation C has no operator for: by the name `math.h` has for it,
    /// where it is one on floating-point numbers, or else by p-code's.
    fn intrinsic(&mut self, name: Intrinsic, given: Exprs) {
        let first = self.how.tree.listed(given).first();
        let first = first.map(|first| self.how.tree[*first].ty);
        if let Intrinsic::Computed(opcode) = name {
            self.computed(opcode, first);
        } else {
            self.put("as_uint");
            let bits = first.and_then(Ty::real_bits).unwrap_or(64);
            number::decimal(self.out, u64::from(bits));
        }
        self.put("(");
        self.listed(given);
        self.put(")");
    }

    fn computed(&mut self, opcode: Opcode, first: Option<Ty>) {
        if let Some(bits) = first.and_then(Ty::real_bits) {
            self.put(match opcode {
                Opcode::FloatNan => return self.put("isnan"),
                Opcode::FloatAbs => "fabs",
                Opcode::FloatSqrt => "sqrt",
                Opcode::Ceil => "ceil",
                Opcode::Floor => "floor",
                Opcode::Round => "round",
                other => other.name(),
            });
            return self.put(match bits {
                32 => "f",
                80 => "l",
                _ => "",
            });
        }
        let helper = match opcode {
            Opcode::IntCarry => "carry",
            Opcode::IntSCarry => "scarry",
            Opcode::IntSBorrow => "sborrow",
            Opcode::PopCount => "popcount",
            Opcode::LzCount => "lzcount",
            other => return self.put(other.name()),
        };
        self.put(helper);
        let bits = first.and_then(Ty::bits).unwrap_or(64);
        number::decimal(self.out, u64::from(bits));
    }
}

/// Whether anything in a block jumps to a label.
fn has_goto(tree: &Tree, block: BlockId) -> bool {
    tree[block].iter().any(|stmt| {
        matches!(tree[*stmt].kind, StmtKind::Goto(_) | StmtKind::Jump(_))
            || tree
                .blocks_of(*stmt)
                .iter()
                .any(|inner| has_goto(tree, *inner))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Nameless;

    impl Names for Nameless {
        fn function(&self, _: u64, _: &mut String) {}
        fn global(&self, _: u64, _: &mut String) {}
    }

    #[test]
    fn c_that_has_no_end_is_left_out() {
        // 200 names of a million letters.
        let mut tree = Tree::default();
        let (body, name) = (tree.block(), tree.texts.add(&"a".repeat(1 << 20)));
        for _ in 0..200 {
            let name = tree.expr(ExprKind::Name(name), Ty::INT);
            let name = tree.stmt(StmtKind::Expr(name));
            tree[body].push(name);
        }
        tree.body = Some(body);
        let mut out = String::new();
        let how = Printer {
            tree: &tree,
            names: &Nameless,
            language: Language::C,
        };
        how.write("f", &mut out);
        assert!((LONGEST + 1..LONGEST + (2 << 20)).contains(&out.len()));
    }

    #[test]
    fn a_type_can_stand_alone() {
        let mut tree = Tree::default();
        let time = tree.texts.add("tm");
        let time = tree.types.add(Type::Struct(time));
        let time = tree.types.pointer(time);
        let mut out = String::new();
        for ty in [time, Ty::unsigned(16)] {
            write_type(&tree, ty, &mut out);
            out.push(';');
        }
        assert_eq!(out, "struct tm *;uint16_t;");
    }

    #[test]
    fn arguments_without_a_name_are_taken_from_behind_the_others() {
        let mut tree = Tree::default();
        for index in 0..2 {
            let param = tree.declare(VarName::Param(index + 1), Ty::unsigned(32));
            tree.params.push(param);
        }
        tree.takes_more = true;
        let body = tree.block();
        for name in ["in_RAX", "unnamed_2"] {
            let name = tree.texts.add(name);
            let read = tree.expr(ExprKind::Name(name), Ty::unsigned(64));
            let read = tree.stmt(StmtKind::Expr(read));
            tree[body].push(read);
        }
        tree.body = Some(body);
        let mut out = String::new();
        let how = Printer {
            tree: &tree,
            names: &Nameless,
            language: Language::C,
        };
        how.write("logs", &mut out);
        let expected = "void logs(uint32_t param_1, uint32_t param_2, ...)
{
    uint64_t in_RAX;
    va_list unnamed;
    va_start(unnamed, param_2);
    uint64_t unnamed_1 = va_arg(unnamed, uint64_t);
    uint64_t unnamed_2 = va_arg(unnamed, uint64_t);

    in_RAX;
    unnamed_2;
}
";
        assert_eq!(out, expected);
    }

    #[test]
    fn what_stands_very_deep_is_indented_no_further() {
        // 1,000 loops, each in the one before it.
        let mut tree = Tree::default();
        let mut body = tree.block();
        for _ in 0..1_000 {
            let test = tree.expr(ExprKind::Const(1), Ty::INT);
            let looped = tree.stmt(StmtKind::While(test, body));
            body = tree.block();
            tree[body].push(looped);
        }
        tree.body = Some(body);
        let mut out = String::new();
        let how = Printer {
            tree: &tree,
            names: &Nameless,
            language: Language::C,
        };
        how.write("deep", &mut out);
        let blanks = |line: &str| line.len() - line.trim_start().len();
        assert_eq!(
            out.lines().filter(|line| line.contains("while")).count(),
            1_000
        );
        assert_eq!(out.lines().map(blanks).max(), Some(4 * DEEPEST));
    }

    #[test]
    fn what_a_wide_constant_is_written_as_is_for_its_type_to_say() {
        let written = |ty| {
            let mut tree = Tree::default();
            let number = tree.constant(Number::from(0x3fff_c000_0000_0000_0000_u128), ty);
            let mut out = String::new();
            let mut writer = Writer {
                how: Printer {
                    tree: &tree,
                    names: &Nameless,
                    language: Language::C,
                },
                out: &mut out,
                depth: 0,
            };
            writer.constant(number, false);
            out
        };
        assert_eq!(written(Ty::real(80)), "1.5L");
        let whole = "((uint128_t)0x3fff << 64 | 0xc000000000000000)";
        assert_eq!(written(Ty::unsigned(128)), whole);
    }
}
