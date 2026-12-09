"""Ids and scheme names that reach a file path (CodeQL py/path-injection).

- The experiment file store built ``<root>/<id>.json`` from the id as given.
  ``/datasets/experiments/compare?ids=`` passes ids from the query string, so
  ``../x`` read a .json outside the store (and ``delete`` would remove one).
- Segment label sets and region labels name their files after the scheme;
  the guard refuses a name that is not a plain file name.
"""

import json
import os
import shutil

import pytest

from potato.experiments.models import Experiment
from potato.experiments.storage import FileExperimentStore
from tests.helpers.test_utils import create_test_directory


@pytest.fixture
def base():
    d = create_test_directory("study_file_paths")
    shutil.rmtree(os.path.join(d, "experiments"), ignore_errors=True)
    yield d
    shutil.rmtree(os.path.join(d, "experiments"), ignore_errors=True)


def _experiment(exp_id):
    return Experiment(id=exp_id, dataset_name="d", dataset_version="v1")


def test_an_experiment_id_cannot_leave_the_store(base):
    store = FileExperimentStore(base)
    store.save(_experiment("exp-0001"))
    # A valid experiment file outside the store, beside it.
    outside = os.path.join(base, "secret.json")
    with open(outside, "w") as handle:
        json.dump(_experiment("secret").to_dict(), handle)
    try:
        assert store.get("exp-0001").id == "exp-0001"
        for bad in ("../secret", "..\\secret", ".hidden", "", "a\x00b"):
            assert store.get(bad) is None, bad
            assert store.delete(bad) is False, bad
        assert os.path.exists(outside)
        with pytest.raises(ValueError):
            store.save(_experiment("../escaped"))
        assert not os.path.exists(os.path.join(base, "escaped.json"))
        assert [e.id for e in store.list()] == ["exp-0001"]
    finally:
        os.remove(outside)


def test_segment_label_fits_refuse_a_name_that_is_not_a_file_name(base):
    from potato.ai import segment_labels
    config = {"task_dir": base}
    for bad in ("../../escape", "a/b", ".hidden", ""):
        assert segment_labels.load_fit(config, bad) is None
        assert segment_labels.status(config, bad)["ready"] is False
        with pytest.raises(ValueError):
            segment_labels._fit_path(config, bad)
    path = segment_labels._fit_path(config, "speech")
    assert path == os.path.realpath(os.path.join(base, ".potato", segment_labels.DIRECTORY,
                                                 "speech.json"))
