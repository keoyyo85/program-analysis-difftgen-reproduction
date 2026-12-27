"""Java value encoding for B.

B consumes A's `arguments` (Java declaration order) and must:
  * reject unknown types / bool-as-int / null,
  * produce Java source literals for the generated runner,
  * produce a canonical, type-preserving value for comparisons.

Important: a boolean `false` return value is a VALUE, never a comparison
result. Comparison is a separate function (see oracle.py).
"""
from __future__ import annotations

import json

SUPPORTED_TYPES = {
    "int", "boolean", "java.lang.String",
    "int[]", "boolean[]", "java.lang.String[]",
}

# Java source text for the Class object of a declared parameter type.
CLASS_LITERAL = {
    "int": "int.class",
    "boolean": "boolean.class",
    "java.lang.String": "java.lang.String.class",
    "int[]": "int[].class",
    "boolean[]": "boolean[].class",
    "java.lang.String[]": "java.lang.String[].class",
}


class ValueErrorB(ValueError):
    """Raised for anything that must not be silently coerced into Java."""


def validate_java_value(java_type: str, value) -> None:
    """Strict A-v1 type check. bool is NOT an int here."""
    if java_type == "int":
        if type(value) is not int or not -(2 ** 31) <= value < 2 ** 31:
            raise ValueErrorB(f"int expected, got {value!r}")
    elif java_type == "boolean":
        if type(value) is not bool:
            raise ValueErrorB(f"boolean expected, got {value!r}")
    elif java_type == "java.lang.String":
        if not isinstance(value, str) or "\x00" in value:
            raise ValueErrorB(f"java.lang.String expected, got {value!r}")
    elif java_type in ("int[]", "boolean[]", "java.lang.String[]"):
        element = java_type[:-2]
        if not isinstance(value, list):
            raise ValueErrorB(f"{java_type} array expected, got {value!r}")
        for item in value:
            validate_java_value(element, item)
    else:
        raise ValueErrorB(f"unsupported java_type {java_type!r}")


def utf16_units(s: str):
    """Iterate Java UTF-16 code units (matches A's length convention)."""
    raw = s.encode("utf-16-le")
    for i in range(0, len(raw), 2):
        yield raw[i] | (raw[i + 1] << 8)


def java_string_literal(s: str) -> str:
    """Java source literal, safe against Java's pre-lexical unicode escape pass.

    Printable ASCII is emitted directly (with \\ and \" escaped), control chars
    use octal escapes, and everything else uses \\uXXXX per UTF-16 code unit.
    We never emit \\u000a/\\u000d because those become real line breaks before
    tokenization and would break the generated source file.
    """
    named = {"\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}
    parts = ['"']
    for ch in s:
        o = ord(ch)
        if ch == "\\":
            parts.append("\\\\")
        elif ch == '"':
            parts.append('\\"')
        elif ch in named:
            parts.append(named[ch])
        elif 0x20 <= o <= 0x7E:
            parts.append(ch)
        elif o < 0x20 or o == 0x7F:
            parts.append("\\%03o" % o)
        else:
            for unit in utf16_units(ch):
                parts.append("\\u%04x" % unit)
    parts.append('"')
    return "".join(parts)


def java_expression(java_type: str, value) -> str:
    """Java source expression producing the boxed argument value."""
    validate_java_value(java_type, value)
    if java_type == "int":
        return "Integer.valueOf(%d)" % value
    if java_type == "boolean":
        return "Boolean.valueOf(%s)" % ("true" if value else "false")
    if java_type == "java.lang.String":
        return java_string_literal(value)
    if java_type == "int[]":
        return "new int[]{%s}" % ",".join(str(v) for v in value)
    if java_type == "boolean[]":
        return "new boolean[]{%s}" % ",".join("true" if v else "false" for v in value)
    if java_type == "java.lang.String[]":
        return "new java.lang.String[]{%s}" % ",".join(java_string_literal(v) for v in value)
    raise ValueErrorB(java_type)


def canonical_text(value) -> str:
    """Type-preserving canonical JSON text (used by the JVM runner side too)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def parse_canonical(text: str):
    """Decode the JVM runner's canonical value; keep bool/int distinct."""
    return json.loads(text)


def same_value(a, b) -> bool:
    """Typed equality, NOT truthiness. False == False, but False != 0."""
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(same_value(x, y) for x, y in zip(a, b))
    return a == b


def arguments_from_a(candidate: dict) -> list:
    """Validate the A candidate's declaration-ordered arguments, return values."""
    args = candidate["arguments"]
    params = candidate["method"]["parameters"]
    if [(x["name"], x["java_type"]) for x in args] != [
        (x["name"], x["java_type"]) for x in params
    ]:
        raise ValueErrorB("A argument order/types do not match method declaration")
    for arg in args:
        validate_java_value(arg["java_type"], arg["value"])
    return [arg["value"] for arg in args]


def java_types_from_a(candidate: dict) -> list:
    return [p["java_type"] for p in candidate["method"]["parameters"]]


def validate_input_preconditions(cfg, candidate):
    """The configured legal domain applies before execution as well as shrink."""
    vals=arguments_from_a(candidate)
    rules=cfg.get('reduction',{}).get('constraints',{})
    for t,value in zip(java_types_from_a(candidate),vals):
        rule=rules.get(t,{})
        if t=='int':
            if value<rule.get('min',-(2**31)) or value>rule.get('max',2**31-1):
                raise ValueErrorB('input_precondition: int outside configured domain')
        elif isinstance(value,(str,list)):
            n=len(list(utf16_units(value))) if isinstance(value,str) else len(value)
            if n<rule.get('min_length',0) or n>rule.get('max_length',2**31-1):
                raise ValueErrorB('input_precondition: '+t+' length outside configured domain')
    return vals
