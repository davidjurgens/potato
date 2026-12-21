"""Names a publish request supplies never become filesystem paths.

Two request fields used to reach ``os.path.join`` unchecked:

- a split name (``options.splits`` keys) was joined onto the staging ``data/``
  folder, so ``../../../x`` or ``/abs/x`` wrote ``x.jsonl`` wherever the server
  could write, with rows the requester controls;
- ``metadata.pretty_name`` became the archive's root folder, so ``..`` staged the
  bundle into, and zipped, the parent of the staging temp dir: the system temp
  directory and everything readable in it.

These tests run the real write path against a sandboxed temp directory.
"""

import os
import tempfile
import zipfile

import pytest

from potato.publish import targets
from potato.publish.bundle import PublishBundle, archive_name, check_split_name
from potato.publish.config import DatasetMetadata
from potato.publish.manager import PublishManager
from potato.publish.preprocessing import _partition_splits
from tests.helpers.test_utils import create_test_directory


def _bundle(splits=None, pretty_name="ds"):
    return PublishBundle(
        splits=splits if splits is not None else {"annotations": [{"a": 1}]},
        schemas=[],
        metadata=DatasetMetadata(pretty_name=pretty_name),
        config={},
        stats={},
        card_markdown="# ds\n",
    )


@pytest.fixture
def sandbox(monkeypatch):
    """A test dir with its own stand-in for the system temp directory."""
    root = create_test_directory("publish_path_safety")
    system_tmp = os.path.join(root, "system_tmp")
    outside = os.path.join(root, "outside")
    out = os.path.join(root, "out")
    for d in (system_tmp, outside, out):
        os.makedirs(d, exist_ok=True)
    monkeypatch.setattr(tempfile, "tempdir", system_tmp)
    secret = os.path.join(system_tmp, "neighbour_secret.txt")
    with open(secret, "w") as f:
        f.write("SECRET")
    return {"root": root, "tmp": system_tmp, "outside": outside, "out": out}


class TestSplitNames:
    def test_relative_traversal_split_writes_nothing_outside(self, sandbox):
        target = os.path.join(sandbox["outside"], "pwned_gold")
        # Relative to <tmp>/<staging tmpdir>/<root>/data/
        rel = os.path.relpath(target, os.path.join(sandbox["tmp"], "x", "ds", "data"))
        assert rel.startswith("..")
        with pytest.raises(ValueError, match="split name"):
            targets.write_archive(_bundle({rel: [{"username": "evil"}]}),
                                  os.path.join(sandbox["out"], "ds"))
        assert not os.path.exists(target + ".jsonl")

    def test_absolute_split_writes_nothing(self, sandbox):
        target = os.path.join(sandbox["outside"], "abs_split")
        with pytest.raises(ValueError, match="split name"):
            targets.write_archive(_bundle({target: [{"a": 1}]}),
                                  os.path.join(sandbox["out"], "ds"))
        assert not os.path.exists(target + ".jsonl")

    @pytest.mark.parametrize("data_format", ["jsonl", "csv"])
    def test_refusal_covers_every_data_format(self, sandbox, data_format):
        target = os.path.join(sandbox["outside"], "fmt")
        with pytest.raises(ValueError):
            targets.write_archive(_bundle({target: [{"a": 1}]}),
                                  os.path.join(sandbox["out"], "ds"),
                                  data_format=data_format)
        assert os.listdir(sandbox["outside"]) == []

    def test_request_splits_are_refused_before_partitioning(self):
        rows = [{"instance_id": "i1"}]
        with pytest.raises(ValueError, match="split name"):
            _partition_splits(rows, {"train": 0.5, "../../x": 0.5}, 42)

    @pytest.mark.parametrize("name", ["train", "val", "validation", "dev", "test",
                                      "annotations", "gold", "spans", "items",
                                      "phase_responses", "held-out", "fold_2"])
    def test_ordinary_names_pass(self, name):
        assert check_split_name(name) == name

    @pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "/etc/x",
                                      "../x", "x\x00", "train.jsonl", "a b",
                                      "x" * 65, 3])
    def test_bad_names_refused(self, name):
        with pytest.raises(ValueError):
            check_split_name(name)

    def test_ordinary_split_still_archives(self, sandbox):
        path = targets.write_archive(
            _bundle({"train": [{"a": 1}], "test": [{"a": 2}]}),
            os.path.join(sandbox["out"], "ds"))
        names = zipfile.ZipFile(path).namelist()
        assert "ds/data/train.jsonl" in names and "ds/data/test.jsonl" in names


class TestArchiveName:
    @pytest.mark.parametrize("raw", ["..", ".", "../..", "/", "\\..", " .. ",
                                     "../../etc", "", None])
    def test_never_a_traversal_or_empty(self, raw):
        name = archive_name(raw)
        assert name and name not in (".", "..")
        assert "/" not in name and "\\" not in name and "\x00" not in name

    def test_ordinary_titles_keep_their_shape(self):
        assert archive_name("My DS") == "My_DS"
        assert archive_name("corpus/v1.0") == "corpus_v1.0"
        assert archive_name("Émotions 2026") == "Émotions_2026"
        assert archive_name(" My Dataset v1.0 ") == "My_Dataset_v1.0"
        assert archive_name("\tcorpus\n") == "corpus"

    @pytest.mark.parametrize("raw", ["語" * 120, "é" * 300, "a" * 500,
                                     "語" * 66 + ".", "x\ud800y"])
    def test_fits_a_file_name_with_its_extension(self, raw):
        name = archive_name(raw)
        assert 0 < len((name + ".tar.gz").encode("utf-8")) <= 255
        assert not name.endswith(".")

    def test_dotdot_title_archives_only_the_bundle(self, sandbox):
        """The reported request: pretty_name '..' through the server's job."""
        mgr = PublishManager({"output_annotation_dir": sandbox["out"]})
        result = mgr._dispatch("archive", _bundle(pretty_name=".."), {}, {})
        archive = result["archive_path"]
        assert os.path.dirname(archive) == os.path.join(sandbox["out"], "publish")
        names = zipfile.ZipFile(archive).namelist()
        assert names, "archive is empty"
        assert not any("neighbour_secret" in n for n in names)
        roots = {n.split("/", 1)[0] for n in names}
        assert roots == {"dataset"}
        # Nothing staged straight into the system temp dir either.
        assert sorted(os.listdir(sandbox["tmp"])) == ["neighbour_secret.txt"]

    def test_write_archive_refuses_a_dotdot_root_itself(self, sandbox):
        """Callers other than the manager (CLI --output, Zenodo) get the guard too."""
        archive = targets.write_archive(_bundle(), os.path.join(sandbox["out"], ".."))
        names = zipfile.ZipFile(archive).namelist()
        assert not any("neighbour_secret" in n for n in names)
        assert sorted(os.listdir(sandbox["tmp"])) == ["neighbour_secret.txt"]


class TestPartialArchive:
    def test_failed_packing_removes_the_partial_file(self, sandbox, monkeypatch):
        base = os.path.join(sandbox["out"], "ds")

        def broken_make_archive(base_name, fmt, root_dir=None, base_dir=None):
            with open(base_name + ".zip", "wb") as f:
                f.write(b"PK partial")
            raise FileNotFoundError("vanished mid-walk")

        monkeypatch.setattr(targets.shutil, "make_archive", broken_make_archive)
        with pytest.raises(FileNotFoundError):
            targets.write_archive(_bundle(), base)
        assert not os.path.exists(base + ".zip")
