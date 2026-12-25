# Language Support

CogniRepo's AST indexer maps functions, classes, and call relationships from your codebase.
"Language support" means CogniRepo can parse source files of that language, extract symbols,
build the knowledge graph, and enable O(1) symbol lookup via hybrid retrieval.

---

## Install

```bash
pip install cognirepo                # Python only (built-in, no extras needed)
pip install cognirepo[languages]     # all supported languages
```

---

## Current support

| Language | Extensions | Status | Grammar package |
|----------|------------|--------|-----------------|
| Python | `.py` | Stable — built-in | tree-sitter-python (optional, stdlib fallback) |
| Swift | `.swift` | Stable | tree-sitter-swift |
| Kotlin | `.kt` `.kts` | Stable | tree-sitter-kotlin |
| JavaScript | `.js` `.jsx` | Stable | tree-sitter-javascript |
| TypeScript | `.ts` `.tsx` | Stable | tree-sitter-typescript |
| Java | `.java` | Stable | tree-sitter-java |
| C# | `.cs` | Stable | tree-sitter-c-sharp |
| Go | `.go` | Stable | tree-sitter-go |
| Rust | `.rs` | Stable | tree-sitter-rust |
| Ruby | `.rb` | Stable | tree-sitter-ruby |
| C++ | `.cpp` `.cc` `.h` `.hpp` | Stable | tree-sitter-cpp |
| PHP | `.php` | Stable | tree-sitter-php |

**Python is always available.** Even without `tree-sitter-python` installed, CogniRepo
falls back to the stdlib `ast` module for Python files. All other languages require the
grammar package from `cognirepo[languages]`.

---

## Planned

No further languages are planned yet — open an issue to request one.

---

## What gets extracted

For each supported file, the indexer extracts:

- **Functions** — name, line number, docstring (Python), call relationships
- **Classes** — name, line number, docstring (Python)
- **Call edges** — which functions call which (used to build the knowledge graph)

These become nodes and edges in the NetworkX knowledge graph, and entries in the
`ast_index.json` reverse index (symbol name → list of `(file, line)` locations).

### Language-specific notes

- **C++** — lookup finds free functions, inline methods, and out-of-line methods with a return
  type by their unqualified name. It reports the line containing that name. Standalone
  prototypes stay out of the index.

- **C#** — constructors (instance and static) are FUNCTION symbols named `Order.constructor` and a
  finalizer is named as declared (`~Order`). A property whose accessors have bodies
  (`get { … } set { … }`, `get => …`, or expression-bodied `int X => …`) is one FUNCTION symbol named
  `Order.X` (tagged `property`), carrying the calls from all its accessors. Graph nodes are keyed
  `file::name`, so the class prefix is what keeps a constructor — or the idiomatic
  `public Customer Customer { get … }` — from merging into the CLASS `Customer` node, and keeps two
  classes' constructors apart. So `who_calls("Wire")` answers `Order.constructor`. Auto-properties (`{ get; set; }`) are not
  symbols; calls in property/field initialisers (`= Make();`), constructor initialisers
  (`: base(x)` itself), event `add`/`remove` accessors and indexers (`this[…]`) are not attributed.
  Null-conditional calls (`a?.Foo()`) are recorded.
  MSBuild output (`obj/`, `bin/`) and `.vs/` are skipped during indexing.

- **Java** — constructors (including record compact constructors) are FUNCTION symbols named
  `Type.constructor` (for example, `Service.constructor` or `Range.constructor`), so calls made in
  them are attributed in `who_calls` without colliding with the `CLASS` node `file::Type`.

- **Swift** — an `extension Foo { … }` is indexed as a CLASS symbol named `Foo` at the extension
  site (its methods need a parent in the graph), so `lookup_symbol("Foo")` returns the type and
  each of its extensions. `init` and `deinit` are FUNCTION symbols. A computed property
  (`var x: Int { calc() }`, or a `get { … } set { … }` pair) and a property with `willSet`/`didSet`
  observers is one FUNCTION symbol named `Type.x` (tagged `property`; bare `x` at top level),
  carrying the calls from all its accessors — so `who_calls("calc")` lists `Type.x`. The type prefix
  matters because graph nodes are keyed `file::name`: without it, SwiftUI's `body` in two views of
  one file would be a single node. Each binding of a multi-binding declaration
  (`var a: Int { … }, b: Int { … }`) gets its own symbol. Stored properties without accessors are
  not symbols, and a local computed variable's calls belong to the enclosing function.
  Not attributed: calls in stored-property initialisers (`let y = make()`), including closure
  initialisers (`lazy var x: T = { make() }()`), and calls in `subscript` bodies.
  Vendored/build dirs (`Pods/`, `.build/`, `Carthage/`, `DerivedData/`) are skipped.

- **Kotlin** — `object` declarations and companion objects are CLASS symbols. Secondary
  constructors and `init { … }` blocks are FUNCTION symbols, so calls made in them are attributed.
  These members have the same name in every class, and graph nodes are keyed `file::name`, so
  they are qualified with their class: `Service.constructor`, `Service.init`, and
  `Service.Companion` for an unnamed companion object (a named one keeps its own name).
  A property whose getter or setter has a body (`val total: Int get() = sum()`,
  `var name = "" set(value) { validate(value) }`) is one FUNCTION symbol named `Type.name`
  (tagged `property`; bare `name` at top level and for extension properties, like extension
  functions), carrying the calls from both accessors. Stored properties and bodiless accessors
  (`private set`) are not symbols.
  Supertypes are recorded by simple name, including `Iface by impl` delegation. `build/` and
  `.gradle/` are skipped; `.kts` scripts, including `build.gradle.kts` / `settings.gradle.kts`,
  are indexed deliberately — they are Kotlin code and their helper functions are real symbols,
  though they count towards the Kotlin file total.
  Known limits (tree-sitter-kotlin 1.1.0):
  - **Enum entries whose body is written on one line** (`ADD { override fun f() = 1 },`) make the
    grammar fail to parse that region: the enum **and every declaration after it in the same
    file** are not indexed. The same entry bodies spread over several lines (`{`, members, `}`
    each on their own lines) are indexed correctly, as are plain enums, enums with constructor
    arguments, enums with members after `;`, and a one-line `enum class E { A, B; fun d() = x() }`.
    Files with parse errors are reported at debug level as `[parse-errors] <path>`.
  - Explicit type-argument calls (`foo<Int>(1)`) are parsed as comparisons, so those calls are
    missed.
  - Calls in property initialisers (`val x = make()`) and delegates (`by lazy { … }`) are not
    attributed to any symbol.

---

## Adding a new language

tree-sitter has grammars for 100+ languages. Adding support to CogniRepo takes ~30 minutes:

1. Find the grammar — search PyPI for `tree-sitter-<language>`
2. Add the extension mapping in `indexer/language_registry.py` `_GRAMMAR_MAP` dict:
   ```python
   ".ext": "tree_sitter_<language>",
   ```
3. Add the package to `pyproject.toml` under `[project.optional-dependencies] languages`:
   ```toml
   "tree-sitter-<language>>=0.23",
   ```
4. Add the language's build/manifest file to `interface/cli/service_detect.py` `_SERVICE_MARKERS`,
   with a `lang_hint` that names the language (e.g. `"Kotlin/Gradle"`). If it has no such file,
   add it to `_NO_MARKER_LANGUAGES` in `tests/test_language_registry_sync.py` with the reason —
   that test fails until one of the two is done.
5. Add a fixture source file and tests in `tests/test_indexer_multilang.py`
6. Open a PR — reviewer verifies `cognirepo index-repo .` works on a real project
   in that language with correct symbol extraction

No other registration is needed. The indexer, graph, retrieval, and all tools are language-agnostic
once symbols are extracted.

---

## Check what's installed

```bash
cognirepo doctor --verbose
# Shows: Language support — Python, JS, TS, Java, C#, Go, Rust, Ruby, C++, Swift, Kotlin, PHP
# (or only "Python (built-in)" if cognirepo[languages] not installed)
# A missing grammar is a warning only when the repo has files in that language (doctor exits 1);
# otherwise it is listed under -v and does not affect the exit code.
```
