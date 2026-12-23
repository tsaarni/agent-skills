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
        self.srv.references(cm.exception.candidates[1])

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
