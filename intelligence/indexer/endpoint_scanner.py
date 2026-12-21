# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
"""
indexer/endpoint_scanner.py
HTTP endpoint registry — scans source files for route decorators/registrations
and writes .cognirepo/index/endpoints.json.

Supported:
  Python  — FastAPI (@router.get/post/put/delete/patch), Flask (@app.route),
             Django (path(), re_path() in urls.py)
  Go      — Gin (r.GET/POST/...), Chi/mux (r.Get/Post/...)
  JS/TS   — Express (app.get/post/...), Fastify (fastify.get/post/...)
  Java/Kotlin — Spring (@GetMapping/@PostMapping/..., @RequestMapping on the class
             and on methods)
  C#      — ASP.NET Core minimal APIs (app.MapGet/MapPost/..., MapGroup prefixes)

Source files in other server languages (Ruby, PHP, Rust, ...) are not scanned; their
languages are listed in ``unsupported_languages`` so a 0 does not read as "no routes".
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from core.config.atomic import atomic_json_dump

log = logging.getLogger(__name__)

# ── regex patterns per language/framework ─────────────────────────────────────

# Python: @router.get("/path") or @app.route("/path", methods=["GET"])
_PY_FASTAPI = re.compile(
    r'@\w+\.(get|post|put|delete|patch|head|options)\(\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_PY_FLASK = re.compile(
    r'@\w+\.route\(\s*["\']([^"\']+)["\'](?:.*?methods\s*=\s*\[([^\]]+)\])?',
    re.DOTALL | re.IGNORECASE,
)
# Django: path("users/<int:id>/", view_func, name="...")
_PY_DJANGO = re.compile(
    r'(?:path|re_path)\(\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)

# Go: r.GET("/users/:id", handler) or router.Get("/users/{id}", handler)
# Go: gin/echo/chi verbs (router.GET("/p", h), r.Get("/p", h)), net/http and gorilla/mux
# (mux.Handle("/p", h), r.HandleFunc(prefix+"/p", h).Methods(http.MethodPost)). A leading
# `prefix +` chain before the literal is skipped (#551). Only literals starting with "/" are
# routes, so r.Header.Get("referer") or Query().Get("page") are not. A Go 1.22 net/http
# pattern may put the verb in the literal: mux.HandleFunc("POST /cart", h).
_GO_ROUTER = re.compile(
    r'\.\s*(GET|POST|PUT|DELETE|PATCH|Head|Options|HandleFunc|Handle)\(\s*'
    r'(?:[\w.]+\s*\+\s*)*"(?:([A-Z]+)\s+)?(/[^"]*)"',
    re.IGNORECASE,
)
# gorilla/mux: .Methods(http.MethodPost, "GET")
_GO_METHODS = re.compile(r'\.\s*Methods\(([^)]*)\)')
_GO_METHOD_ARG = re.compile(r'http\.Method(\w+)|"(\w+)"')

# JS/TS: app.get("/path", handler) or fastify.get("/path", handler)
_JS_EXPRESS = re.compile(
    r'\.\s*(get|post|put|delete|patch)\(\s*["`\']([^"`\']+)["`\']',
    re.IGNORECASE,
)

# Spring (Java/Kotlin): @GetMapping("/owners"), @RequestMapping(value = "/x", method = RequestMethod.POST).
_SPRING_MAPPING = re.compile(r'@(Get|Post|Put|Delete|Patch|Request)Mapping\b')
_SPRING_METHOD = re.compile(r'RequestMethod\.(\w+)')
_JAVA_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
_JVM_CLASS = re.compile(r'\b(?:class|interface|object)\s+\w+')
_KOTLIN_FUN = re.compile(r'\bfun\s+(?:<[^>]*>\s*)?(\w+)\s*\(')
_JAVA_METHOD = re.compile(r'(\w+)\s*\(')

# ASP.NET Core minimal APIs: app.MapGet("/items", handler), var api = app.MapGroup("/api").
_CS_MAP = re.compile(r'\b(\w+)\s*\.\s*Map(Get|Post|Put|Delete|Patch)?\s*\(\s*@?"([^"]*)"')
_CS_GROUP = re.compile(r'\b(\w+)\s*=\s*(\w+)\s*\.\s*MapGroup\s*\(\s*@?"([^"]*)"')


def _normalize_method(raw: str) -> str:
    return raw.upper().strip() if raw else "GET"


def _detect_framework(lines: list[str], ext: str) -> str:
    joined = " ".join(lines[:50])
    if ext == ".py":
        if "fastapi" in joined.lower():
            return "fastapi"
        if "flask" in joined.lower():
            return "flask"
        if "django" in joined.lower() or "urlpatterns" in joined.lower():
            return "django"
        return "python"
    if ext == ".go":
        if "labstack/echo" in joined:
            return "echo"
        if "gin" in joined.lower():
            return "gin"
        if "chi" in joined.lower():
            return "chi"
        return "go"
    if ext in (".js", ".ts", ".mjs", ".cjs"):
        if "fastify" in joined.lower():
            return "fastify"
        return "express"
    return "unknown"


def _scan_python(source: str, rel_path: str) -> list[dict]:
    endpoints: list[dict] = []
    lines = source.splitlines()
    framework = _detect_framework(lines, ".py")

    for i, line in enumerate(lines, 1):
        # FastAPI / Flask decorator style
        m = _PY_FASTAPI.search(line)
        if m:
            method, path_pattern = m.group(1), m.group(2)
            # Next non-decorator line is likely the function def
            fn_name = _next_fn_name(lines, i)
            endpoints.append({
                "method": _normalize_method(method),
                "path_pattern": path_pattern,
                "function": fn_name,
                "file": rel_path,
                "line": i,
                "framework": framework,
            })
            continue

        m = _PY_FLASK.search(line)
        if m:
            path_pattern = m.group(1)
            methods_raw = m.group(2) or "GET"
            methods = [x.strip().strip("\"'") for x in methods_raw.split(",")]
            fn_name = _next_fn_name(lines, i)
            for method in methods:
                endpoints.append({
                    "method": _normalize_method(method),
                    "path_pattern": path_pattern,
                    "function": fn_name,
                    "file": rel_path,
                    "line": i,
                    "framework": "flask",
                })
            continue

        if "urls.py" in rel_path or "url_patterns" in source[:500]:
            m = _PY_DJANGO.search(line)
            if m:
                path_pattern = m.group(1)
                fn_name = _extract_django_view(line)
                endpoints.append({
                    "method": "ANY",
                    "path_pattern": path_pattern,
                    "function": fn_name,
                    "file": rel_path,
                    "line": i,
                    "framework": "django",
                })

    return endpoints


def _scan_go(source: str, rel_path: str) -> list[dict]:
    endpoints: list[dict] = []
    lines = source.splitlines()
    framework = _detect_framework(lines, ".go")

    for i, line in enumerate(lines, 1):
        m = _GO_ROUTER.search(line)
        if m:
            method, pattern_verb, path_pattern = m.group(1), m.group(2), m.group(3)
            args = _go_call_args(line, m.end())
            is_mux = method.lower() in ("handle", "handlefunc")
            # net/http, gorilla/mux and echo (GET(path, handler, middleware...)) take the
            # handler right after the path; gin and chi put middleware first, the handler last.
            handler_first = is_mux or framework == "echo"
            fn_name = _go_handler_name(args[0] if handler_first else args[-1]) if args else "unknown"
            if pattern_verb:
                methods = [pattern_verb]
            elif is_mux:
                # gorilla/mux takes the verbs from a chained .Methods(...); without it any verb matches.
                tail = _GO_METHODS.search(line, m.end())
                methods = [a or b for a, b in _GO_METHOD_ARG.findall(tail.group(1))] if tail else []
                methods = methods or ["ANY"]
            else:
                methods = [method]
            for verb in methods:
                endpoints.append({
                    "method": _normalize_method(verb),
                    "path_pattern": path_pattern,
                    "function": fn_name,
                    "file": rel_path,
                    "line": i,
                    "framework": framework,
                })
    return endpoints


def _scan_js(source: str, rel_path: str) -> list[dict]:
    endpoints: list[dict] = []
    lines = source.splitlines()
    framework = _detect_framework(lines, Path(rel_path).suffix)

    for i, line in enumerate(lines, 1):
        m = _JS_EXPRESS.search(line)
        if m:
            method, path_pattern = m.group(1), m.group(2)
            fn_name = _extract_js_handler(line)
            endpoints.append({
                "method": _normalize_method(method),
                "path_pattern": path_pattern,
                "function": fn_name,
                "file": rel_path,
                "line": i,
                "framework": framework,
            })
    return endpoints


def _join_route(prefix: str, path: str) -> str:
    """``/api`` + ``owners`` -> ``/api/owners``; an empty part keeps the other one."""
    if not prefix:
        return path or "/"
    if not path:
        return prefix
    return prefix.rstrip("/") + "/" + path.lstrip("/")


def _annotation_args(lines: list[str], idx: int, start: int) -> tuple[str, int]:
    """Text inside the parentheses of an annotation that starts at ``lines[idx][start:]``.

    Returns ``("", idx)`` for an annotation without parentheses, and the index of the line
    the annotation ends on, so arguments spread over several lines are read whole.
    """
    rest = lines[idx][start:].lstrip()
    if not rest.startswith("("):
        return "", idx
    text, end = rest[1:], idx
    for _ in range(10):  # an annotation spans a few lines at most
        args, closed = _go_split_args(text)
        if closed < len(text) or end + 1 >= len(lines):
            return ", ".join(args), end
        end += 1
        text += " " + lines[end].strip()
    return ", ".join(_go_split_args(text)[0]), end


def _spring_mapping(kind: str, args: str) -> tuple[list[str], list[str]]:
    """Paths and HTTP methods of one Spring mapping annotation."""
    paths: list[str] = []
    methods: list[str] = [] if kind == "Request" else [kind.upper()]
    for arg in _go_split_args(args)[0] if args else []:
        key = re.match(r"(\w+)\s*=\s*", arg)
        if key is None or key.group(1) in ("value", "path"):
            paths.extend(_JAVA_STRING.findall(arg[key.end():] if key else arg))
        elif key.group(1) == "method" and kind == "Request":
            methods.extend(m.upper() for m in _SPRING_METHOD.findall(arg))
    return paths or [""], methods or ["ANY"]


def _jvm_declaration(lines: list[str], after: int) -> tuple[str, str]:
    """The declaration an annotation belongs to: ``("class", "")`` or ``("method", name)``.

    Skips blank lines, comments and further annotations; ``("", "")`` when nothing follows.
    """
    for line in lines[after:after + 12]:
        text = line.strip()
        if not text or text.startswith(("//", "*", "/*")):
            continue
        if text.startswith("@"):
            # Another annotation; a declaration may follow on the same line.
            text = re.sub(r"^(?:@[\w.]+(?:\([^)]*\))?\s*)+", "", text)
            if not text:
                continue
        if _JVM_CLASS.search(text):
            return "class", ""
        m = _KOTLIN_FUN.search(text) or _JAVA_METHOD.search(text)
        return ("method", m.group(1)) if m else ("", "")
    return "", ""


def _scan_spring(source: str, rel_path: str) -> list[dict]:
    """Spring MVC / WebFlux routes in a Java or Kotlin file.

    A class-level ``@RequestMapping("/base")`` prefixes the method mappings of that class.
    ``@RequestMapping`` on a method without ``method = ...`` matches any verb (``ANY``).
    """
    endpoints: list[dict] = []
    lines = source.splitlines()
    bases = [""]
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _SPRING_MAPPING.search(line)
        if not m:
            if _JVM_CLASS.search(line) and not line[:1].isspace() and not line.startswith(("//", "*", "/*")):
                bases = [""]  # a top-level class without a mapping of its own; nested ones keep it
            i += 1
            continue
        args, end = _annotation_args(lines, i, m.end())
        paths, methods = _spring_mapping(m.group(1), args)
        kind, name = _jvm_declaration(lines, end + 1)
        if kind == "class":
            bases = paths
            # Skip to the class line so it does not reset the base just set.
            j = end + 1
            while j < len(lines) and not _JVM_CLASS.search(lines[j]):
                j += 1
            i = j + 1
            continue
        if kind == "method":
            for base in bases:
                for path in paths:
                    for verb in methods:
                        endpoints.append({
                            "method": _normalize_method(verb),
                            "path_pattern": _join_route(base, path),
                            "function": name,
                            "file": rel_path,
                            "line": i + 1,
                            "framework": "spring",
                        })
        i = end + 1
    return endpoints


def _scan_aspnet(source: str, rel_path: str) -> list[dict]:
    """ASP.NET Core minimal API routes in a C# file.

    ``app.MapGet("/items", handler)`` and the other verbs; ``app.Map("/x", h)`` matches any
    verb. A group assigned to a variable (``var api = app.MapGroup("/api")``) prefixes the
    routes mapped on that variable, nested groups included.
    """
    endpoints: list[dict] = []
    groups: dict[str, str] = {}
    for i, line in enumerate(source.splitlines(), 1):
        g = _CS_GROUP.search(line)
        if g:
            groups[g.group(1)] = _join_route(groups.get(g.group(2), ""), g.group(3))
            continue
        for m in _CS_MAP.finditer(line):
            receiver, verb, path = m.group(1), m.group(2) or "ANY", m.group(3)
            args = _go_call_args(line, m.end())
            handler = args[0] if args else ""
            ref = re.fullmatch(r"[\w.]+", handler)
            endpoints.append({
                "method": _normalize_method(verb),
                "path_pattern": _join_route(groups.get(receiver, ""), path),
                "function": handler.rsplit(".", 1)[-1] if ref else "unknown",
                "file": rel_path,
                "line": i,
                "framework": "aspnet",
            })
    return endpoints


def _next_fn_name(lines: list[str], after_line: int) -> str:
    for line in lines[after_line:after_line + 5]:
        m = re.search(r'def\s+(\w+)', line)
        if m:
            return m.group(1)
    return "unknown"


def _extract_django_view(line: str) -> str:
    m = re.search(r',\s*(\w+)', line)
    return m.group(1) if m else "unknown"


def _go_split_args(text: str) -> tuple[list[str], int]:
    """Split ``text`` (just after an opening paren) into top-level arguments.

    Returns the arguments and the index of the closing paren, or ``len(text)`` when the
    call continues past the end of the line. Strings and nested brackets are skipped.
    """
    args: list[str] = []
    depth, start, i, quote = 0, 0, 0, ""
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote != "`":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                args.append(text[start:i].strip())
                return [a for a in args if a], i
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    args.append(text[start:].strip())
    return [a for a in args if a], len(text)


def _go_call_args(line: str, path_end: int) -> list[str]:
    """Arguments after the route literal, e.g. ``["AuthRequired()", "adminHandler"]``."""
    rest = line[path_end:].lstrip()
    if not rest.startswith(","):
        return []
    args, _ = _go_split_args(rest[1:])
    return args


# Calls that wrap a handler and return one: http.HandlerFunc(f), http.StripPrefix("/s/", h),
# gin.WrapH(h), gin.WrapF(f), http.TimeoutHandler(h, d, msg). Value: which argument is the handler.
_GO_HANDLER_WRAPPERS = {"HandlerFunc": -1, "StripPrefix": -1, "WrapH": -1, "WrapF": -1, "TimeoutHandler": 0}


def _go_handler_name(arg: str) -> str:
    """Name of the handler function an argument refers to.

    ``svc.addToCartHandler`` -> ``addToCartHandler``. Known wrappers are unwrapped
    (``http.HandlerFunc(foo)`` -> ``foo``, ``http.StripPrefix("/s/", fs)`` -> ``fs``), and so is
    any call whose argument is itself a call, such as middleware
    ``auth(http.HandlerFunc(foo))`` -> ``foo`` and ``auth(&apiHandler{})`` -> ``apiHandler``. Any other call is a handler factory and names
    itself: ``listUsers(db)`` -> ``listUsers``, ``h.List(cfg)`` -> ``List``. Inline ``func``
    literals and anything else that names no function give ``unknown``.
    """
    for _ in range(8):  # wrappers nest a few levels at most
        arg = arg.strip()
        if arg.startswith("&"):
            arg = arg[1:].lstrip()
        if re.match(r"func\b", arg):
            return "unknown"
        call = re.match(r"([\w.]+)\s*\(", arg)
        if not call:
            break
        name = call.group(1).rsplit(".", 1)[-1]
        inner, _ = _go_split_args(arg[call.end():])
        if name in _GO_HANDLER_WRAPPERS and inner:
            idx = _GO_HANDLER_WRAPPERS[name]
            arg = inner[idx] if -len(inner) <= idx < len(inner) else inner[-1]
            continue
        nested = [a for a in inner if re.match(r"&?\s*[\w.]+\s*[({]", a.strip())]
        if not nested:
            # A factory such as listUsers(db) or promhttp.Handler(): name the factory.
            return name
        arg = nested[-1]
    m = re.fullmatch(r"([\w.]+)(?:\{.*)?", arg.strip())
    return m.group(1).rsplit(".", 1)[-1] if m else "unknown"


def _extract_js_handler(line: str) -> str:
    # Look for arrow fn or named fn reference: app.get("/path", handler)
    m = re.search(r',\s*(?:async\s+)?(\w+)\s*(?:\)|=>)', line)
    return m.group(1) if m else "unknown"


_SCANNER_MAP: dict[str, "callable"] = {
    ".py": _scan_python,
    ".go": _scan_go,
    ".js": _scan_js,
    ".ts": _scan_js,
    ".mjs": _scan_js,
    ".cjs": _scan_js,
    ".java": _scan_spring,
    ".kt": _scan_spring,
    ".cs": _scan_aspnet,
}

_ROUTE_FILE_HINTS = {"route", "router", "api", "handler", "view", "endpoint", "urls", "server", "main"}
# Spring controllers are usually *Controller / *Resource; minimal APIs live in Program.cs.
_EXTRA_FILE_HINTS = {
    ".java": {"controller", "resource"},
    ".kt": {"controller", "resource"},
    ".cs": {"program", "startup", "controller"},
}

# Server-side languages without a scanner. A service written in one of them reports the
# language in ``unsupported_languages`` instead of a bare ``count: 0``.
_UNSCANNED_LANGUAGES = {
    ".rb": "Ruby",
    ".php": "PHP",
    ".rs": "Rust",
    ".scala": "Scala",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".swift": "Swift",
    ".fs": "F#",
    ".vb": "Visual Basic",
    ".clj": "Clojure",
    ".dart": "Dart",
    ".groovy": "Groovy",
    ".cr": "Crystal",
    ".hs": "Haskell",
    ".erl": "Erlang",
    ".lua": "Lua",
    ".pl": "Perl",
    ".cpp": "C++",
    ".cc": "C++",
    ".c": "C",
}


def scan_endpoints(repo_root: str) -> dict:
    """
    Scan repo_root for HTTP route registrations. Writes endpoints.json.
    Returns the endpoints dict.
    """
    from core.config.paths import endpoints_path  # pylint: disable=import-outside-toplevel

    all_endpoints: list[dict] = []
    unsupported: set[str] = set()
    repo_root = os.path.abspath(repo_root)

    _skip_dirs = {
        "node_modules", ".git", "__pycache__", "vendor", "dist", "build",
        ".cognirepo", "venv", ".venv", "test", "tests", "spec",
    }

    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in _skip_dirs]
        for fname in filenames:
            ext = Path(fname).suffix
            if ext not in _SCANNER_MAP:
                if ext in _UNSCANNED_LANGUAGES:
                    unsupported.add(_UNSCANNED_LANGUAGES[ext])
                continue
            stem = Path(fname).stem.lower()
            # Only scan likely route files to keep it fast
            hints = _ROUTE_FILE_HINTS | _EXTRA_FILE_HINTS.get(ext, set())
            if not any(hint in stem for hint in hints):
                continue
            abs_path = os.path.join(dirpath, fname)
            rel_path = os.path.relpath(abs_path, repo_root)
            try:
                with open(abs_path, encoding="utf-8", errors="replace") as f:
                    source = f.read()
                eps = _SCANNER_MAP[ext](source, rel_path)
                all_endpoints.extend(eps)
            except Exception as exc:  # pylint: disable=broad-except
                log.debug("endpoint_scanner: skip %s: %s", rel_path, exc)

    result = {
        "endpoints": all_endpoints,
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "repo_root": repo_root,
        "count": len(all_endpoints),
        "unsupported_languages": sorted(unsupported),
    }

    out_path = endpoints_path()
    try:
        atomic_json_dump(out_path, result, indent=2)
        log.info("endpoint_scanner: wrote %d endpoints to %s", len(all_endpoints), out_path)
    except Exception as exc:  # pylint: disable=broad-except
        log.warning("endpoint_scanner: failed to write %s: %s", out_path, exc)

    return result


def load_endpoint_registry(repo_root: str | None = None) -> dict:  # pylint: disable=unused-argument
    """Load the whole endpoint registry (endpoints.json). Returns ``{}`` if not found."""
    from core.config.paths import endpoints_path  # pylint: disable=import-outside-toplevel
    path = endpoints_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # pylint: disable=broad-except
        return {}


def load_endpoints(repo_root: str | None = None) -> list[dict]:
    """Load endpoint registry from disk. Returns empty list if not found."""
    return load_endpoint_registry(repo_root).get("endpoints", [])
