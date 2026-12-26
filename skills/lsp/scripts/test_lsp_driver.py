"""Tests for lsp_driver.py: python3 test_lsp_driver.py [-k pattern]

Language tests copy lsp-fixtures/<lang> to a temporary git repository and start the real server
(gopls, ty or uvx, npx, jdtls); a language whose server is missing is skipped.
"""

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("lsp_driver", HERE / "lsp_driver.py")
assert spec and spec.loader
lsp = importlib.util.module_from_spec(spec)
sys.modules["lsp_driver"] = lsp
spec.loader.exec_module(lsp)


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout


def make_repo(case, files=None, fixture=None):
    tmp = tempfile.mkdtemp(prefix="lsp-test-")
    case.addClassCleanup(shutil.rmtree, tmp, True) if isinstance(case, type) else case.addCleanup(
        shutil.rmtree, tmp, True
    )
    root = Path(tmp).resolve() / "repo"
    if fixture:
        shutil.copytree(HERE / "lsp-fixtures" / fixture, root)
    else:
        root.mkdir()
    for name, text in (files or {}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return root


class FakeServer:
    """Stands in for Server in tests of lookup code: answers requests from a dict."""

    def __init__(self, answers):
        self.answers = answers

    def request(self, method, params=None, timeout=None):
        return self.answers[method]

    def _doc(self, path):
        raise AssertionError("not a file: URI")


class TestLookup(unittest.TestCase):
    def test_contained_flat_symbols_match_container_by_name(self):
        def sym(name, container, line):
            rng = {"start": {"line": line, "character": 0}, "end": {"line": line, "character": 3}}
            return {
                "name": name,
                "kind": 6,
                "containerName": container,
                "location": {"uri": "mem://a", "range": rng},
            }

        fake = FakeServer(
            {
                "workspace/symbol": [{**sym("Box", "", 0), "kind": 5}],
                "textDocument/documentSymbol": [
                    sym("get", "MyBox", 1),  # different class whose name ends with Box
                    sym("get", "Box<T>", 2),  # Box with type parameters
                    sym("get", "pkg.Box", 3),
                ],
            }
        )
        found = lsp.Server._contained(fake, "Box.get")
        self.assertEqual([f["location"]["range"]["start"]["line"] for f in found], [2, 3])


class TestText(unittest.TestCase):
    def test_positions_utf16_and_utf8(self):
        text = "a😀b\r\nxé\n"
        starts = lsp._starts(text)
        self.assertEqual(starts, [0, 5, 8])
        off = text.index("b")
        self.assertEqual(lsp._position(text, starts, off, "utf-16"), {"line": 0, "character": 3})
        self.assertEqual(lsp._position(text, starts, off, "utf-8"), {"line": 0, "character": 5})
        self.assertEqual(lsp._offset(text, starts, 0, 3, "utf-16"), off)
        self.assertEqual(lsp._offset(text, starts, 0, 5, "utf-8"), off)
        self.assertEqual(lsp._offset(text, starts, 0, 99, "utf-16"), text.index("\r"))

    def test_norm_symbol(self):
        for name, want in [
            ("fromMap(Map<String,String>)", "fromMap"),  # jdtls
            ("call(Function<BaoClient, T>) <T>", "call"),  # jdtls generic method
            ("Box<T>", "Box"),
            ("(*T).Method", "T.Method"),  # gopls
        ]:
            self.assertEqual(lsp._norm_symbol(name), want)

    def test_glob(self):
        locs = lsp.Locations(
            [
                lsp.Location("a/b/c.java", 1, 1, 1, 2, "x"),
                lsp.Location("README.md", 1, 1, 1, 2, "y"),
            ]
        )
        self.assertEqual([x.path for x in locs.where(glob="*.md")], ["README.md"])
        self.assertEqual([x.path for x in locs.where(glob="**/*.java")], ["a/b/c.java"])
        self.assertEqual([x.path for x in locs.where(glob="a/**")], ["a/b/c.java"])
        self.assertEqual([x.path for x in locs.where(text="^y$")], ["README.md"])
        self.assertIsInstance(locs[:1], lsp.Locations)

    def test_split_edit(self):
        old = "import a.Options;\nclass X { Options o; }\n"
        new = old.replace("Options", "ClientOptions")
        parts = lsp._split_edit(old, new)
        self.assertEqual(len(parts), 2)
        out = old
        for s, e, t in sorted(parts, reverse=True):
            out = out[:s] + t + out[e:]
        self.assertEqual(out, new)


def rng(line, start, end):
    return {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}}


def edit(root, *changes, enc="utf-16"):
    """A WorkspaceEdit from LSP documentChanges, as the driver gets them from a server."""
    we = {"documentChanges": list(changes)}
    e = lsp.WorkspaceEdit(str(root), we)
    e._add_workspace_edit(we, enc)
    return e


def text_edit(path, *edits):
    return {
        "textDocument": {"uri": lsp._uri(str(path)), "version": None},
        "edits": [{"range": r, "newText": t} for r, t in edits],
    }


class TestFind(unittest.TestCase):
    def test_find(self):
        root = make_repo(self, {"a.txt": "alpha beta\nalphabet alpha\n", "b.bin": "alpha\0"})
        (root / "new.txt").write_text("x alpha\n")
        hits = lsp._find("alpha", str(root))
        self.assertEqual(
            [(h.path, h.line, h.col, h.end_col) for h in hits],
            [("a.txt", 1, 1, 6), ("a.txt", 2, 10, 15), ("new.txt", 1, 3, 8)],
        )


class TestWorkspaceEdit(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(
            self,
            {
                "a.txt": "alpha beta\nalphabet alpha\n",
                "sub/b.txt": "beta alpha\n",
                "crlf.txt": "one\r\ntwo alpha\r\n",
            },
        )

    def test_apply_undo_crlf_and_create(self):
        r = self.root
        e = edit(
            r,
            text_edit(r / "a.txt", (rng(0, 0, 5), "gamma"), (rng(1, 9, 14), "gamma")),
            text_edit(r / "crlf.txt", (rng(1, 4, 9), "gamma")),
            {"kind": "create", "uri": lsp._uri(str(r / "created/c.txt"))},
            text_edit(r / "created/c.txt", (rng(0, 0, 0), "new\n")),
        )
        self.assertEqual(repr(e).split("\n")[0], "4 edits in 3 files, 1 create")
        self.assertIn("-alpha beta", repr(e))
        e.apply()
        self.assertEqual((r / "crlf.txt").read_bytes(), b"one\r\ntwo gamma\r\n")
        self.assertEqual((r / "a.txt").read_text(), "gamma beta\nalphabet gamma\n")
        self.assertEqual((r / "created/c.txt").read_text(), "new\n")
        self.assertIn("restored", e.undo())
        self.assertEqual(git(r, "status", "--short", "--untracked-files=all"), "")

    def test_utf8_positions(self):
        (self.root / "u.txt").write_text("é alpha\n")
        e = edit(self.root, text_edit(self.root / "u.txt", (rng(0, 3, 8), "beta")), enc="utf-8")
        e.apply()
        self.assertEqual((self.root / "u.txt").read_text(), "é beta\n")

    def test_stale_and_undo_skips_edited(self):
        r = self.root
        e = edit(r, text_edit(r / "a.txt", (rng(0, 6, 10), "BETA")))
        (r / "a.txt").write_text("changed\n")
        with self.assertRaises(lsp.StaleFile):
            e.apply()
        git(r, "checkout", "--", ".")
        e = edit(
            r,
            text_edit(r / "a.txt", (rng(0, 6, 10), "BETA")),
            text_edit(r / "sub/b.txt", (rng(0, 0, 4), "B")),
        )
        e.apply()
        (r / "a.txt").write_text("edited after apply\n")
        msg = e.undo()
        self.assertIn("a.txt", msg)
        self.assertEqual((r / "a.txt").read_text(), "edited after apply\n")
        self.assertEqual((r / "sub/b.txt").read_text(), "beta alpha\n")

    def test_overlap(self):
        with self.assertRaisesRegex(ValueError, "overlapping"):
            edit(
                self.root,
                text_edit(self.root / "a.txt", (rng(0, 0, 10), "x"), (rng(0, 6, 10), "y")),
            )

    def test_take_stale_location(self):
        e = edit(self.root, text_edit(self.root / "a.txt", (rng(0, 0, 5), "gamma")))
        e._rename = ("beta", "BETA")
        e.leftovers = lsp._find("beta", str(self.root))
        (self.root / "sub/b.txt").write_text("other\nlines\n")
        with self.assertRaises(lsp.StaleFile):
            e.take()

    def test_rename_file_and_second_edit(self):
        a = self.root / "a.txt"
        new = self.root / "renamed.txt"
        e = edit(
            self.root,
            text_edit(a, (rng(0, 0, 5), "AL")),
            {"kind": "rename", "oldUri": lsp._uri(str(a)), "newUri": lsp._uri(str(new))},
            # positions after the first edit: "AL beta" -> beta at 3-7
            text_edit(new, (rng(0, 3, 7), "BE")),
        )
        e.apply()
        self.assertFalse(a.exists())
        self.assertEqual(new.read_text(), "AL BE\nalphabet alpha\n")
        e.undo()
        self.assertEqual(git(self.root, "status", "--short"), "")

    def test_rename_directory(self):
        r = self.root
        (r / "sub/deep").mkdir()
        (r / "sub/deep/c.txt").write_text("gamma\n")
        git(r, "add", "-A")
        rename = {
            "kind": "rename",
            "oldUri": lsp._uri(str(r / "sub")),
            "newUri": lsp._uri(str(r / "x/new")),
        }
        e = edit(r, rename, text_edit(r / "x/new/b.txt", (rng(0, 0, 4), "BETA")))
        e.apply()
        self.assertFalse((r / "sub").exists())
        self.assertEqual((r / "x/new/b.txt").read_text(), "BETA alpha\n")
        self.assertEqual((r / "x/new/deep/c.txt").read_text(), "gamma\n")
        e.undo()
        self.assertFalse((r / "x").exists())
        self.assertEqual((r / "sub/b.txt").read_text(), "beta alpha\n")
        self.assertEqual((r / "sub/deep/c.txt").read_text(), "gamma\n")

    def test_delete_directory(self):
        r = self.root
        old, new = r / "sub/b.txt", r / "new/b.txt"
        (r / "sub/c.txt").write_text("gamma\n")
        git(r, "add", "-A")
        e = edit(
            r,
            {"kind": "rename", "oldUri": lsp._uri(str(old)), "newUri": lsp._uri(str(new))},
            {"kind": "delete", "uri": lsp._uri(str(r / "sub"))},
        )
        self.assertIn("1 move, 1 delete", repr(e))
        e.apply()
        self.assertFalse((r / "sub").exists())
        self.assertEqual(new.read_text(), "beta alpha\n")
        e.undo()
        self.assertFalse((r / "new").exists())
        self.assertEqual((r / "sub/c.txt").read_text(), "gamma\n")

    def test_move_keeps_mode_and_allows_case_change(self):
        a = self.root / "a.txt"
        a.chmod(0o755)
        for name in ("A.txt", "moved.txt"):
            new = self.root / name
            e = edit(
                self.root,
                {"kind": "rename", "oldUri": lsp._uri(str(a)), "newUri": lsp._uri(str(new))},
                text_edit(new, (rng(0, 0, 5), "AL")),
            )
            e.apply()
            names = [p.name for p in self.root.iterdir()]
            self.assertIn(name, names)
            self.assertNotIn("a.txt", names)
            self.assertEqual(new.stat().st_mode & 0o777, 0o755)
            e.undo()
            self.assertIn("a.txt", [p.name for p in self.root.iterdir()])
            self.assertEqual(a.read_text(), "alpha beta\nalphabet alpha\n")
            self.assertEqual(a.stat().st_mode & 0o777, 0o755)

    def test_create_and_delete_options(self):
        r = self.root
        a, missing = lsp._uri(str(r / "a.txt")), lsp._uri(str(r / "missing"))
        temp = {"uri": lsp._uri(str(r / "new/.temp"))}
        e = edit(
            r,
            {"kind": "create", **temp},
            {"kind": "delete", **temp, "options": {"ignoreIfNotExists": True}},
        )
        self.assertEqual(e.files(), [])
        with self.assertRaises(FileExistsError):
            edit(r, {"kind": "create", "uri": a})
        edit(r, {"kind": "delete", "uri": missing, "options": {"ignoreIfNotExists": True}})
        e = edit(
            r,
            {"kind": "create", "uri": a, "options": {"overwrite": True}},
            text_edit(r / "a.txt", (rng(0, 0, 0), "new\n")),
        )
        e.apply()
        self.assertEqual((r / "a.txt").read_text(), "new\n")


class LangCase:
    """Shared tests; subclasses set the fixture names."""

    lang = ""
    caller = ""  # file that uses the definitions
    caller_old = ""  # text in caller to break
    caller_new = ""
    defs = ""  # file with the definitions
    def_old = ""  # declaration text to rename on disk
    def_new = ""
    cls = "Greeter"
    func = ""  # the function that def_old declares
    method = "Greeter.greet"
    ambiguous = ""  # target with two symbols
    services = None  # glob of a services file the class rename leaves behind
    startup = 120

    @classmethod
    def setUpClass(cls):
        cls.root = make_repo(cls, fixture=cls.lang)
        try:
            cls.srv = lsp.start(str(cls.root), timeout=cls.startup)
        except lsp.ServerMissing as e:
            raise unittest.SkipTest(str(e)) from None
        if cls.lang == "java":  # cleanups run last-in first-out: remove the data after close
            cls.addClassCleanup(shutil.rmtree, lsp._jdtls_cmd(cls.srv.root)[-1], True)
        cls.addClassCleanup(cls.srv.close)

    def tearDown(self):
        git(self.root, "checkout", "-q", "--", ".")
        git(self.root, "clean", "-qfd", "-e", "target")
        self.srv.sync()

    def test_references(self):
        refs = self.srv.references(self.method)
        self.assertEqual(len(refs.files()), 2, refs)
        self.assertTrue(any(r.path == self.caller for r in refs), refs)

    def test_ambiguous(self):
        with self.assertRaises(lsp.AmbiguousTarget) as cm:
            self.srv.references(self.ambiguous)
        self.assertIn("[1]", str(cm.exception))
        # ty has no references for the module name in an import, which is one of the candidates
        found = [
            c.line in [r.line for r in self.srv.references(c) if r.path == c.path]
            for c in cm.exception.candidates
        ]
        self.assertGreaterEqual(sum(found), 1 if self.lang == "python" else len(found))

    def test_symbols_are_targets(self):
        name = self.cls.rsplit(":", 1)[-1]
        s = next(
            s
            for s in self.srv.symbols(name)
            if s.path == self.defs and s.text.split()[1] == name
        )
        refs = self.srv.references(s)
        self.assertIn((s.path, s.line), [(r.path, r.line) for r in refs])
        self.assertGreater(len(refs), 1)
        self.assertIn(name, self.srv.hover(s))

    def test_outline_definition_and_callers(self):
        self.assertIn(self.func.split(".")[-1], self.srv.outline(self.defs))
        callers = self.srv.callers(self.func)
        self.assertIn(self.caller, callers.files())
        call = next(c for c in callers if c.path == self.caller)
        self.assertEqual(list(self.srv.definition(call).files()), [self.defs])

    def test_line_needs_needle(self):
        with self.assertRaisesRegex(ValueError, "add a needle"):
            self.srv.references(f"{self.caller}:3")

    def changed(self, path, old, new):
        text = (self.root / path).read_text()
        self.assertIn(old, text)
        return {path: text.replace(old, new, 1)}

    def test_check_new_error_only(self):
        before = (self.root / self.caller).read_text()
        broken = self.changed(self.caller, self.caller_old, self.caller_new)
        diags = self.srv.check(broken)
        self.assertEqual(len(diags.errors()), 1, diags)
        self.assertEqual((self.root / self.caller).read_text(), before)
        self.assertEqual(self.srv.check(broken).errors()[0].path, self.caller)
        self.assertEqual(self.srv.diagnostics(self.caller, min_severity="error"), [])

    def test_check_leaves_no_diagnostics_of_unopened_file(self):
        p = str((self.root / self.caller).resolve())
        if p in self.srv._docs:
            self.srv._close_doc(p)
        broken = self.changed(self.caller, self.caller_old, self.caller_new)
        self.assertEqual(len(self.srv.check(broken).errors()), 1)
        self.assertNotIn(p, self.srv._docs)
        errs = [d for d in self.srv.diagnostics(min_severity="error") if d.path == self.caller]
        self.assertEqual(errs, [])

    def test_check_cross_file(self):
        refs = self.srv.references(self.cls)
        diags = self.srv.check(
            self.changed(self.defs, self.def_old, self.def_new), also=refs.files()
        )
        self.assertTrue(any(d.path == self.caller for d in diags.errors()), diags)
        # the callers' diagnostics are those of the disk text again
        errs = [d for d in self.srv.diagnostics(min_severity="error") if d.path == self.caller]
        self.assertEqual(errs, [])

    def test_rename_leftovers_apply_undo(self):
        ed = self.srv.rename(self.cls, "Welcomer")
        self.assertIsInstance(ed.raw, dict)
        paths = {x.path for x in ed.leftovers}
        self.assertIn("README.md", paths)
        self.assertNotIn(self.caller, paths)
        n = len(ed.leftovers)
        ed.take(ed.leftovers.where(glob="*.md"))
        self.assertLess(len(ed.leftovers), n)
        if self.services:
            self.assertEqual(ed.leftovers[0].path.split("/")[-1], "demo.Service")
            ed.take(ed.leftovers.where(glob=self.services))
        ed.apply()
        self.assertIn("Welcomer", (self.root / "README.md").read_text())
        self.assertEqual(self.srv.diagnostics(min_severity="error"), [])
        refs = self.srv.references("Welcomer")
        self.assertGreaterEqual(len(refs), 2)
        ed.undo()
        self.assertEqual(
            git(self.root, "status", "--short", "--untracked-files=all", "--", ".").replace(
                "?? target/\n", ""
            ),
            "",
        )

    def test_open_file_changed_on_disk(self):
        self.srv.diagnostics(self.caller)
        path = self.root / self.caller
        path.write_text(path.read_text().replace(self.caller_old, self.caller_new))
        self.assertEqual(len(self.srv.diagnostics(self.caller, min_severity="error")), 1)

    def test_sync_unopened(self):
        self.srv.diagnostics(self.caller)
        d = self.root / self.defs
        if str(d.resolve()) in self.srv._docs:
            self.srv._close_doc(str(d.resolve()))
        d.write_text(d.read_text().replace(self.def_old, self.def_new))
        self.assertIn("1 changed", self.srv.sync())
        deadline = time.time() + 15
        while time.time() < deadline:
            errs = self.srv.diagnostics(self.caller, min_severity="error")
            if errs:
                break
            time.sleep(0.5)
        self.assertTrue(errs)

    def test_sync_directory(self):
        d = self.root / "synced"
        d.mkdir()
        (d / "x.txt").write_text("x\n")
        self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(str(self.srv.sync(["synced"])), "0 changed, 1 created, 0 deleted")
        shutil.rmtree(d)
        self.assertEqual(str(self.srv.sync(["synced"])), "0 changed, 0 created, 1 deleted")

    def test_diagnostics_of_callers_after_write(self):
        refs = self.srv.references(self.func)
        d = self.root / self.defs
        d.write_text(d.read_text().replace(self.def_old, self.def_new))  # as an edit tool would
        self.srv.sync([self.defs])
        errs = self.srv.diagnostics(refs.files(), min_severity="error")
        self.assertTrue(any(e.path == self.caller for e in errs), errs)
        git(self.root, "checkout", "-q", "--", ".")
        self.srv.sync([self.defs])
        errs = self.srv.diagnostics(refs.files(), min_severity="error")
        self.assertEqual(errs, [])

    def test_git_index_change_syncs(self):
        self.srv.diagnostics(self.caller)
        d = self.root / self.defs
        if str(d.resolve()) in self.srv._docs:
            self.srv._close_doc(str(d.resolve()))
        d.write_text(d.read_text().replace(self.def_old, self.def_new))
        time.sleep(0.01)  # the index mtime must differ from the last check
        git(self.root, "add", self.defs)  # changes .git/index: no sync() needed
        deadline = time.time() + 15
        while time.time() < deadline:
            errs = self.srv.diagnostics(self.caller, min_severity="error")
            if errs:
                break
            time.sleep(0.5)
        self.assertTrue(errs)
        git(self.root, "reset", "-q")


class TestImplementations(unittest.TestCase):
    """One small project for each language, because the fixtures have no such pair everywhere."""

    def check(self, files, target, want):
        root = make_repo(self, files)
        try:
            srv = lsp.start(str(root), timeout=180)
        except lsp.ServerMissing as e:
            self.skipTest(str(e))
        self.addCleanup(srv.close)
        if srv.lang == "java":
            self.addCleanup(shutil.rmtree, lsp._jdtls_cmd(srv.root)[-1], True)
        self.assertIn(want, [(x.path, x.line) for x in srv.implementations(target)])

    def test_go(self):
        code = "package m\n\ntype I interface{ F() }\n\ntype A struct{}\n\nfunc (A) F() {}\n"
        self.check({"go.mod": "module m\n\ngo 1.21\n", "a.go": code}, "I", ("a.go", 5))

    def test_python(self):
        project = "[project]\nname = 'x'\nversion = '0'\n"
        code = "class I: ...\n\nclass A(I): ...\n"
        self.check({"pyproject.toml": project, "a.py": code}, "I", ("a.py", 3))

    def test_typescript(self):
        code = "export interface I { f(): void }\nexport class A implements I { f() {} }\n"
        self.check({"tsconfig.json": "{}", "a.ts": code}, "I", ("a.ts", 2))

    def test_java(self):
        pom = (HERE / "lsp-fixtures/java/pom.xml").read_text()
        d = "src/main/java/d/"
        files = {
            "pom.xml": pom,
            d + "I.java": "package d;\npublic interface I {}\n",
            d + "A.java": "package d;\npublic class A implements I {}\n",
        }
        self.check(files, "I", (d + "A.java", 2))


class SmallProject:
    """Tests that need code with errors or a layout that the fixtures do not have."""

    files: dict = {}
    broken = ""  # file with an unused import and a name without its import
    fix = ""  # title of the action that imports the name
    organize = "source.organizeImports"
    outer = inner = ""  # outer calls inner
    moves: tuple = ()

    def setUp(self):
        self.root = make_repo(self, self.files)
        try:
            self.srv = lsp.start(str(self.root), timeout=180)
        except lsp.ServerMissing as e:
            self.skipTest(str(e))
        if self.srv.lang == "java":
            self.addCleanup(shutil.rmtree, lsp._jdtls_cmd(self.srv.root)[-1], True)
        self.addCleanup(self.srv.close)

    def errors(self):
        self.srv.sync()
        files = [f for f in self.files if self.srv._lang_id(f) and (self.root / f).exists()]
        return self.srv.diagnostics(files, min_severity="error")

    def test_quick_fix(self):
        errors = [e for e in self.errors() if e.path == self.broken]
        fixes = [(e, a) for e in errors for a in self.srv.actions(e) if a.title == self.fix]
        self.assertTrue(fixes, [(e, self.srv.actions(e)) for e in errors])
        before = (self.root / self.broken).read_text()
        error, action = fixes[0]
        # The same action is offered at the place of the error.
        at = f"{error.path}:{error.line}:{error.col}"
        self.assertIn(self.fix, [a.title for a in self.srv.actions(at, only="quickfix")])
        e = action.edit()
        e.apply()
        left = [x.message for x in self.errors() if x.path == self.broken]
        self.assertNotIn(error.message, left)
        e.undo()
        self.assertEqual((self.root / self.broken).read_text(), before)

    def test_organize_imports(self):
        found = self.srv.actions(self.broken, only=self.organize)
        if self.srv.lang == "python":
            self.assertEqual(repr(found), "(no actions)")  # ty has none
            return
        self.assertIn("[0] source.organizeImports", repr(found))
        found[0].edit().apply()
        self.assertNotIn("unused", (self.root / self.broken).read_text())

    def test_callees(self):
        got = self.srv.callees(self.outer)
        want = self.srv.definition(self.inner)
        self.assertEqual([(x.path, x.line) for x in got], [(x.path, x.line) for x in want])
        self.assertGreaterEqual(len(self.srv.callees(self.outer, outside=True)), 1)

    def test_move(self):
        if not self.moves:
            with self.assertRaisesRegex(lsp.NotSupported, "rename"):
                self.srv.move(self.broken, "x")
            return
        self.assertEqual([e.path for e in self.errors() if e.path != self.broken], [])
        for old, new, user, text in self.moves:
            e = self.srv.move(old, new)
            e.apply()
            self.assertFalse((self.root / old).exists())
            self.assertIn(text, (self.root / user).read_text())
            errors = self.srv.diagnostics(user, min_severity="error")
            self.assertEqual(list(errors), [], (old, new))
            e.undo()
            self.assertEqual(git(self.root, "status", "--short"), "")
            self.assertFalse((self.root / new).exists())
        with self.assertRaises(FileNotFoundError):
            self.srv.move("nope", "x")


class TestSmallGo(SmallProject, unittest.TestCase):
    broken, fix = "a.go", 'Add import:  "strings"'
    outer, inner = "Outer", "Inner"
    files = {
        "go.mod": "module m\n\ngo 1.21\n",
        "a.go": 'package m\n\nimport unused "os"\n\nvar X = strings.ToUpper("a")\n',
        "b.go": 'package m\n\nimport "fmt"\n\nfunc Outer() { fmt.Println(Inner()) }\n\n'
        "func Inner() int { return 1 }\n",
    }


class TestSmallPython(SmallProject, unittest.TestCase):
    broken, fix = "a.py", "import pkg.mod.Thing"
    outer, inner = "outer", "inner"
    files = {
        "pyproject.toml": "[project]\nname = 'x'\nversion = '0'\n",
        "pkg/__init__.py": "",
        "pkg/mod.py": "class Thing: ...\n",
        "a.py": "x = Thing()\n",
        "b.py": "from pkg.mod import Thing\n\ndef outer(): return len(inner()), Thing()\n\n"
        "def inner() -> str: return ''\n",
    }
    moves = (
        ("pkg/mod.py", "pkg/new.py", "b.py", "from pkg.new import Thing"),
        ("pkg", "lib", "b.py", "from lib.mod import Thing"),
    )

    def test_callees(self):
        got = [(x.path, x.line) for x in self.srv.callees(self.outer)]
        self.assertIn(("b.py", 5), got)


class TestSmallTypeScript(SmallProject, unittest.TestCase):
    broken, fix = "a.ts", 'Add import from "./lib/other"'
    outer, inner = "outer", "inner"
    files = {
        "tsconfig.json": '{"compilerOptions": {"module": "esnext", "moduleResolution": "bundler"}}',
        "lib/mod.ts": "export class Thing {}\nexport const unused = 1;\n",
        "a.ts": 'import { unused } from "./lib/mod";\nimport { inner } from "./b";\n'
        "inner();\nnew Other();\n",
        "b.ts": 'import { Thing } from "./lib/mod";\nexport const t = new Thing();\n'
        "export function outer() { return String(inner()); }\n"
        "export function inner() { return 1; }\n",
        "lib/other.ts": "export class Other {}\n",
    }
    moves = (
        ("lib/mod.ts", "lib/new.ts", "b.ts", '"./lib/new"'),
        ("lib", "src/lib", "b.ts", '"./src/lib/mod"'),
    )


class TestSmallJava(SmallProject, unittest.TestCase):
    broken, fix = "src/main/java/d/A.java", "Import 'List' (java.util)"
    outer, inner = "B.outer", "B.inner"
    files = {
        "pom.xml": (HERE / "lsp-fixtures/java/pom.xml").read_text(),
        "src/main/java/d/A.java": "package d;\nimport java.util.Map; // unused\n"
        "public class A { List<String> f() { return null; } }\n",
        "src/main/java/d/B.java": "package d;\npublic class B {\n"
        "  String outer() { return String.valueOf(inner()); }\n  int inner() { return 1; }\n}\n",
        "src/main/java/e/E.java": "package e;\npublic class E {}\n",
        "src/main/java/u/U.java": "package u;\nimport d.B;\npublic class U { B b; }\n",
    }
    moves = tuple(
        (f"src/main/java/{old}", f"src/main/java/{new}", "src/main/java/u/U.java", text)
        for old, new, text in (
            ("d/B.java", "e/B.java", "import e.B;"),
            ("d/B.java", "x/y/B.java", "import x.y.B;"),  # a new package
            ("d/B.java", "d/C.java", "{ C b; }"),
            ("d", "f", "import f.B;"),
        )
    )

    def test_organize_imports(self):
        self.srv.actions(self.broken, only=self.organize)[0].edit().apply()
        self.assertNotIn("java.util.Map", (self.root / self.broken).read_text())


class TestCrash(unittest.TestCase):
    def test_start_again_after_a_crash(self):
        code = "package m\n\ntype T int\n"
        root = make_repo(self, {"go.mod": "module m\n\ngo 1.21\n", "a.go": code})
        try:
            srv = lsp.start(str(root))
        except lsp.ServerMissing as e:
            self.skipTest(str(e))
        srv._proc.kill()
        srv._proc.wait()
        with self.assertRaisesRegex(lsp.ServerExited, "log: "):
            srv.references("T")
        again = lsp.start(str(root))
        self.addCleanup(again.close)
        self.assertEqual(len(again.references("T")), 1)


class TestGo(LangCase, unittest.TestCase):
    lang, caller, defs = "go", "use.go", "greet.go"
    caller_old, caller_new = "g.Greet()", "g.Gret()"
    def_old, def_new = "func NewGreeter(", "func NewGreeterX("
    func = "NewGreeter"
    method, ambiguous, cls = "Greeter.Greet", "Greeter", "greet.go:Greeter"

    def test_many_occurrences_need_line(self):
        (self.root / "many.go").write_text("package fixture\n\n// " + "a " * 51 + "\n")
        with self.assertRaisesRegex(lsp.TargetNotFound, "51 occurrences"):
            self.srv.references("many.go:a")

    def test_rename_package(self):
        pkg = self.root / "other"
        e = self.srv.rename("other/other.go:1:other", "renamed")
        e.apply()
        self.addCleanup(lambda: e._undo is not None and e.undo())
        self.assertFalse(pkg.exists())
        self.assertIn("package renamed", (self.root / "renamed/other.go").read_text())
        e.undo()
        self.assertTrue(pkg.exists())
        self.assertFalse((self.root / "renamed").exists())
        self.assertEqual(git(self.root, "status", "--short"), "")

    def test_name_prefers_workspace_over_sdk(self):
        (self.root / "maps.go").write_text("package fixture\n\nfunc Map() {}\n")  # also sync.Map
        self.srv.sync()
        defs = self.srv.definition("Map")
        self.assertEqual([d.path for d in defs], ["maps.go"], defs)
        self.assertTrue(self.srv.definition("sync.Map")[0].abspath.endswith("/sync/map.go"))


class TestPython(LangCase, unittest.TestCase):
    lang, caller, defs = "python", "pkg/use.py", "pkg/greet.py"
    caller_old, caller_new = "g.greet()", "g.gret()"
    def_old, def_new = "def new_greeter(", "def new_greeterx("
    func = "new_greeter"
    ambiguous = "pkg/use.py:greet"

    def test_nested_class_method(self):
        (self.root / "pkg/nested.py").write_text(
            "class Box:\n    class Inner:\n        def deep(self) -> None: ...\n"
        )
        self.srv.sync()
        defs = self.srv.definition("Box.Inner.deep")
        self.assertEqual([(d.path, d.line) for d in defs], [("pkg/nested.py", 3)], defs)


class TestTypeScript(LangCase, unittest.TestCase):
    lang, caller, defs = "typescript", "src/use.ts", "src/greet.ts"
    caller_old, caller_new = "g.greet()", "g.gret()"
    def_old, def_new = "export function newGreeter(", "export function newGreeterX("
    func = "newGreeter"
    ambiguous = "src/use.ts:greet"


class TestJava(LangCase, unittest.TestCase):
    lang, caller, defs = "java", "src/main/java/demo/Use.java", "src/main/java/demo/Greeter.java"
    caller_old, caller_new = "g.greet()", "g.gret()"
    def_old, def_new = "public static Greeter newGreeter(", "public static Greeter newGreeterX("
    func = "Greeter.newGreeter"
    ambiguous = "src/main/java/demo/Greeter.java:name"
    services = "src/**/META-INF/services/*"
    startup = 180

    def test_rename_package(self):
        old, new = (self.root / "src/main/java" / d for d in ("demo", "fresh"))
        names = sorted(p.name for p in old.iterdir())
        e = self.srv.rename("src/main/java/demo/Use.java:1:demo", "fresh")
        e.apply()
        self.addCleanup(lambda: e._undo is not None and e.undo())
        self.assertFalse(old.exists())
        self.assertEqual(sorted(p.name for p in new.iterdir()), names)
        self.assertIn("package fresh;", (new / "Use.java").read_text())
        errors = self.srv.diagnostics(str(new / "Use.java"), min_severity="error")
        self.assertEqual(list(errors), [])
        e.undo()
        self.assertFalse(new.exists())
        self.assertEqual(git(self.root, "status", "--short"), "")

    def test_class_name_in_its_file_is_the_class(self):
        # the name also resolves to the constructor `Greeter(String name)` and to `new Greeter`
        target = "src/main/java/demo/Greeter.java:Greeter"
        refs = self.srv.references(target)
        self.assertIn("src/main/java/demo/Use.java", refs.files(), refs)
        hover = self.srv.hover(target)
        self.assertIn("demo.Greeter", hover)
        self.assertNotIn("Greeter(String", hover)  # the constructor's hover
        self.assertEqual([d.line for d in self.srv.definition(target)], [4])

    def test_class_name_in_a_caller_is_the_class(self):
        (self.root / "src/main/java/demo/Make.java").write_text(
            'package demo;\n\nclass Make {\n    Greeter g = new Greeter("x");\n}\n'
        )
        self.srv.sync()
        defs = self.srv.definition("src/main/java/demo/Make.java:Greeter")
        self.assertEqual([(d.path, d.line) for d in defs], [(self.defs, 4)], defs)

    def test_candidates_show_the_declaration(self):
        (self.root / "src/main/java/demo/Box.java").write_text(
            "package demo;\n\n/** Box holds one value. */\npublic class Box {\n    int Box;\n}\n"
        )
        self.srv.sync()
        with self.assertRaises(lsp.AmbiguousTarget) as cm:
            self.srv.references("src/main/java/demo/Box.java:Box")
        texts = [c.text for c in cm.exception.candidates]
        self.assertEqual(sorted(texts), ["int Box;", "public class Box {"], cm.exception)

    def test_no_class_files_written(self):
        ed = self.srv.rename(self.cls, "Welcomer")
        ed.apply()
        self.srv.diagnostics(min_severity="error")
        ed.undo()
        written = [str(p) for p in self.root.rglob("*.class")]
        self.assertEqual(written, [])

    def test_generic_method_by_name(self):
        calls = self.srv.callers("Greeter.with")
        self.assertEqual([c.path for c in calls], [self.caller], calls)

    def test_check_refuses_moves(self):
        with self.assertRaises(lsp.NotSupported):
            self.srv.rename(self.cls, "Welcomer").check(self.srv)


if __name__ == "__main__":
    unittest.main()
