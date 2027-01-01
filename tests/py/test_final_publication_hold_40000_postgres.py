"""Trial only, never merged: the last publication of a first scan as in test_final_publication_hold_postgres.py, with
15,000 albums of one, two and five songs in turns: 40,000 songs."""
from tests.py.test_final_publication_hold_postgres import measure
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


def test_what_the_last_publication_holds_with_40000_songs(watcher_repair_inventory, capsys):  # noqa: F811
    measure(watcher_repair_inventory, capsys, (1, 2, 5))
