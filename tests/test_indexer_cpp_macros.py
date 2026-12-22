# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""C++ annotation macros before class names and after function parameter lists (#548)."""

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language

pytest.importorskip("tree_sitter_cpp")


def _extract(src: bytes) -> list[dict]:
    tree = Parser(_get_language(".cpp")).parse(src)
    return _extract_symbols_ts(tree, src, ".cpp")


def _pairs(src: bytes) -> list[tuple[str, str]]:
    return [(s["name"], s["type"]) for s in _extract(src)]


def test_issue_548_repro_lockable_mutex_and_exclusive_lock():
    """Exact reproduction snippet from #548 (leveldb port/port_stdcxx.h)."""
    src = b"""\
class LOCKABLE Mutex {
 public:
  void Lock() EXCLUSIVE_LOCK_FUNCTION() { mu_.lock(); }
};
"""
    syms = _extract(src)
    assert [(s["name"], s["type"]) for s in syms] == [
        ("Mutex", "CLASS"),
        ("Lock", "FUNCTION"),
    ]
    lock_sym = next(s for s in syms if s["name"] == "Lock")
    assert lock_sym["start_line"] == 3
    assert lock_sym["calls"] == ["lock"]


def test_leveldb_mutex_and_condvar_header():
    """Realistic leveldb port_stdcxx.h layout with defaulted ctors and multiple methods."""
    src = b"""\
namespace leveldb {
namespace port {

class LOCKABLE Mutex {
 public:
  Mutex() = default;
  ~Mutex() = default;

  Mutex(const Mutex&) = delete;
  Mutex& operator=(const Mutex&) = delete;

  void Lock() EXCLUSIVE_LOCK_FUNCTION() { mu_.lock(); }
  void Unlock() UNLOCK_FUNCTION() { mu_.unlock(); }
  void AssertHeld() ASSERT_EXCLUSIVE_LOCK() {}

 private:
  friend class CondVar;
  std::mutex mu_;
};

class CondVar {
 public:
  explicit CondVar(Mutex* mu) : mu_(mu) {}
  void Signal() { cv_.notify_one(); }
};

}  // namespace port
}  // namespace leveldb
"""
    syms = _extract(src)
    assert [(s["name"], s["type"]) for s in syms] == [
        ("Mutex", "CLASS"),
        ("Lock", "FUNCTION"),
        ("Unlock", "FUNCTION"),
        ("AssertHeld", "FUNCTION"),
        ("CondVar", "CLASS"),
        ("Signal", "FUNCTION"),
    ]
    by_name = {s["name"]: s for s in syms}
    assert by_name["Lock"]["calls"] == ["lock"]
    assert by_name["Unlock"]["calls"] == ["unlock"]
    assert by_name["Signal"]["calls"] == ["notify_one"]


@pytest.mark.parametrize(("src", "expected"), [
    (
        b"class LEVELDB_EXPORT DB {\n public:\n  void Open() { init(); }\n  void Close() { done(); }\n};\n",
        [("DB", "CLASS"), ("Open", "FUNCTION"), ("Close", "FUNCTION")],
    ),
    (
        b"class LEVELDB_EXPORT DB : public Base {\n public:\n  void Open() {}\n};\n",
        [("DB", "CLASS"), ("Open", "FUNCTION")],
    ),
    (
        b"class API_EXPORT ALIGNAS_16 MyClass final : public Base {\n  void Foo() {}\n};\n",
        [("MyClass", "CLASS"), ("Foo", "FUNCTION")],
    ),
    (
        b"class ALIGNED(16) MyAligned : public Base {\n public:\n  void Run() { work(); }\n};\n",
        [("MyAligned", "CLASS"), ("Run", "FUNCTION")],
    ),
    (
        b"class EXPORT_API LOCKABLE Mutex {\n public:\n  void Lock() EXCLUSIVE_LOCK_FUNCTION() { mu_.lock(); }\n};\n",
        [("Mutex", "CLASS"), ("Lock", "FUNCTION")],
    ),
    (
        b"template <typename T>\nclass API_EXPORT Container {\n public:\n  void Push(T x) {}\n};\n",
        [("Container", "CLASS"), ("Push", "FUNCTION")],
    ),
    (
        b"template <>\nclass API_EXPORT Box<int> {\n public:\n  void Unbox() {}\n};\n",
        [("Box", "CLASS"), ("Unbox", "FUNCTION")],
    ),
    (
        b"class LOCKABLE Mutex {\n public:\n  static void Init() NO_THREAD_SAFETY_ANALYSIS { setup(); }\n};\n",
        [("Mutex", "CLASS"), ("Init", "FUNCTION")],
    ),
])
def test_class_leading_annotation_macros(src, expected):
    """Leading class macros (export, alignment, lockable) never replace the class name."""
    assert _pairs(src) == expected


@pytest.mark.parametrize(("src", "expected"), [
    (
        b"void Mutex::Lock() EXCLUSIVE_LOCK_FUNCTION() { mu_.lock(); }\n"
        b"void Mutex::Unlock() UNLOCK_FUNCTION() { mu_.unlock(); }\n"
        b"bool Mutex::TryLock() EXCLUSIVE_TRYLOCK_FUNCTION(true) { return true; }\n",
        [("Lock", "FUNCTION"), ("Unlock", "FUNCTION"), ("TryLock", "FUNCTION")],
    ),
    (
        b"class Mutex {\n public:\n"
        b"  void AssertHeld() const ASSERT_EXCLUSIVE_LOCK() {}\n"
        b"  int* PtrFn() NO_THREAD_SAFETY_ANALYSIS { return nullptr; }\n"
        b"  int* PtrFn2() EXCLUSIVE_LOCK_FUNCTION() { return nullptr; }\n"
        b"  int& RefFn() EXCLUSIVE_LOCKS_REQUIRED(mu_) { return x_; }\n"
        b"  const int& ConstRefFn() const EXCLUSIVE_LOCKS_REQUIRED(mu_) { return x_; }\n"
        b"  void MultiMacro() EXCLUSIVE_LOCK_FUNCTION() NO_THREAD_SAFETY_ANALYSIS { mu_.lock(); }\n"
        b"  void MultiBare() MACRO1 MACRO2 {}\n"
        b"  void OverrideMacro() override EXCLUSIVE_LOCK_FUNCTION() {}\n"
        b"  int Get2() const noexcept EXCLUSIVE_LOCKS_REQUIRED(mu_) { return x_; }\n"
        b"  int operator()() EXCLUSIVE_LOCKS_REQUIRED(mu_) { return x_; }\n"
        b"};\n",
        [
            ("Mutex", "CLASS"),
            ("AssertHeld", "FUNCTION"),
            ("PtrFn", "FUNCTION"),
            ("PtrFn2", "FUNCTION"),
            ("RefFn", "FUNCTION"),
            ("ConstRefFn", "FUNCTION"),
            ("MultiMacro", "FUNCTION"),
            ("MultiBare", "FUNCTION"),
            ("OverrideMacro", "FUNCTION"),
            ("Get2", "FUNCTION"),
            ("operator()", "FUNCTION"),
        ],
    ),
    (
        b"void helper() EXCLUSIVE_LOCK_FUNCTION(mu) { do_work(); }\n"
        b"static int compute(int a, int b) NO_THREAD_SAFETY_ANALYSIS { return a + b; }\n"
        b"int* ns::Mutex::Data() const NO_THREAD_SAFETY_ANALYSIS { return ptr_; }\n",
        [("helper", "FUNCTION"), ("compute", "FUNCTION"), ("Data", "FUNCTION")],
    ),
    (
        b"template <typename T>\nT Get(T x) NO_THREAD_SAFETY_ANALYSIS { return x; }\n"
        b"template <typename T>\nvoid Lock(T& m) EXCLUSIVE_LOCK_FUNCTION(m) { m.lock(); }\n",
        [("Get", "FUNCTION"), ("Lock", "FUNCTION")],
    ),
    (
        b"class LOCKABLE Mutex {\n public:\n  void Lock()\n      EXCLUSIVE_LOCK_FUNCTION() {\n    mu_.lock();\n  }\n};\n",
        [("Mutex", "CLASS"), ("Lock", "FUNCTION")],
    ),
])
def test_function_trailing_annotation_macros(src, expected):
    """Trailing annotation macros after parameter lists never replace the function name."""
    assert _pairs(src) == expected


def test_ordinary_all_caps_class_and_function_names_still_work():
    """All-caps real class and function names must still be indexed normally."""
    src = b"""\
class HTTP {
 public:
  void GET() { fetch(); }
  int POST(int x) { return x; }
};

class API_EXPORT RPC {
 public:
  void CALL() EXCLUSIVE_LOCK_FUNCTION() { send(); }
};

void PING() {}
void SEND() EXCLUSIVE_LOCK_FUNCTION() { transmit(); }
"""
    syms = _extract(src)
    assert [(s["name"], s["type"]) for s in syms] == [
        ("HTTP", "CLASS"),
        ("GET", "FUNCTION"),
        ("POST", "FUNCTION"),
        ("RPC", "CLASS"),
        ("CALL", "FUNCTION"),
        ("PING", "FUNCTION"),
        ("SEND", "FUNCTION"),
    ]
    by_name = {s["name"]: s for s in syms}
    assert by_name["GET"]["calls"] == ["fetch"]
    assert by_name["CALL"]["calls"] == ["send"]
    assert by_name["SEND"]["calls"] == ["transmit"]


def test_non_definitions_ctors_and_elaborated_return_types():
    """Forward decls, prototypes, constructors, and elaborated return types don't emit bogus symbols."""
    src = b"""\
class LOCKABLE ForwardOnly;
class Foo make_foo() { return Foo(); }
class Foo make_foo_locked() EXCLUSIVE_LOCK_FUNCTION() { return Foo(); }
class Foo* make_foo_ptr() { return nullptr; }
class Foo braced_var { 1 };
void Proto() EXCLUSIVE_LOCK_FUNCTION();

class LOCKABLE MutexLock {
 public:
  explicit MutexLock(Mutex* mu) EXCLUSIVE_LOCK_FUNCTION(mu) : mu_(mu) { mu_->Lock(); }
  ~MutexLock() UNLOCK_FUNCTION() { mu_->Unlock(); }
  void Helper();
};
"""
    assert _pairs(src) == [
        ("make_foo", "FUNCTION"),
        ("make_foo_locked", "FUNCTION"),
        ("make_foo_ptr", "FUNCTION"),
        ("MutexLock", "CLASS"),
    ]


def test_prototype_before_constructor_does_not_steal_name():
    """A real prototype ending in `;` before a constructor must stay unindexed."""
    src = b"""\
class Widget {
 public:
  void helper();
  Widget() {}
  void run() {}
};
"""
    assert _pairs(src) == [
        ("Widget", "CLASS"),
        ("run", "FUNCTION"),
    ]


def test_end_to_end_lookup_symbol_cpp_macros(isolated_cognirepo, tmp_path):
    """ASTIndexer.index_file + lookup_symbol indexes Mutex and Lock, not the macros."""
    from data.graph.knowledge_graph import KnowledgeGraph
    from intelligence.indexer.ast_indexer import ASTIndexer
    from intelligence.indexer.language_registry import clear_cache

    _ = isolated_cognirepo
    clear_cache()
    header = tmp_path / "port_stdcxx.h"
    header.write_text(
        "class LOCKABLE Mutex {\n"
        " public:\n"
        "  void Lock() EXCLUSIVE_LOCK_FUNCTION() { mu_.lock(); }\n"
        "};\n",
        encoding="utf-8",
    )
    indexer = ASTIndexer(graph=KnowledgeGraph())
    indexer.index_file("port_stdcxx.h", str(header))
    indexer._build_reverse_index()  # pylint: disable=protected-access

    assert indexer.lookup_symbol("Mutex") == [{"file": "port_stdcxx.h", "line": 1}]
    assert indexer.lookup_symbol("Lock") == [{"file": "port_stdcxx.h", "line": 3}]
    assert indexer.lookup_symbol("LOCKABLE") == []
    assert indexer.lookup_symbol("EXCLUSIVE_LOCK_FUNCTION") == []
