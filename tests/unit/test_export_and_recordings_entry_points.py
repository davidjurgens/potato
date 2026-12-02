"""`potato export` and `python -m potato.recordings` run.

Error messages, the docs and the pre_annotation exporter's docstring said
`potato export`, which the CLI rejected as an invalid choice; only
`python -m potato.export` worked. `python -m potato.recordings export` printed
nothing and wrote nothing, because the module had no __main__ guard.
"""

import subprocess
import sys


def _run(*args):
    return subprocess.run([sys.executable, *args], capture_output=True, text=True,
                          timeout=120)


def test_potato_export_lists_the_formats():
    r = _run("-c", "import sys; sys.argv = ['potato', 'export', '--list-formats']; "
                   "from potato.flask_server import main; main()")
    assert r.returncode == 0, r.stderr[-2000:]
    assert "pre_annotation" in r.stdout


def test_python_m_potato_recordings_runs_its_cli():
    r = _run("-m", "potato.recordings", "--help")
    assert r.returncode == 0, r.stderr[-2000:]
    assert "export" in r.stdout
