"""Compatibility re-export: the filter language compiler lives in `winad.core.query`.

It moved there so `winad.analysis` (findings) does not depend on the API layer. Import from
`winad.core.query` in new code.
"""

from winad.core.query import (
    _STATUS_CLASS,
    _TERM,
    FIELDS,
    IS_VALUES,
    PATH_SQL,
    Compiled,
    QueryError,
    compile_query,
    tokenize,
)

__all__ = [
    "FIELDS",
    "IS_VALUES",
    "PATH_SQL",
    "_STATUS_CLASS",
    "_TERM",
    "Compiled",
    "QueryError",
    "compile_query",
    "tokenize",
]
