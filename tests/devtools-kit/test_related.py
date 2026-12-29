"""Which tests a change selects, in several languages and test systems."""

import subprocess
import sys

import pytest


def select(repo, changed, *patterns):
    repo.write("changed.txt", "\n".join(changed) + "\n")
    result = repo.run(
        "devtools/lib/related_tests.py",
        "--changed",
        str(repo.root / "changed.txt"),
        *patterns,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.split(), result.stderr


PY = "tests/**/test_*.py"


def python_project(repo):
    repo.write("engine/farm.py", "def open_session():\n    return 1\n")
    repo.write("engine/book.py", "from engine import (\n    farm,\n)\n")
    repo.write("engine/text.py", "def split_text():\n    return 1\n")
    repo.write("engine/__init__.py", "")
    repo.write("tests/test_farm_retry.py", "x = 1\n")
    repo.write("tests/test_library.py", "from engine import book\n")
    repo.write("tests/test_split.py", "from engine.text import split_text\n")
    repo.write("tests/unit/test_other.py", "x = 1\n")


def test_name_and_imports_through_other_files(repo):
    python_project(repo)
    tests, why = select(repo, ["engine/farm.py"], PY)
    assert tests == ["tests/test_farm_retry.py", "tests/test_library.py"]
    assert "named like engine/farm.py" in why and "through engine/book.py" in why


def test_changed_test_and_its_group(repo):
    python_project(repo)
    mark = "import pytest\npytestmark = pytest.mark.sound\n"
    repo.write("tests/test_split.py", mark)
    repo.write("tests/unit/test_other.py", mark)
    tests, why = select(repo, ["tests/test_split.py"], PY)
    assert tests == ["tests/test_split.py", "tests/unit/test_other.py"]
    assert "group sound, like tests/test_split.py" in why


def test_group_named_like_the_folder(repo):
    python_project(repo)
    repo.write("tests/unit/test_other.py", "# group: engine\n")
    assert "tests/unit/test_other.py" in select(repo, ["engine/text.py"], PY)[0]


def test_groups_about_how_a_test_runs_do_not_spread(repo):
    python_project(repo)
    marks = "".join(f"@pytest.mark.{name}\n" for name in ("slow", "nightly"))
    repo.write("tests/test_split.py", marks)
    repo.write("tests/unit/test_other.py", marks)
    assert len(select(repo, ["tests/test_split.py"], PY)[0]) == 2
    settings = repo.root / "devtools/lib/inputs.txt"
    settings.write_text(
        settings.read_text().replace("broad groups:\n", "broad groups: nightly\n")
    )
    assert select(repo, ["tests/test_split.py"], PY)[0] == ["tests/test_split.py"]


def test_an_unrelated_change_selects_every_test(repo):
    python_project(repo)
    repo.write("settings.yml")
    tests, why = select(repo, ["engine/farm.py", "settings.yml"], PY)
    assert len(tests) == 4 and "no test is related to settings.yml" in why


def test_a_data_file_named_in_the_code(repo):
    python_project(repo)
    repo.write("voices.json", "{}")
    repo.write("engine/text.py", "FILE = 'voices.json'\n")
    assert select(repo, ["voices.json"], PY)[0] == ["tests/test_split.py"]


def test_deleted_file_and_conftest(repo):
    python_project(repo)
    (repo.root / "engine/text.py").unlink()
    assert select(repo, ["engine/text.py"], PY)[0] == ["tests/test_split.py"]
    repo.write("tests/unit/conftest.py", "")
    assert select(repo, ["tests/unit/conftest.py"], PY)[0] == [
        "tests/unit/test_other.py"
    ]


def test_changed_function_named_in_a_test(repo):
    python_project(repo)
    repo.write("tests/unit/test_other.py", "call('open_session')\n")
    repo.commit()
    repo.write("engine/farm.py", "def open_session():\n    return 2\n")
    tests, why = select(repo, ["engine/farm.py"], PY)
    assert "tests/unit/test_other.py" in tests and "names open_session" in why


def test_without_a_list_every_test_is_printed(repo):
    python_project(repo)
    result = repo.run("devtools/lib/related_tests.py", PY)
    assert len(result.stdout.split()) == 4
    assert repo.run("devtools/lib/related_tests.py", "none/*.py").returncode == 1


@pytest.mark.parametrize(
    ("first", "second", "text"),
    [
        ("tests/InvoiceTest.php", "tests/TaxTest.php", "/** @group money */"),
        ("tests/InvoiceTest.php", "tests/TaxTest.php", "#[Group('money')]"),
        ("a/InvoiceTest.java", "b/TaxTest.java", '@Tag("money")'),
        ("a/InvoiceTests.cs", "b/TaxTests.cs", '[Category("money")]'),
        ("a/InvoiceTests.cs", "b/TaxTests.cs", '[Trait("Category", "money")]'),
        ("a/invoice.spec.ts", "b/tax.spec.ts", "test('adds @money', () => {})"),
        ("a/invoice.spec.ts", "b/tax.spec.ts", "test('adds', { tag: '@money' }, f)"),
        ("a/invoice.test.js", "b/tax.test.js", "// group: money"),
        ("a/invoice.bats", "b/tax.bats", "# bats file_tags=money, other"),
        ("a/invoice_test.go", "b/tax_test.go", "//go:build money"),
    ],
)
def test_groups_of_other_test_systems(repo, first, second, text):
    repo.write(first, f"\n{text}\n")
    repo.write(second, f"\n{text}\n")
    folder, _, ending = first.partition("/")
    third = f"c/Zebra{ending[len('invoice') :]}"
    repo.write(third, "nothing\n")
    tests, _ = select(repo, [first], f"{folder}/*", "b/*", "tests/*", "c/*")
    assert tests == sorted({first, second})


@pytest.mark.parametrize(
    ("source", "test", "text"),
    [
        (
            "src/price.ts",
            "tests/cart.test.ts",
            "import {\n  add,\n} from '../src/price'\n",
        ),
        (
            "src/price/index.ts",
            "tests/cart.test.ts",
            "import { add } from '../src/price'\n",
        ),
        (
            "src/price.js",
            "tests/cart.test.js",
            "const { add } = require('../src/price')\n",
        ),
        ("src/Price.php", "tests/CartTest.php", "<?php\nnew Price(1);\n"),
        ("shop/price.go", "shop/cart_test.go", "package shop\n"),
        ("bin/price", "tests/cart.bats", 'run "$ROOT/bin/price" --help\n'),
    ],
)
def test_use_in_other_languages(repo, source, test, text):
    repo.write(source, "#!/bin/sh\n")
    repo.write(test, text)
    repo.write(
        test.replace("cart", "zebra").replace("Cart", "Zebra").replace("shop/", "zoo/"),
        "nothing\n",
    )
    ending = test.rsplit("/", 1)[1][4:]
    assert select(repo, [source], f"*{ending}")[0] == [test]


def test_as_part_of_validate(repo):
    python_project(repo)
    repo.item(
        "40-tests",
        'devtools/lib/related_tests.py "tests/**/test_*.py" > "$PWD/../ran.txt"',
        inputs="engine/ tests/",
    )
    repo.commit()
    repo.git("switch", "-q", "-c", "work")
    repo.write("engine/farm.py", "def open_session():\n    return 3\n")
    ran = repo.root.parent / "ran.txt"
    assert repo.validate("--changed").returncode == 0
    assert ran.read_text().split() == [
        "tests/test_farm_retry.py",
        "tests/test_library.py",
    ]
    assert repo.validate("--only", "tests").returncode == 0
    assert len(ran.read_text().split()) == 4


@pytest.mark.parametrize(
    "text",
    [
        'TOOL = ROOT / "tools" / "bin" / "packer"\n',
        'TOOL = ROOT / "packer"\n',
        'TOOL = os.path.join(ROOT, "tools", "bin", "packer")\n',
    ],
)
def test_a_path_built_from_parts(repo, text):
    repo.write("tools/bin/packer", "#!/bin/sh\n")
    repo.write("tests/test_one.py", text)
    repo.write("tests/test_two.py", "x = 1\n")
    tests, why = select(repo, ["tools/bin/packer"], PY)
    assert tests == ["tests/test_one.py"], why


def test_declared_inputs(repo):
    python_project(repo)
    repo.write("tests/unit/test_other.py", "# inputs: engine/ *.toml\n")
    assert "tests/unit/test_other.py" in select(repo, ["engine/text.py"], PY)[0]
    assert select(repo, ["conf/a.toml"], PY)[0] == ["tests/unit/test_other.py"]


def test_audit_catches_indirect_inputs_and_keeps_failures_visible(repo):
    repo.write("engine/prices.py", "cost = 0\n")
    repo.write("data/renamed.csv", "0\n")
    repo.write("engine/shared.py", "ready = False\n")
    repo.write("tests/test_prices.py", "pass\n")
    repo.write("tests/test_renamed.py", "pass\n")
    repo.write(
        "tests/test_import.py", "from engine.shared import ready\nassert ready\n"
    )
    dynamic = "from importlib import import_module\nassert import_module('engine.' + 'prices').cost\n"
    lookup = 'from pathlib import Path\nassert next(Path("data").glob("*.csv")).read_text().strip() == "1"\n'
    repo.write("tests/test_lookup.py", lookup)
    repo.write("tests/test_dynamic.py", dynamic)
    changed = ["engine/prices.py", "data/renamed.csv", "engine/shared.py"]
    chosen, _ = select(repo, changed, PY)
    assert chosen == [
        "tests/test_import.py",
        "tests/test_prices.py",
        "tests/test_renamed.py",
    ]
    selected = repo.write("selected.txt", "\n".join(chosen))
    report = subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import runpy
for path in sorted(Path("tests").glob("test_*.py")):
    try:
        runpy.run_path(str(path))
    except AssertionError:
        print(path.as_posix())
""",
        ],
        cwd=repo.root,
        env=repo.env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    failed = repo.write("failed.txt", report.stdout + "./tests/test_lookup.py\n")
    args = ("devtools/lib/related_tests.py", "--audit", str(selected), str(failed))
    repo.write("tests/test_dynamic.py", "# inputs: engine/prices.py\n" + dynamic)
    repo.write("tests/test_lookup.py", "# inputs: data/\n" + lookup)
    # The audit uses the saved selection, even after the dependency comments change.
    result = repo.run(*args, DEVTOOLS_CHANGED="unused")
    assert result.returncode == 1 and not result.stdout
    assert "3 selected, 3 failed, 2 missed" in result.stderr
    assert "missed tests/test_dynamic.py" in result.stderr
    assert "missed tests/test_lookup.py" in result.stderr
    assert "missed tests/test_import.py" not in result.stderr
    assert "inputs:" in result.stderr
    chosen, _ = select(repo, changed, PY)
    selected.write_text("\n".join(chosen))
    result = repo.run(*args)
    assert result.returncode == 1
    assert "5 selected, 3 failed, 0 missed" in result.stderr
    failed.write_text("")
    assert repo.run(*args).returncode == 0


def test_audit_rejects_bad_reports_and_selection_options(repo):
    selected = repo.write("chosen files", "tests/with spaces.py\n")
    failed = repo.write("failed", "tests/with spaces.py\n")
    args = ("devtools/lib/related_tests.py", "--audit", str(selected), str(failed))
    assert "1 selected, 1 failed, 0 missed" in repo.run(*args).stderr
    for extra in ("--explain", "--all", PY):
        assert repo.run(*args, extra).returncode == 2
    for path in ("/wrong.py", "../other", "."):
        failed.write_text(path)
        assert repo.run(*args).returncode == 2
    failed.write_text("tests/with spaces.py::TestOrders::test_total[param]")
    invalid = repo.run(*args)
    assert invalid.returncode == 2 and "remove the :: test ID" in invalid.stderr
    assert "missed" not in invalid.stderr
    failed.unlink()
    assert repo.run(*args).returncode == 2
    assert repo.run(args[0]).returncode == 2
