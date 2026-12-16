import gc


def test_the_collected_suite_is_frozen_out_of_full_garbage_collections():
    # tests/py/conftest.py freezes what collection leaves alive, so a full collection inside a
    # timed test no longer rescans every imported module and collected test.
    assert gc.get_freeze_count() > 0
