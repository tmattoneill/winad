"""Parse ads.txt / app-ads.txt (IAB Tech Lab ads.txt 1.1).

Data lines: `domain, account id, DIRECT|RESELLER[, certification authority id]`.
Variables: `name=value` (ownerdomain, managerdomain, contact, subdomain, ...).
Comment lines (`# ...`) are kept as the current section label for the lines below them.
A line that does not parse is kept as a problem, never skipped silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

RELATIONSHIPS = ("DIRECT", "RESELLER")
KNOWN_VARIABLES = ("contact", "subdomain", "inventorypartnerdomain", "ownerdomain", "managerdomain")
_DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


@dataclass(frozen=True)
class Record:
    line: int
    domain: str
    account_id: str
    relationship: str
    cert_id: str | None = None
    section: str | None = None


@dataclass(frozen=True)
class Variable:
    line: int
    name: str
    value: str


@dataclass(frozen=True)
class Problem:
    line: int
    text: str
    reason: str

    def describe(self) -> str:
        return f"line {self.line}: {self.reason}: {self.text!r}"


@dataclass
class AdsTxt:
    records: list[Record] = field(default_factory=list)
    variables: list[Variable] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)

    def variable(self, name: str) -> list[str]:
        return [v.value for v in self.variables if v.name == name]

    def domains(self, relationship: str | None = None) -> list[str]:
        """Ad system domains in file order, without duplicates."""
        return list(
            dict.fromkeys(r.domain for r in self.records if relationship in (None, r.relationship))
        )


def parse(text: str) -> AdsTxt:
    out = AdsTxt()
    section: str | None = None
    for n, raw_line in enumerate(
        text.removeprefix("\N{ZERO WIDTH NO-BREAK SPACE}").splitlines(), 1
    ):
        stripped = raw_line.strip()
        if not stripped:
            continue
        content, _, comment = stripped.partition("#")
        content = content.strip()
        if not content:
            section = comment.strip() or section
            continue
        if "=" in content and "," not in content.split("=", 1)[0]:
            name, value = (part.strip() for part in content.split("=", 1))
            name = name.lower()
            if not name or not value:
                out.problems.append(Problem(n, stripped, "empty variable name or value"))
            elif name not in KNOWN_VARIABLES:
                out.problems.append(Problem(n, stripped, f"unknown variable {name!r}"))
                out.variables.append(Variable(n, name, value))
            else:
                out.variables.append(Variable(n, name, value))
            continue
        fields = [f.strip() for f in content.split(",")]
        if len(fields) < 3:
            out.problems.append(
                Problem(n, stripped, "expected 'domain, account id, DIRECT|RESELLER'")
            )
            continue
        domain, account, relationship = fields[0].lower(), fields[1], fields[2].upper()
        if not _DOMAIN.match(domain):
            out.problems.append(Problem(n, stripped, f"not a domain: {fields[0]!r}"))
            continue
        if not account:
            out.problems.append(Problem(n, stripped, "empty account id"))
            continue
        if relationship not in RELATIONSHIPS:
            out.problems.append(
                Problem(n, stripped, f"relationship {fields[2]!r} is not DIRECT or RESELLER")
            )
            continue
        cert = fields[3] if len(fields) > 3 and fields[3] else None
        out.records.append(Record(n, domain, account, relationship, cert, section))
    return out
