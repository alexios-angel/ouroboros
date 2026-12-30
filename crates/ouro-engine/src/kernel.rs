//! The services that a program asks the kernel for.

use ouro_core::number::Number;
use ouro_ir::Userop;
use ouro_sleigh::pcode::Varnode;
use rustc_hash::FxHashMap;
use serde::Deserialize;

use crate::target::Written;

/// How a program asks the kernel for a service, and which ones there are.
#[derive(Deserialize)]
pub(crate) struct Kernel {
    /// The numbers of the operations that enter the kernel, among those that
    /// only the language knows.
    entries: Vec<u64>,
    /// The register with the number of the service.
    number: Written,
    /// The registers with what the service takes.
    arguments: Vec<Written>,
    /// The register that the answer comes back in.
    result: Written,
    /// What each service is called and how many arguments it takes, by its
    /// number.
    services: FxHashMap<u64, (String, usize)>,
}

const fn varnode((space, offset, size): Written) -> Varnode {
    Varnode {
        space,
        size,
        offset,
    }
}

impl Kernel {
    /// Whether the operation of this number enters the kernel.
    pub fn is_entered_by(&self, operation: u64) -> bool {
        self.entries.contains(&operation)
    }

    /// The register with the number of the service.
    pub const fn number(&self) -> Varnode {
        varnode(self.number)
    }

    /// The register that the answer comes back in.
    pub const fn result(&self) -> Varnode {
        varnode(self.result)
    }

    /// The call that stands for a service. The kernel says what went wrong by a
    /// number below nought, and the function of the C library with the same name
    /// does not, so the two are called differently. A service that has no name,
    /// or whose number nobody knows, is asked for by the number, with everything
    /// a service can take.
    pub fn service(&self, number: Option<Number>) -> Userop {
        let number = number.and_then(|number| u64::try_from(number).ok());
        let known = number.and_then(|number| self.services.get(&number));
        let arguments = self.arguments.iter().copied().map(varnode);
        let (label, taken) = if let Some((name, count)) = known {
            (format!("sys_{name}"), arguments.take(*count).collect())
        } else {
            let number = std::iter::once(self.number());
            ("syscall".to_owned(), number.chain(arguments).collect())
        };
        Userop::Service {
            label: label.as_str().into(),
            taken,
            result: self.result(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{ground, varnode};

    #[test]
    fn a_service_has_its_name_and_what_it_takes() {
        let ground = ground(b"");
        let kernel = ground.target.kernel.as_ref().unwrap();
        assert!(kernel.is_entered_by(1) && !kernel.is_entered_by(0));
        let result = varnode("r0:8");
        let exit = Userop::Service {
            label: "sys_exit".into(),
            taken: [varnode("r38:8")].into_iter().collect(),
            result,
        };
        assert_eq!(kernel.service(Some(Number::from(60))), exit);
        let unknown = Userop::Service {
            label: "syscall".into(),
            taken: ["r0:8", "r38:8", "r30:8"]
                .map(varnode)
                .into_iter()
                .collect(),
            result,
        };
        assert_eq!(kernel.service(Some(Number::from(61))), unknown);
        assert_eq!(kernel.service(None), unknown);
    }
}
