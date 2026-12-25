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
  Java/Kotlin — JAX-RS (@Path on the class and methods, @GET/@POST/...)
  C#      — ASP.NET Core minimal APIs (app.MapGet/MapPost/..., MapGroup prefixes) and
             attribute-routed controllers ([Route] + [HttpGet]/...)

Paths always start with "/". A path that is a constant or an expression rather than a string
literal is kept in braces (``/api/{ApiPaths.X}``) and the entry is marked ``unresolved``.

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
_SPRING_ANNOTATION = re.compile(r'(Get|Post|Put|Delete|Patch|Request)Mapping')
# JAX-RS (Jersey, Quarkus, RESTEasy): @Path("/owners") on the class, @GET / @POST on methods.
_JAXRS_VERBS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
# RequestMethod.POST, or a statically imported POST (#576 review)
_SPRING_METHOD = re.compile(r'(?:\bRequestMethod\.|(?<![\w.]))(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS|TRACE)\b')
_JVM_CLASS = re.compile(r'\b(?:class|interface|object)\s+\w+')
_JVM_CLIENT_ANNOTATIONS = {"FeignClient", "RegisterRestClient", "HttpExchange"}
_KOTLIN_FUN = re.compile(r'\bfun\s+(?:<[^>]*>\s*)?(\w+)\s*\(')
_JAVA_METHOD = re.compile(r'(\w+)\s*\(')

# ASP.NET Core minimal APIs: app.MapGet("/items", handler), var api = app.MapGroup("/api").
# The path is the first argument, read with _go_split_args and _path_expr, so a constant or
# "a" + B is kept visible and marked unresolved; the patterns run over the whole file (comments
# blanked), so a call continued on the next line (var api = app\n    .MapGroup("/api")) is found.
_CS_MAP_CALL = re.compile(r'\.\s*Map(Get|Post|Put|Delete|Patch|Group)?\s*\(')
# Names that hold a route builder: `app`, a parameter or variable typed as one, and
# `var app = builder.Build()`. A plain `x.Map(expr, ...)` on anything else is not a route
# (AutoMapper's `_mapper.Map(dto, user)`), #576 review.
_CS_ROUTE_BUILDER = re.compile(
    r'\b(?:WebApplication|IEndpointRouteBuilder|RouteGroupBuilder|IApplicationBuilder)\s+(\w+)\b')
_CS_BUILT_APP = re.compile(r'\b(\w+)\s*=\s*\w+\s*\.\s*Build\s*\(\s*\)')
# A `RouteGroupBuilder` parameter's prefix is set by the caller, often in another file
# (`app.MapGroup("/todos").MapTodosApi()`), so its routes are unresolved.
_CS_GROUP_PARAM = re.compile(r'\bRouteGroupBuilder\s+(\w+)\s*[,)=]')
# ASP.NET Core controllers: [Route("api/[controller]")], [HttpGet], [HttpPost("{id}")].
# The argument list after the opening paren is read with _go_split_args, so a constant such as
# [HttpGet(ApiRoutes.Get)] is seen (and marked unresolved) instead of looking like no template.
_CS_ROUTE_ATTR = re.compile(r'[\[,]\s*Route(?:Attribute)?\s*\(')
_CS_HTTP_ATTR = re.compile(r'[\[,]\s*Http(Get|Post|Put|Delete|Patch|Head|Options)(?:Attribute)?\b(\s*\()?')
_CS_CLASS = re.compile(r'\bclass\s+(\w+)(?:\s*<[^>{]*>)?(?:\s*\([^){]*\))?(?:\s*:\s*([\w.]+))?')
# Base classes that carry no route of their own.
_CS_FRAMEWORK_BASES = {"ControllerBase", "Controller", "Microsoft.AspNetCore.Mvc.ControllerBase",
                       "Microsoft.AspNetCore.Mvc.Controller"}
_CS_STRING = re.compile(r'[$@]*"(?:[^"\\]|\\.|"")*"')
_CS_NON_ACTION = re.compile(r'\[\s*NonAction\s*\]')
# Signs that a file uses ASP.NET Core MVC: its namespace or one of its attributes.
_CS_MVC_EVIDENCE = re.compile(
    r'\busing\s+Microsoft\.AspNetCore\.Mvc\b'
    r'|\[\s*(?:ApiController|Controller|Route|NonAction|Http(?:Get|Post|Put|Delete|Patch|Head|Options)'
    r'|From(?:Body|Query|Route|Form|Header|Services))\b')
_CS_METHOD = re.compile(r'\b(?:public|private|protected|internal)\b[^=;(]*?\b(\w+)\s*(?:<[^>]*>)?\s*\(')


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


def _slash(path: str) -> str:
    """Routes are stored with a leading ``/`` (``owners/{id}`` -> ``/owners/{id}``) so callers'
    URL paths match them (#576 review)."""
    return path if path.startswith("/") else "/" + path


def _split_plus(expr: str) -> list[str]:
    """Split ``BASE + "/x"`` on the ``+`` signs outside strings and brackets."""
    parts, depth, start, quote, i = [], 0, 0, "", 0
    while i < len(expr):
        ch = expr[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "+" and depth == 0:
            parts.append(expr[start:i])
            start = i + 1
        i += 1
    parts.append(expr[start:])
    return [p.strip() for p in parts]


def _path_expr(expr: str, jvm: bool = False) -> tuple[str, bool]:
    """The route a path argument gives, and whether it was fully resolved.

    String literals (``"/a"``, C# ``@"/a"``, ``"/a" + "/b"``) resolve. Anything else (a constant
    such as ``ApiPaths.OWNER_BY_ID``, ``BASE + "/x"``, ``nameof(X)``, an interpolated string) is
    kept visible in braces, ``{ApiPaths.OWNER_BY_ID}`` and ``{BASE}/x``, and the route is
    reported as unresolved rather than guessed (#576 review).
    """
    out, resolved = [], True
    for part in _split_plus(expr):
        lit = re.fullmatch(r'@?"((?:[^"\\]|\\.|"")*)"', part)
        if lit and "$" not in part.split('"', 1)[0]:
            out.append(lit.group(1))
            # Spring "${api.base}/x" placeholders and Kotlin "$BASE/x" templates are filled in
            # at run time, so the literal is not the route (#576 review).
            if jvm and _JVM_TEMPLATE.search(lit.group(1)):
                resolved = False
        elif part:
            out.append("{" + part + "}")
            resolved = False
    return "".join(out), resolved


_JVM_TEMPLATE = re.compile(r"(?<!\\)\$(?:\{|[A-Za-z_])")


def _path_values(expr: str) -> list[tuple[str, bool]]:
    """Paths of one annotation argument: a single expression or an array of them
    (``{"/a", "/b"}``, Kotlin ``["/a", "/b"]`` / ``arrayOf("/a", "/b")``)."""
    expr = expr.strip()
    inner = None
    if len(expr) >= 2 and (expr[0], expr[-1]) in (("{", "}"), ("[", "]")):
        inner = expr[1:-1]
    else:
        m = re.fullmatch(r"arrayOf\s*\((.*)\)", expr, re.DOTALL)
        if m:
            inner = m.group(1)
    if inner is None:
        return [_path_expr(expr, jvm=True)]
    return [_path_expr(p, jvm=True) for p in _go_split_args(inner)[0]]


def _join_parts(prefix: tuple[str, bool], path: tuple[str, bool]) -> tuple[str, bool]:
    return _join_route(prefix[0], path[0]), prefix[1] and path[1]


def _jvm_block(lines: list[str], idx: int) -> tuple[list[tuple[str, str, int]], str, str, int]:
    """The annotations starting at ``lines[idx]`` and the declaration they belong to.

    Returns ``(annotations, kind, name, decl_line)``: each annotation is ``(name, args, line)``
    with the text inside its parentheses (strings, nested parentheses and braces are skipped,
    so ``@Operation(summary = "Get (by id)")`` and a multi-line ``@ApiResponses(value = {...})``
    are read whole); ``kind`` is ``"class"``, ``"method"`` or ``""`` at the end of the file.
    The declaration may sit on the annotation's own line (``@GetMapping("/x") fun x() = ...``).
    A method whose name cannot be read is still a method, named ``unknown``.
    """
    stream = "\n".join(lines[idx:idx + 60])
    annotations: list[tuple[str, str, int]] = []
    pos, size = 0, len(stream)
    while pos < size:
        if stream[pos].isspace():
            pos += 1
        elif stream.startswith("//", pos):
            nl = stream.find("\n", pos)
            pos = size if nl < 0 else nl
        elif stream.startswith("/*", pos):
            close = stream.find("*/", pos + 2)
            pos = size if close < 0 else close + 2
        elif stream[pos] == "@":
            m = re.match(r"@([\w.]+)\s*", stream[pos:])
            if m is None:
                break
            line = idx + stream.count("\n", 0, pos)
            pos += m.end()
            args = ""
            if pos < size and stream[pos] == "(":
                parts, closed = _go_split_args(stream[pos + 1:])
                args = ", ".join(parts)
                pos += closed + 2
            annotations.append((m.group(1).rsplit(".", 1)[-1], args, line))
        else:
            break
    decl_line = idx + stream.count("\n", 0, pos)
    text = stream[pos:].split("\n", 1)[0].strip()
    if not text:
        return annotations, "", "", decl_line
    if _JVM_CLASS.search(text.split("(", 1)[0]):
        return annotations, "class", "", decl_line
    m = _KOTLIN_FUN.search(text) or _JAVA_METHOD.search(text)
    return annotations, "method", m.group(1) if m else "unknown", decl_line


def _spring_mapping(kind: str, args: str) -> tuple[list[tuple[str, bool]], list[str]]:
    """Paths (each with its resolved flag) and HTTP methods of one Spring mapping annotation."""
    paths: list[tuple[str, bool]] = []
    methods: list[str] = [] if kind == "Request" else [kind.upper()]
    for arg in _go_split_args(args)[0] if args else []:
        key = re.match(r"(\w+)\s*=(?!=)\s*", arg)
        if key is None or key.group(1) in ("value", "path"):
            paths.extend(_path_values(arg[key.end():] if key else arg))
        elif key.group(1) == "method" and kind == "Request":
            methods.extend(m.upper() for m in _SPRING_METHOD.findall(arg))
    return paths or [("", True)], methods or ["ANY"]


def _jaxrs_path(args: str) -> tuple[str, bool]:
    """The path of a JAX-RS ``@Path("...")`` / ``@Path(value = "...")`` / ``@Path(Paths.X)``."""
    found = _go_split_args(args)[0] if args else []
    if not found:
        return "", True
    key = re.match(r"value\s*=\s*", found[0])
    return _path_expr(found[0][key.end():] if key else found[0], jvm=True)


def _endpoint(verb: str, path: tuple[str, bool], name: str, rel_path: str, line: int,
              framework: str) -> dict:
    """One endpoints.json entry; ``unresolved: true`` when the path came from a constant."""
    entry = {
        "method": _normalize_method(verb),
        "path_pattern": _slash(path[0]),
        "function": name,
        "file": rel_path,
        "line": line,
        "framework": framework,
    }
    if not path[1]:
        entry["unresolved"] = True
    return entry


def _scan_jvm(source: str, rel_path: str) -> list[dict]:
    """Spring MVC / WebFlux and JAX-RS (Jersey, Quarkus, RESTEasy) routes in a Java or Kotlin file.

    Spring: a class-level ``@RequestMapping("/base")`` prefixes the method mappings of that
    class; ``@RequestMapping`` on a method without ``method = ...`` matches any verb (``ANY``).
    JAX-RS: a class-level ``@Path`` prefixes methods annotated ``@GET``/``@POST``/..., with
    their own ``@Path`` when present. A method ``@Path`` without a verb is a sub-resource
    locator, not a route, and is skipped.
    """
    endpoints: list[dict] = []
    lines = source.splitlines()
    no_prefix = ("", True)
    spring_bases, jaxrs_base = [no_prefix], no_prefix
    client = False

    def add(verb: str, path: tuple[str, bool], name: str, line: int, framework: str) -> None:
        endpoints.append(_endpoint(verb, path, name, rel_path, line + 1, framework))

    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.lstrip().startswith("@"):
            if _JVM_CLASS.search(line) and not line[:1].isspace() and not line.startswith(("//", "*", "/*")):
                # A top-level class without annotations of its own; nested ones keep the prefix.
                spring_bases, jaxrs_base, client = [no_prefix], no_prefix, False
            i += 1
            continue
        annotations, kind, name, decl_line = _jvm_block(lines, i)
        mappings = [(m.group(1), args, at) for a, args, at in annotations
                    if (m := _SPRING_ANNOTATION.fullmatch(a))]
        paths = [(_jaxrs_path(args), at) for a, args, at in annotations if a == "Path"]
        verbs = [(a, at) for a, _args, at in annotations if a in _JAXRS_VERBS]
        if kind == "class":
            top_level = not lines[decl_line][:1].isspace()
            if top_level or client:
                # Feign / MicroProfile REST clients declare the routes of the service they call,
                # not routes this service serves (#576 review).
                client = any(a in _JVM_CLIENT_ANNOTATIONS for a, _args, _at in annotations)
            if mappings:
                spring_bases = _spring_mapping(mappings[0][0], mappings[0][1])[0]
            elif top_level:
                spring_bases = [no_prefix]
            if paths:
                jaxrs_base = paths[0][0]
            elif top_level:
                jaxrs_base = no_prefix
        elif kind == "method" and not client:
            for mapping, args, at in mappings:
                mapped, methods = _spring_mapping(mapping, args)
                for base in spring_bases:
                    for path in mapped:
                        for verb in methods:
                            add(verb, _join_parts(base, path), name, at, "spring")
            for verb, at in verbs:
                add(verb, _join_parts(jaxrs_base, paths[0][0] if paths else no_prefix), name, at, "jaxrs")
        i = max(decl_line, i) + 1 if kind else i + 1
    return endpoints


def _aspnet_route(base: str, path: str, controller: str, action: str) -> str:
    """Join a controller route and an action route the way ASP.NET Core attribute routing does.

    An action route starting with ``/`` or ``~/`` ignores the controller route; the
    ``[controller]`` and ``[action]`` tokens are replaced by the class name without its
    ``Controller`` suffix and by the method name without an ``Async`` suffix, which ASP.NET
    Core removes by default (``ListAsync`` -> ``List``).
    """
    if action.endswith("Async") and action != "Async":
        action = action[:-len("Async")]
    if path.startswith(("/", "~/")):
        route = "/" + path.lstrip("~/")
    else:
        route = _join_route("/" + base.lstrip("/") if base else "", path)
    route = re.sub(r"\[controller\]", controller, route, flags=re.IGNORECASE)
    route = re.sub(r"\[action\]", action, route, flags=re.IGNORECASE)
    return route if route.startswith("/") else "/" + route


def _cs_attr_path(code: str, open_paren: int) -> tuple[str, bool] | None:
    """The template of an attribute whose ``(`` is at ``open_paren``: its first positional
    argument (named ones such as ``Name = "x"`` and ``Order = 1`` are skipped), or None.
    ``code`` runs past the line, so an argument list spread over several lines is read whole."""
    args = _go_split_args(code[open_paren + 1:open_paren + 4000])[0]
    for arg in args:
        if not re.match(r"\w+\s*=(?!=)", arg):
            return _path_expr(arg)
    return None


def _cs_lex(source: str) -> tuple[str, str]:
    """``source`` with comments blanked (``code``), and also with the inside of every string and
    character literal blanked (``bare``). Offsets and newlines are kept.

    One pass, so whichever starts first wins: ``"*/*"`` and ``"https://x"`` are strings, not
    comments, and ``'}'`` is a character, not a brace (#576 review). Verbatim (``@"..."`` with
    ``""``), interpolated (``$"..."``) and raw (``\"\"\"...\"\"\"``) strings are handled.
    """
    code, bare = list(source), list(source)
    i, n = 0, len(source)

    def blank(buf: list, a: int, b: int) -> None:
        for k in range(a, b):
            if buf[k] != "\n":
                buf[k] = " "

    while i < n:
        ch = source[i]
        if source.startswith("//", i):
            j = source.find("\n", i)
            j = n if j < 0 else j
            blank(code, i, j)
            blank(bare, i, j)
            i = j
        elif source.startswith("/*", i):
            j = source.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(code, i, j)
            blank(bare, i, j)
            i = j
        elif ch == '"' or (ch in "@$" and re.match(r'[@$]{1,3}"', source[i:i + 4])):
            q = source.index('"', i)
            prefix = source[i:q]
            if source.startswith('"""', q):  # raw string literal
                fence = re.match(r'"{3,}', source[q:]).group(0)
                j = source.find(fence, q + len(fence))
                j = n if j < 0 else j + len(fence)
            else:
                j, verbatim = q + 1, "@" in prefix
                while j < n:
                    if source[j] == "\\" and not verbatim:
                        j += 2
                        continue
                    if source[j] == '"':
                        if verbatim and source.startswith('""', j):
                            j += 2
                            continue
                        j += 1
                        break
                    if source[j] == "\n" and not verbatim:
                        break
                    j += 1
            blank(bare, q + 1, max(q + 1, j - 1))
            i = j
        elif ch == "'":
            m = re.match(r"'(?:\\.[^']*|[^'\\\n])'", source[i:])
            if m:
                blank(bare, i + 1, i + m.end() - 1)
                i += m.end()
            else:
                i += 1
        else:
            i += 1
    return "".join(code), "".join(bare)


def _cs_chain_receiver(bare: str, j: int, chained: dict[int, tuple[str, bool]],
                       groups: dict[str, tuple[str, bool]]):
    """Follow the call chain that ends at ``bare[j]`` back to its start.

    Returns ``(receiver, prefix, start, followed)``: the name the chain starts from (``app``,
    ``api``) or None, the prefix of the nearest ``MapGroup(...)`` in the chain or of that
    name, the offset where the chain starts, and whether the chain could be followed to a
    name. Calls such as ``.WithTags("x")`` or ``.NewVersionedApi()`` add no prefix, so
    ``app.MapGroup("/api").WithTags("Items").MapGet(...)`` keeps ``/api`` (#576 review).
    """
    while j >= 0 and bare[j] == ")":
        if j in chained:
            start = _cs_chain_start(bare, j)
            ident = re.match(r"\w+", bare[start:])
            return (ident.group(0) if ident else None), chained[j], start, True
        depth, k = 0, j
        while k >= 0:  # the call's "("
            depth += {")": 1, "(": -1}.get(bare[k], 0)
            if depth == 0:
                break
            k -= 1
        name = re.search(r"(\w+)\s*(?:<[^<>()]*>)?\s*$", bare[:max(k, 0)])
        if k < 0 or not name:
            return None, None, max(k, 0), False
        j = name.start(1) - 1
        while j >= 0 and bare[j].isspace():
            j -= 1
        if j < 0 or bare[j] != ".":
            return None, None, name.start(1), False  # `GetGroup().MapGet(...)`
        j -= 1
        while j >= 0 and bare[j].isspace():
            j -= 1
    ident = re.search(r"(\w+)$", bare[:j + 1]) if j >= 0 else None
    if not ident:
        return None, None, j + 1, False
    return ident.group(1), groups.get(ident.group(1)), ident.start(1), True


def _cs_chain_start(bare: str, j: int) -> int:
    """Offset of the first name of the call chain that ends at ``bare[j]``."""
    start = j + 1
    while j >= 0:
        if bare[j] == ")":
            depth = 0
            while j >= 0:
                depth += {")": 1, "(": -1}.get(bare[j], 0)
                if depth == 0:
                    break
                j -= 1
            j -= 1
            while j >= 0 and bare[j].isspace():
                j -= 1
            name = re.search(r"(\w+)\s*(?:<[^<>()]*>)?$", bare[:j + 1])
            if not name:
                return start
            start = name.start(1)
            j = name.start(1) - 1
        else:
            ident = re.search(r"(\w+)$", bare[:j + 1])
            if not ident:
                return start
            start = ident.start(1)
            j = ident.start(1) - 1
        while j >= 0 and bare[j].isspace():
            j -= 1
        if j < 0 or bare[j] != ".":
            return start
        j -= 1
        while j >= 0 and bare[j].isspace():
            j -= 1
    return start


def _scan_aspnet(source: str, rel_path: str) -> list[dict]:
    """ASP.NET Core routes in a C# file: minimal APIs and attribute-routed controllers.

    Minimal APIs: ``app.MapGet("/items", handler)`` and the other verbs; ``app.Map("/x", h)``
    matches any verb. A group assigned to a variable (``var api = app.MapGroup("/api")``)
    prefixes the routes mapped on that variable, nested groups included. Paths that are not
    plain literals (``ApiRoutes.Base``, ``"/items" + Suffix``) are kept visible and marked
    unresolved, and so are the routes of such a group.

    Controllers: every class-level ``[Route("api/[controller]")]`` prefixes the actions marked
    ``[HttpGet]``/``[HttpPost("{id}")]``/..., with a method-level ``[Route("...")]`` when the
    verb attribute has no template of its own; an action with only ``[Route]`` answers any verb
    (``ANY``). A controller without ``[Route]`` that derives from a class in the same file uses
    that class's routes; one that derives from any other class but ``ControllerBase`` or
    ``Controller`` may inherit routes we cannot see, so its relative routes are unresolved.
    Strings, characters and comments are told apart in one pass (:func:`_cs_lex`), so braces
    and comment markers inside literals change nothing.
    """
    endpoints: list[dict] = []
    code_all, bare_all = _cs_lex(source)
    line_starts = [0] + [k + 1 for k, c in enumerate(code_all) if c == "\n"]

    def line_of(offset: int) -> int:
        lo, hi = 0, len(line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if line_starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def first_arg(open_paren: int) -> tuple[list[str], tuple[str, bool]]:
        args = _go_split_args(code_all[open_paren + 1:open_paren + 4000])[0]
        return args, (_path_expr(args[0]) if args else ("", False))

    # ── minimal APIs ─────────────────────────────────────────────────────
    # Each `.Map*(` call is read with its receiver: a name (`app`, `api`), or the `)` of a
    # chained `MapGroup(...)` (`app.MapGroup("/api").MapGet(...)`). A group assigned to a
    # variable (`var api = app.MapGroup("/api")`, on one line or continued) prefixes the
    # routes later mapped on it.
    groups: dict[str, tuple[str, bool]] = {
        name: ("{" + name + "}", False) for name in _CS_GROUP_PARAM.findall(bare_all)}
    builders = ({"app"} | set(_CS_ROUTE_BUILDER.findall(bare_all))
                | set(_CS_BUILT_APP.findall(bare_all)))
    chained: dict[int, tuple[str, bool]] = {}  # offset of a MapGroup call's ")" -> its prefix
    for m in _CS_MAP_CALL.finditer(bare_all):
        verb = m.group(1)
        j = m.start() - 1
        while j >= 0 and bare_all[j].isspace():
            j -= 1
        receiver, prefix, recv_start, followed = _cs_chain_receiver(bare_all, j, chained, groups)
        args, path = first_arg(m.end() - 1)
        if not args:
            continue
        literal = bool(re.match(r'\s*[$@]*"', args[0]))
        known = prefix is not None or receiver in builders
        if not literal and not known:
            continue  # `_mapper.Map(dto, user)` and other non-route Map calls
        if prefix is None:
            # A receiver we cannot follow (`GetGroup().MapGet(...)`) may carry a prefix.
            prefix = ("", True) if followed else ("", False)
        if verb == "Group":
            full = _join_parts(prefix, path)
            close = _go_split_args(code_all[m.end():m.end() + 4000])[1]
            if close is not None:
                chained[m.end() + close] = full
            assigned = re.search(r"\b(\w+)\s*=\s*$", bare_all[max(0, recv_start - 200):recv_start])
            if assigned:
                groups[assigned.group(1)] = full
            continue
        handler = args[1] if len(args) > 1 else ""
        ref = re.fullmatch(r"[\w.]+", handler)
        endpoints.append(_endpoint(verb or "ANY", _join_parts(prefix, path),
                                   handler.rsplit(".", 1)[-1] if ref else "unknown",
                                   rel_path, line_of(m.start()), "aspnet"))

    # ── controllers ──────────────────────────────────────────────────────
    no_prefix = ("", True)
    inherited = ("", False)
    mvc_file = bool(_CS_MVC_EVIDENCE.search(bare_all))
    class_routes: dict[str, list[tuple[str, bool]]] = {}
    # (depth before the class body, its routes, controller name, body opened yet)
    classes: list[list] = []
    depth = 0
    pending_routes: list[tuple[str, bool]] = []
    pending_verbs: list[tuple[str, tuple[str, bool] | None, int]] = []
    non_action = False
    for i, bare in enumerate(bare_all.split("\n"), 1):
        offset = line_starts[i - 1]
        for r in _CS_ROUTE_ATTR.finditer(bare):
            found = _cs_attr_path(code_all, offset + r.end() - 1)
            if found is not None:
                pending_routes.append(found)
        for v in _CS_HTTP_ATTR.finditer(bare):
            template = _cs_attr_path(code_all, offset + v.end() - 1) if v.group(2) else None
            pending_verbs.append((v.group(1), template, i))
        non_action = non_action or bool(_CS_NON_ACTION.search(bare))
        cls = _CS_CLASS.search(bare)
        method = None if cls else _CS_METHOD.search(bare)
        if cls:
            name, base_type = cls.group(1), cls.group(2) or ""
            if pending_routes:
                routes = pending_routes
            elif classes:  # a nested class without routes of its own keeps the controller's
                routes = classes[-1][1]
            elif base_type in class_routes:
                routes = class_routes[base_type]
            elif base_type and base_type not in _CS_FRAMEWORK_BASES:
                routes = [inherited]  # a base class elsewhere may carry [Route]
            else:
                routes = [no_prefix]
            controller = classes[-1][2] if classes and not pending_routes else re.sub(r"Controller$", "", name)
            # A controller without [Route] of its own or from a base class is routed by
            # convention (`{controller}/{action}` from MapControllerRoute, set elsewhere), so
            # its actions without a template get a visible but unresolved path (#576 review).
            # A plain class named `*Controller` counts only in a file that uses ASP.NET Core
            # MVC, so `class DeviceController { void TurnOn() }` elsewhere is no controller.
            conventional = (not classes and routes == [no_prefix]
                            and (base_type in _CS_FRAMEWORK_BASES
                                 or (name.endswith("Controller") and mvc_file)))
            if not classes:
                class_routes[name] = routes
            classes.append([depth, routes, controller, "{" in bare[cls.end():], conventional, name])
            pending_routes, pending_verbs, non_action = [], [], False
        elif method and non_action:
            pending_routes, pending_verbs, non_action = [], [], False
        elif method and (pending_verbs or pending_routes or (
                classes and classes[-1][4] and classes[-1][3] and depth == classes[-1][0] + 1
                and bare.lstrip().startswith("public")
                and method.group(1) not in (classes[-1][5], "Dispose")
                and not re.search(r"\b(?:static|override)\b", bare[:method.start(1)]))):
            action = method.group(1)
            bases = classes[-1][1] if classes else [no_prefix]
            controller = classes[-1][2] if classes else ""
            conventional = bool(classes) and classes[-1][4]
            verbs = pending_verbs or [("ANY", None, i)]
            for verb, template, line_no in verbs:
                if conventional and template is None and not pending_routes:
                    route = _aspnet_route("", "[controller]/[action]", controller, action)
                    endpoints.append(_endpoint(verb, (route, False), action, rel_path, line_no,
                                               "aspnet"))
                    continue
                for template_part in [template] if template is not None else pending_routes or [no_prefix]:
                    for base in bases:
                        route = _aspnet_route(base[0], template_part[0], controller, action)
                        resolved = template_part[1] and (base[1] or template_part[0].startswith(("/", "~/")))
                        endpoints.append(_endpoint(verb, (route, resolved), action, rel_path, line_no,
                                                   "aspnet"))
            pending_routes, pending_verbs = [], []
        depth += bare.count("{") - bare.count("}")
        while classes:  # close the classes whose body has ended
            top = classes[-1]
            if depth > top[0]:
                top[3] = True
                break
            if not top[3]:
                break  # declaration seen, body not opened yet (brace on the next line)
            classes.pop()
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
    ".java": _scan_jvm,
    ".kt": _scan_jvm,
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
# language in ``unsupported_languages`` instead of a bare ``count: 0``. Languages that are
# rarely HTTP servers (C, C++, Lua, Perl, Dart) are left out: a C extension, a Perl helper
# script or a Flutter client in the repo must not make a real 0 read as "not scanned".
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
    ".groovy": "Groovy",
    ".cr": "Crystal",
    ".hs": "Haskell",
    ".erl": "Erlang",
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

    # gRPC services this repo implements (#553): every source file, not only route-like names.
    from intelligence.indexer.grpc_scanner import scan_repo_servers  # pylint: disable=import-outside-toplevel
    all_endpoints.extend(scan_repo_servers(repo_root, _skip_dirs))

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
