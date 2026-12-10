"""Turn CSS, XPath and DrissionPage's string locators into a frame-local DOM lookup; refs of
browser_outline (@e3) and ARIA role selectors go through leanpage's own lookups."""

import json
import re

from leanpage import locators as lean


class Private(str):
    """A lookup that runs in the server's own JavaScript world of the document: the refs of
    browser_outline live there, where the page's scripts can neither see nor change them."""


def _literal(text):
    """Quote arbitrary text for XPath 1.0, which has no backslash escapes."""
    if "'" not in text:
        return f"'{text}'"
    if '"' not in text:
        return f'"{text}"'
    pieces = (f"'{part}'" for part in text.split("'"))
    return "concat(" + """, "'", """.join(pieces) + ")"


def _match(operator, value):
    value = _literal(value)
    if operator == "=":
        return f". = {value}"
    if operator == "^":
        return f"starts-with(., {value})"
    if operator == "$":
        return f"substring(., string-length(.) - string-length({value}) + 1) = {value}"
    return f"contains(., {value})"


def _attributes(tag, spec):
    """Build independent XPath predicates for tag, attributes and their AND/OR groups."""
    tags = []
    groups = []
    if tag and tag != "*":
        tags.append(f"name() = {_literal(tag.lower())}")
    multi = spec.startswith(("@@", "@!", "@|"))
    tag_joiner = " or " if multi else " and "
    if spec:
        clauses = re.split(r"(@@|@!|@\|)", spec)[1:] if multi else ["@", spec[1:]]
        operators = clauses[::2]
        if "@@" in operators and "@|" in operators:
            raise ValueError("Cannot mix @@ (AND) and @| (OR) in one locator")
        predicates = []
        for marker, expression in zip(operators, clauses[1::2], strict=True):
            parts = re.split(r"([:=$^])", expression, maxsplit=1)
            name = parts[0]
            if not name:
                predicate = "not(@*)"
            elif name in ("tag()", "t()"):
                if len(parts) == 1:
                    continue
                test = f"name() = {_literal(parts[2].lower())}"
                if marker == "@!":
                    tag_joiner = " and "
                    test = f"not({test})"
                tags.append(test)
                continue
            elif name in ("text()", "tx()"):
                if len(parts) == 1:
                    predicate = "normalize-space(text())"
                else:
                    test = _match(*parts[1:])
                    predicate = test if multi else f"text()[{test}]"
            else:
                predicate = f"@*[name() = {_literal(name)}]"
                if len(parts) > 1:
                    predicate += f"[{_match(*parts[1:])}]"
            predicates.append(f"not({predicate})" if marker == "@!" else predicate)
        if predicates:
            joiner = " or " if "@|" in operators else " and "
            groups.append("(" + joiner.join(predicates) + ")")
    if tags:
        groups.insert(0, "(" + tag_joiner.join(tags) + ")")
    return "//*" + "".join(f"[{condition}]" for condition in groups)


def _xpath(path):
    return (
        f"document.evaluate({json.dumps(path)}, document, null, "
        "XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue"
    )


def lookup(selector, frame=False):
    if frame and isinstance(selector, int):
        if selector < 1:
            raise ValueError("Frame indices start at 1")
        return f"document.querySelectorAll('iframe,frame')[{selector - 1}]"
    if not isinstance(selector, str) or not selector.strip():
        raise ValueError("An element selector is required")
    selector = selector.strip()
    if lean.is_ref(selector):  # @e3, from the latest browser_outline of this document
        return Private(lean.query(selector))
    if selector.startswith("role="):  # role=button[name="Save"]: ARIA role, accessible name
        return lean.query(selector)
    prefix = re.match(r"^(xpath|x|css|c|tag|t|text|tx)([:=^$])(.*)$", selector, re.DOTALL)
    if prefix:
        mode, operator, body = prefix.groups()
        if mode in ("xpath", "x"):
            return _xpath(body)
        if mode in ("css", "c"):
            return f"document.querySelector({json.dumps(body)})"
        if mode in ("text", "tx"):
            return _xpath(f"//*[text()[{_match(operator, body)}]]")
        tag, at, spec = body.partition("@")
        return _xpath(_attributes(tag, at + spec))
    if selector.startswith(("/", "./", "(")):
        return _xpath(selector)
    if selector.startswith("@"):
        return _xpath(_attributes("", selector))
    if selector[0] in ".#":
        attr = "@class" if selector[0] == "." else "@id"
        if selector[1:2] in (":", "=", "^", "$"):
            return _xpath(_attributes("", attr + selector[1:]))
        fallback = _attributes("", attr + "=" + selector[1:])
    else:
        fallback = f"//*[text()[{_match(':', selector)}]]"
    # A bare string can also be a CSS selector. Prefer a real CSS match, then
    # apply legacy substring search (or the exact Drission class/id shorthand).
    arg = json.dumps(selector)
    by_frame = (
        (
            f"Array.from(document.querySelectorAll('iframe,frame')).find("
            f"e => e.name === {arg} || e.id === {arg}) || "
        )
        if frame
        else ""
    )
    return (
        by_frame
        + f"(() => {{try {{return document.querySelector({arg})}} catch {{return null}}}})()"
        + " || "
        + _xpath(fallback)
    )
