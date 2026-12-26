"""Audit local Python imports, including deferred and type-only imports."""

import argparse
import ast
from collections import defaultdict
from dataclasses import asdict, dataclass
from importlib.util import resolve_name
import json
from pathlib import Path
import tokenize


@dataclass(frozen=True, order=True)
class ImportSite:
    source: str
    target: str
    line: int
    scope: str
    kind: str = "import"


class Imports(ast.NodeVisitor):
    def __init__(self, module, package, modules, packages):
        self.module = module
        self.package = package
        self.modules = modules
        self.packages = packages
        self.scope = "module"
        self.sites = set()
        self.dynamic = set()

    def visit_If(self, node):
        test = ast.unparse(node.test)
        if test in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}:
            scope = "typing"
        elif test in {"__name__ == '__main__'", "'__main__' == __name__"}:
            scope = "entrypoint" if self.scope == "module" else self.scope
        else:
            self.generic_visit(node)
            return
        self.visit_body(node.body, scope)
        for statement in node.orelse:
            self.visit(statement)

    def visit_body(self, body, scope):
        previous = self.scope
        self.scope = scope
        for statement in body:
            self.visit(statement)
        self.scope = previous

    def visit_FunctionDef(self, node):
        for expression in (*node.decorator_list, node.args, node.returns):
            if expression is not None:
                self.visit(expression)
        self.visit_body(node.body, "typing" if self.scope == "typing" else "deferred")

    visit_AsyncFunctionDef = visit_FunctionDef

    def add(self, target, line, kind="import"):
        if target != self.module and target in self.modules:
            self.sites.add(ImportSite(self.module, target, line, self.scope, kind))
        # Importing a child can initialize an ancestor package. A module
        # already executing within that package cannot initialize it again.
        parent = target.rpartition(".")[0]
        while parent:
            if parent in self.packages and not (
                self.module == parent or self.module.startswith(parent + ".")
            ):
                self.sites.add(
                    ImportSite(self.module, parent, line, self.scope, "package")
                )
            parent = parent.rpartition(".")[0]

    def visit_Import(self, node):
        for alias in node.names:
            self.add(alias.name, node.lineno)

    def visit_ImportFrom(self, node):
        name = node.module or ""
        if node.level:
            if not self.package:
                return
            name = resolve_name("." * node.level + name, self.package)
        for alias in node.names:
            child = f"{name}.{alias.name}"
            self.add(child if child in self.modules else name, node.lineno)

    def visit_Call(self, node):
        if (
            isinstance(node.func, ast.Name)
            and node.func.id in {"import_module", "__import__"}
            or isinstance(node.func, ast.Attribute)
            and node.func.attr == "import_module"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "importlib"
        ) and node.args:
            target = node.args[0]
            if isinstance(target, ast.Constant) and isinstance(target.value, str):
                name = target.value
                if name.startswith(".") and self.package:
                    name = resolve_name(name, self.package)
                self.add(name, node.lineno, "dynamic")
            else:
                self.dynamic.add((self.module, node.lineno, ast.unparse(target)))
        self.generic_visit(node)


def scan(root, directories):
    modules = {}
    packages = set()
    for directory in directories:
        for path in (root / directory).rglob("*.py"):
            parts = path.relative_to(root).with_suffix("").parts
            module = ".".join(parts)
            if path.name == "__init__.py":
                module = ".".join(parts[:-1])
                packages.add(module)
            modules[module] = path

    sites, dynamic = set(), set()
    for module, path in sorted(modules.items()):
        package = module if module in packages else module.rpartition(".")[0]
        imports = Imports(module, package, modules, packages)
        with tokenize.open(path) as source:
            imports.visit(ast.parse(source.read(), filename=str(path)))
        if module == "backend.recovery.registry" and imports.dynamic:
            config = root / "config/recovery.json"
            if config.is_file():
                reports = json.loads(config.read_text(encoding="utf-8"))["reports"]
                imports.scope = "deferred"
                for _, line, expression in imports.dynamic:
                    if expression == "module":
                        for report in reports:
                            name = report.get("adapter", "").partition(":")[0]
                            if name:
                                imports.add(name, line, "configured")
        sites.update(imports.sites)
        dynamic.update(imports.dynamic)
    return sorted(modules), sorted(sites), sorted(dynamic)


def cycle_groups(sites):
    """Return strongly connected components with more than one module."""
    graph = defaultdict(set)
    for site in sites:
        graph[site.source].add(site.target)
    indices, low = {}, {}
    stack, active, groups = [], set(), []

    def visit(node):
        indices[node] = low[node] = len(indices)
        stack.append(node)
        active.add(node)
        for target in sorted(graph.get(node, ())):
            if target not in indices:
                visit(target)
                low[node] = min(low[node], low[target])
            elif target in active:
                low[node] = min(low[node], indices[target])
        if low[node] == indices[node]:
            group = []
            while True:
                member = stack.pop()
                active.remove(member)
                group.append(member)
                if member == node:
                    break
            if len(group) > 1:
                groups.append(sorted(group))

    for node in sorted(graph):
        if node not in indices:
            visit(node)
    return sorted(groups, key=lambda group: (-len(group), group))


def boundary_violations(sites):
    """Check the shared foundation and prevent domains from loading the scheduler."""
    foundation = ("backend.common", "backend.storage")
    domains = ("backend.analytics", "backend.collectors", "backend.markets")
    for site in sites:
        source = ".".join(site.source.split(".")[:2])
        target = ".".join(site.target.split(".")[:2])
        if (
            source == foundation[0]
            and target != foundation[0]
            or source == foundation[1]
            and target not in foundation
            or source in domains
            and target == "backend.orchestration"
        ):
            yield site


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    parser.add_argument("--tests", action="store_true", help="Include test imports")
    parser.add_argument(
        "--json", action="store_true", help="Emit the graph and audit as JSON"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail for runtime cycles or boundary violations",
    )
    args = parser.parse_args(argv)
    directories = (
        ("backend", "scripts", "deploy", "tests")
        if args.tests
        else ("backend", "scripts", "deploy")
    )
    modules, sites, dynamic = scan(args.root, directories)
    runtime = [site for site in sites if site.scope != "typing"]
    eager_groups = cycle_groups(site for site in runtime if site.scope == "module")
    runtime_groups = cycle_groups(runtime)
    all_groups = cycle_groups(sites)
    violations = list(boundary_violations(runtime))
    if args.json:
        print(
            json.dumps(
                {
                    "modules": modules,
                    "imports": [asdict(site) for site in sites],
                    "cycles": {
                        "module": eager_groups,
                        "runtime": runtime_groups,
                        "including_typing": all_groups,
                    },
                    "boundary_violations": [asdict(site) for site in violations],
                    "computed_imports": [
                        {"source": source, "line": line, "expression": expression}
                        for source, line, expression in dynamic
                    ],
                },
                indent=2,
            )
        )
    else:
        pairs = {(site.source, site.target) for site in runtime}
        print(f"{len(modules)} modules, {len(pairs)} runtime dependency edges")
        print(
            f"{len(eager_groups)} module-level runtime cycle groups, "
            f"{len(runtime_groups)} including deferred imports, "
            f"{len(all_groups)} including type-only imports"
        )
        for group in runtime_groups:
            print("  " + ", ".join(group))
        for site in violations:
            print(f"  boundary {site.source}:{site.line} -> {site.target}")
        for source, line, expression in dynamic:
            print(f"  computed import {source}:{line} ({expression})")
    return int(args.check and bool(runtime_groups or violations))


if __name__ == "__main__":
    raise SystemExit(main())
