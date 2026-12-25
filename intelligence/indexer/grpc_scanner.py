# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
gRPC services a repo implements and gRPC stubs it creates (#553).

``cognirepo org rewire`` only matched HTTP clients to HTTP routes, so services that talk over gRPC
(``pb.NewCartServiceClient(conn)``) got no ``CALLS_API`` edges at all. This module finds both sides
by the ``.proto`` service name:

* servers, written into ``endpoints.json`` as ``{"method": "GRPC", "path_pattern": "CartService",
  "framework": "grpc"}``: Go ``RegisterCartServiceServer``, Python ``add_CartServiceServicer_to_server``
  or a class subclassing ``CartServiceServicer``, Node ``server.addService(x.CartService.service, ...)``,
  Java ``extends CartServiceGrpc.CartServiceImplBase``, C# ``: CartService.CartServiceBase``;
* clients, written into ``http_calls.json`` as ``{"method": "GRPC", "url_pattern": "CartService"}``:
  Go ``NewCartServiceClient``, Python ``CartServiceStub(channel)``, Java
  ``CartServiceGrpc.newBlockingStub/newStub/newFutureStub``, C# ``new CartService.CartServiceClient``,
  Node ``new x.CartService(address, credentials)``.

``wire_cross_service_edges`` then matches them like any call and route: same method, same pattern.

Generated code (``*.pb.go``, ``*_pb2_grpc.py``, ``*Grpc.java``, ``genproto/``, ...) is skipped: it
declares both the client constructor and the register function, so every service carrying a copy
would otherwise look like a client and a server of everything in the ``.proto``. Registrations often
live in files whose names are not route-like (``main.go``, ``email_server.py``), so every source file
of these languages is read, behind a cheap substring check. Test files are not servers (a test that
starts the service in-process would make the repo look like it implements it), and the standard
``grpc.health.v1.Health`` and ``ServerReflection`` services, which nearly every server registers, are
ignored on both sides. Patterns run over the whole file, so a call wrapped over several lines is found.
"""
from __future__ import annotations

import os
import re

_EXTS = {".go", ".py", ".js", ".ts", ".mjs", ".cjs", ".java", ".kt", ".cs"}

_GENERATED_SUFFIXES = (
    ".pb.go", "_grpc.pb.go", ".pb.gw.go", "_pb2.py", "_pb2_grpc.py", "_pb2.pyi", "_pb2_grpc.pyi",
    "_pb.js", "_grpc_pb.js", "_pb.d.ts", "_grpc_pb.d.ts", "Grpc.java", "Grpc.kt", "Grpc.cs",
)
_GENERATED_DIRS = {"genproto", "gen", "generated", "pb", "proto_gen", "protogen"}

_GO = (".go",)
_PY = (".py",)
_JS = (".js", ".ts", ".mjs", ".cjs")
_JVM = (".java", ".kt")
_CS = (".cs",)

# Standard services almost every gRPC server registers and every health checker calls: linking on them
# would connect every service to every other one.
_IGNORED_SERVICES = frozenset({"Health", "ServerReflection"})

# Test files register services in-process; they are not the service's implementation.
_TEST_FILE = re.compile(
    r"(?:_test\.go|^test_.*\.py|_test\.py|\.(?:test|spec)\.(?:js|ts|mjs|cjs)|Tests?\.(?:java|kt)|Tests?\.cs)$"
)

# Servers: (extensions, regex whose group 1 is the service name)
_SERVER_PATTERNS = [
    (_GO, re.compile(r"\bRegister(\w+?)Server\s*\(")),
    (_PY, re.compile(r"\badd_(\w+?)Servicer_to_server\s*\(")),
    (_PY, re.compile(r"\bclass\s+\w+\s*\([^)]*?\b(\w+?)Servicer\s*\)")),
    (_JS, re.compile(r"\baddService\s*\(\s*(?:[\w]+\.)*(\w+)\.service\b")),
    (_JVM, re.compile(r"(?:\bextends|:)\s+(?:[\w.]+\.)?(\w+?)Grpc\.\w+ImplBase\b")),
    # grpc-kotlin: ``class CartService : CartServiceGrpcKt.CartServiceCoroutineImplBase()``
    (_JVM, re.compile(r":\s*(?:[\w.]+\.)?(\w+?)GrpcKt\.\w*CoroutineImplBase\b")),
    (_CS, re.compile(r":\s*(?:[\w.]+\.)?(\w+)\.\1Base\b")),
]

# Clients
_CLIENT_PATTERNS = [
    (_GO, re.compile(r"\bNew(\w+?)Client\s*\(\s*\w")),
    (_PY, re.compile(r"\b(\w+?)Stub\s*\(\s*\w")),
    (_JVM, re.compile(r"\b(\w+?)Grpc\s*\.\s*new(?:Blocking|Future)?Stub\s*\(")),
    # grpc-kotlin: ``CartServiceGrpcKt.CartServiceCoroutineStub(channel)``
    (_JVM, re.compile(r"\b(\w+?)GrpcKt\s*\.\s*\w*CoroutineStub\s*\(")),
    (_CS, re.compile(r"\bnew\s+(?:[\w.]+\.)?(\w+)\.\1Client\s*\(")),
    (_JS, re.compile(r"\bnew\s+\w+(?:\.\w+)*\.(\w+Service)\s*\(\s*[\w.`'\"]")),
]
_SERVER_MARKERS = ("Register", "Servicer", "addService", "ImplBase", "Base")
_CLIENT_MARKERS = ("Client(", "Stub(", "Stub (", "Client (", "Client\n", "Stub\n", "Grpc", "new ")

# Go files that only use the generated client often never mention grpc (the connection is made
# elsewhere): see _client_file.
_GO_IMPORT = re.compile(r'^\s*(?:import\s+)?(?:(\w+)\s+)?"([^"]+)"', re.MULTILINE)


_FN_DEFS = {
    ".go": re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?(\w+)\s*[\[(]"),
    ".py": re.compile(r"^\s*(?:async\s+)?def\s+(\w+)\s*\("),
    ".java": re.compile(r"^\s*(?:@\w+\s+)*(?:(?:public|private|protected|static|final|synchronized)\s+)+"
                        r"[\w<>\[\],.? ]+?\s+(\w+)\s*\("),
    ".kt": re.compile(r"^\s*(?:\w+\s+)*fun\s+(?:<[^>]*>\s*)?(?:\w+\.)?(\w+)\s*\("),
    ".cs": re.compile(r"^\s*(?:\[[^\]]*\]\s*)*(?:(?:public|private|protected|internal|static|async|override|virtual)"
                      r"\s+)+[\w<>\[\],.? ]+?\s+(\w+)\s*\("),
}
_JS_FN = re.compile(r"(?:function\s+(\w+)|(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:function\b|\()"
                    r"|^\s*(?:async\s+)?(\w+)\s*\([^)]*\)\s*\{)")


def _enclosing_function(lines: list[str], idx: int, ext: str) -> str:
    """Name of the function or method that line ``idx`` sits in (Go receivers included)."""
    pattern = _FN_DEFS.get(ext)
    for i in range(idx, -1, -1):
        if pattern is not None:
            m = pattern.search(lines[i])
            if m:
                return m.group(1)
        else:
            m = _JS_FN.search(lines[i])
            if m and (name := next(g for g in m.groups() if g)) not in ("if", "for", "while", "switch", "catch"):
                return name
    return "unknown"


def is_generated(rel_path: str) -> bool:
    """True for protoc output, which declares both sides of every service."""
    name = os.path.basename(rel_path)
    if name.endswith(_GENERATED_SUFFIXES):
        return True
    parts = rel_path.replace("\\", "/").split("/")[:-1]
    return any(p in _GENERATED_DIRS for p in parts)


def _uses_grpc(source: str) -> bool:
    return "grpc" in source.lower()


# Path segments that mark generated protobuf/gRPC packages: ``.../genproto``, ``.../cartpb``,
# ``gen/go/cart/v1`` (buf's default layout), ``api/cart/v1alpha1``. A version segment alone
# (``go-redis/v9``) is not enough: ``redis.NewFailoverClient`` is not gRPC.
_PROTO_SEGMENTS = frozenset({"gen", "generated", "api", "apis", "rpc", "grpc", "pb", "protos"})
# What a repo declares about its own services: ``service CartService {`` in a .proto file, or the
# constructor protoc-gen-go-grpc writes (``func NewCartServiceClient(cc grpc.ClientConnInterface)``).
_PROTO_SERVICE = re.compile(r"^\s*service\s+(\w+)\s*\{", re.MULTILINE)
_GO_GENERATED_CLIENT = re.compile(r"\bfunc\s+New(\w+?)Client\s*\(\s*\w+\s+grpc\.ClientConnInterface\b")
_GO_QUALIFIED_CLIENT_NAME = re.compile(r"\b(\w+)\.New(\w+?)Client\s*\(")


def _is_proto_package(path: str) -> bool:
    """Whether a Go import path looks like generated protobuf code."""
    for seg in path.lower().split("/"):
        if "proto" in seg or seg.endswith("pb") or seg in _PROTO_SEGMENTS:
            return True
    return False


def _go_proto_aliases(source: str) -> set[str]:
    """Names under which ``source`` imports protobuf packages."""
    aliases = set()
    for alias, path in _GO_IMPORT.findall(source):
        if _is_proto_package(path):
            aliases.add(alias or path.rstrip("/").rsplit("/", 1)[-1])
    return aliases


def _client_file(source: str, ext: str, known: "frozenset[str] | set[str]" = frozenset()) -> bool:
    """Whether to read ``source`` for stubs.

    Go files that only use the generated client often never mention grpc, so ``pkg.NewXClient(``
    counts when ``pkg`` is imported from a protobuf-looking path, or when ``X`` is a service the repo
    declares itself (a ``.proto`` file or protoc output found by :func:`known_services`).
    """
    if _uses_grpc(source):
        return True
    if ext not in _GO:
        return False
    aliases = _go_proto_aliases(source)
    return any(m.group(1) in aliases or m.group(2) in known
               for m in _GO_QUALIFIED_CLIENT_NAME.finditer(source))


def known_services(repo_root: str, skip_dirs: "set[str]") -> set[str]:
    """Services declared in the repo's ``.proto`` files and generated Go clients."""
    names: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fname in filenames:
            if not (fname.endswith(".proto") or fname.endswith("_grpc.pb.go")):
                continue
            try:
                with open(os.path.join(dirpath, fname), encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            pattern = _PROTO_SERVICE if fname.endswith(".proto") else _GO_GENERATED_CLIENT
            names.update(pattern.findall(text))
    return names


def is_test_file(rel_path: str) -> bool:
    """True for unit/integration test files, which start services in-process."""
    return bool(_TEST_FILE.search(os.path.basename(rel_path)))


def _implementation(source: str, m: "re.Match[str]") -> str:
    """The type that implements the service: the class declared with the match, or the impl argument.

    ``pb.RegisterCartServiceServer(srv, &cartService{})`` -> ``cartService``;
    ``add_CartServiceServicer_to_server(CartService(), server)`` -> ``CartService``;
    ``class CartService(demo_pb2_grpc.CartServiceServicer)`` -> ``CartService``.
    """
    line_start = source.rfind("\n", 0, m.start()) + 1
    cls = re.search(r"\bclass\s+(\w+)", source[line_start:m.end()])
    if cls:
        return cls.group(1)
    if not m.group(0).rstrip().endswith("("):
        return ""
    from intelligence.indexer.endpoint_scanner import _go_split_args  # pylint: disable=import-outside-toplevel
    args, _ = _go_split_args(source[m.end():m.end() + 2000])
    text = m.group(0)
    pick = 0 if text.startswith("add_") else 1  # Python: (impl, server); Go and Node: (server, impl)
    if len(args) <= pick:
        return ""
    ref = re.match(r"&?\s*(?:new\s+)?([\w.]+)", args[pick])
    return ref.group(1).rsplit(".", 1)[-1] if ref else ""


def _ext(rel_path: str) -> str:
    return os.path.splitext(rel_path)[1]


def _line_index(source: str, offset: int) -> int:
    """0-based line of ``offset`` in ``source``."""
    return source.count("\n", 0, offset)


def _in_comment_or_import(lines: list[str], idx: int) -> bool:
    return lines[idx].lstrip().startswith(("//", "#", "*", "import ", "from "))


def scan_grpc_servers(source: str, rel_path: str) -> list[dict]:
    """gRPC services implemented in one file, as endpoints (test files and generated code excluded)."""
    if (is_generated(rel_path) or is_test_file(rel_path) or not _uses_grpc(source)
            or not any(m in source for m in _SERVER_MARKERS)):
        return []
    endpoints: list[dict] = []
    seen: set[str] = set()
    ext = _ext(rel_path)
    lines = source.splitlines()
    found = []
    for exts, pattern in _SERVER_PATTERNS:
        if ext in exts:
            found.extend(pattern.finditer(source))
    for m in sorted(found, key=lambda match: match.start()):
        service = m.group(1)
        i = _line_index(source, m.start())
        if not service or service in seen or service in _IGNORED_SERVICES or _in_comment_or_import(lines, i):
            continue
        seen.add(service)
        endpoints.append({
            "method": "GRPC",
            "path_pattern": service,
            "function": _implementation(source, m) or _enclosing_function(lines, i, ext),
            "file": rel_path,
            "line": i + 1,
            "framework": "grpc",
        })
    return endpoints


def scan_grpc_clients(source: str, rel_path: str,
                      known: "frozenset[str] | set[str]" = frozenset()) -> list[dict]:
    """gRPC stubs created in one file, as calls (``known``: services the repo declares)."""
    ext = _ext(rel_path)
    if (is_generated(rel_path) or not any(m in source for m in _CLIENT_MARKERS)
            or not _client_file(source, ext, known)):
        return []
    calls: list[dict] = []
    seen: set[tuple[str, str]] = set()
    lines = source.splitlines()
    found = []
    for exts, pattern in _CLIENT_PATTERNS:
        if ext in exts:
            found.extend(pattern.finditer(source))
    for m in sorted(found, key=lambda match: match.start()):
        service = m.group(1)
        i = _line_index(source, m.start())
        if not service or service in _IGNORED_SERVICES or _in_comment_or_import(lines, i):
            continue
        caller = _enclosing_function(lines, i, ext)
        if (service, caller) in seen:
            continue
        seen.add((service, caller))
        calls.append({
            "caller_function": caller,
            "caller_file": rel_path,
            "caller_line": i + 1,
            "url_pattern": service,
            "method": "GRPC",
            "client_library": "grpc",
        })
    return calls


def _walk(repo_root: str, skip_dirs: "set[str]"):
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fname in filenames:
            if os.path.splitext(fname)[1] not in _EXTS:
                continue
            abs_path = os.path.join(dirpath, fname)
            rel_path = os.path.relpath(abs_path, repo_root)
            if is_generated(rel_path):
                continue
            try:
                with open(abs_path, encoding="utf-8", errors="replace") as f:
                    yield rel_path, f.read()
            except OSError:
                continue


def scan_repo_servers(repo_root: str, skip_dirs: "set[str]") -> list[dict]:
    """Every gRPC service implemented under ``repo_root``."""
    found: list[dict] = []
    for rel_path, source in _walk(repo_root, skip_dirs):
        found.extend(scan_grpc_servers(source, rel_path))
    return found


def scan_repo_clients(repo_root: str, skip_dirs: "set[str]") -> list[dict]:
    """Every gRPC stub created under ``repo_root``."""
    found: list[dict] = []
    known = known_services(repo_root, skip_dirs)
    for rel_path, source in _walk(repo_root, skip_dirs):
        found.extend(scan_grpc_clients(source, rel_path, known))
    return found
