"""Migration 0374: the counted artist tree keeps every rank exact through keyed patches.

A synthetic scope is full-seeded through library.patch_gallery_membership, then patched with random adds, removes
and renames, and with clustered batches that split and merge blocks and upper blocks. After every patch the tree's
counts, ranks and windows are compared with a full ordered count of the scope's artists, which only this test
reads."""
import json
import random
from uuid import uuid4

import pytest
from psycopg.rows import tuple_row

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip


@pytest.fixture
def database_url(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    import psycopg

    # The app role reads the projection state; the migrator owns it.
    with psycopg.connect(setup_url) as connection:
        connection.execute("""insert into library.gallery_projection_state(library_id)
            select libraries.id from app.bootstrap_owners owners
            join library.libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'
            on conflict do nothing""")
    return runtime_url


class _Scope:
    """One synthetic scope, its artists (id -> sort) and the generation patches publish at."""

    def __init__(self, connection, rng):
        from music_app.services.gallery_projection_postgres import BUILDER_VERSION

        self.connection, self.rng, self.builder = connection, rng, BUILDER_VERSION
        self.library_id = self.rows("""select libraries.id from app.bootstrap_owners owners
            join library.libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""")[0][0]
        self.generation = self.rows(
            "select generation from library.gallery_projection_state where library_id=%s", (self.library_id,))[0][0]
        connection.commit()
        self.scope_key = uuid4().hex * 2
        self.artists = {}
        self.serial = 0

    def rows(self, query, params=()):
        """Plain tuples for the test's own reads; the tree module reads dict rows."""
        with self.connection.cursor(row_factory=tuple_row) as cursor:
            return cursor.execute(query, params).fetchall()

    def name(self, prefix=''):
        return prefix + ''.join(self.rng.choice('abcdefghijklmnopqrstuvwxyz') for _ in range(6))

    def row(self, artist_id, sort):
        album_key = f'{artist_id}::album'
        return {'artist_id': artist_id, 'album_key': album_key, 'artist_sort': [sort],
                'artist_display': sort, 'album_year': 2000, 'album_sort': 'album',
                'payload': {'artist_id': artist_id, 'album_key': album_key, 'artist_name': sort,
                            'artist_sort_name': sort}}

    def new_artist(self, sort):
        self.serial += 1
        return f'artist-{self.serial:06d}', sort

    def publish(self, rows, album_keys):
        published = self.rows(
            """select library.patch_gallery_membership(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::text[],%s::jsonb)""",
            (self.library_id, self.scope_key, self.generation, self.generation, self.builder, uuid4().hex * 2,
             json.dumps({'synthetic': True}), album_keys, json.dumps(rows)))[0][0]
        # Rows of the scope's artists this patch rewrote (an upsert of a new artist is an insert, not a rewrite).
        self.rewritten = self.rows("""select n_tup_upd from pg_stat_xact_user_tables
            where schemaname = 'library' and relname = 'gallery_membership_artists'""")[0][0]
        self.connection.commit()
        assert published is True

    def seed(self, count):
        for _ in range(count):
            artist_id, sort = self.new_artist(self.name())
            self.artists[artist_id] = sort
        self.publish([self.row(artist_id, sort) for artist_id, sort in self.artists.items()], None)

    def add(self, sorts):
        added = [self.new_artist(sort) for sort in sorts]
        self.artists.update(added)
        self.publish([self.row(artist_id, sort) for artist_id, sort in added],
                     [f'{artist_id}::album' for artist_id, _ in added])

    def remove(self, artist_ids):
        for artist_id in artist_ids:
            del self.artists[artist_id]
        self.publish([], [f'{artist_id}::album' for artist_id in artist_ids])

    def rename(self, artist_ids):
        renamed = {artist_id: self.name() for artist_id in artist_ids}
        self.artists.update(renamed)
        self.publish([self.row(artist_id, sort) for artist_id, sort in renamed.items()],
                     [f'{artist_id}::album' for artist_id in artist_ids])

    def tree(self):
        blocks = self.rows("""select block_id, upper_block, artist_count from
            library.gallery_artist_tree_blocks where library_id=%s and scope_key=%s""",
            (self.library_id, self.scope_key))
        uppers = self.rows("""select upper_block, block_count, artist_count from
            library.gallery_artist_tree_upper_blocks where library_id=%s and scope_key=%s""",
            (self.library_id, self.scope_key))
        return blocks, uppers

    def check(self, sample=None):
        """The tree against a full ordered count: counts, every (or a sample of) rank, and windows."""
        from music_app.services import gallery_artist_tree as tree

        ordered = [row[0] for row in self.rows("""select artist_id
            from library.gallery_membership_artists where library_id=%s and scope_key=%s
            order by artist_sort, artist_id collate "C" """, (self.library_id, self.scope_key))]
        assert sorted(ordered) == sorted(self.artists)
        header = tree.artist_tree_header(self.connection, self.library_id, self.scope_key)
        assert header['artist_count'] == len(ordered)
        members = dict(self.rows("""select tree_block, count(*) from
            library.gallery_membership_artists where library_id=%s and scope_key=%s group by tree_block""",
            (self.library_id, self.scope_key)))
        blocks, uppers = self.tree()
        assert None not in members, 'every artist sits in a block'
        assert {block_id: count for block_id, _upper, count in blocks if count} == members
        for upper_block, block_count, artist_count in uppers:
            inside = [count for _block, upper, count in blocks if upper == upper_block]
            assert (block_count, artist_count) == (len(inside), sum(inside))
        assert all(count <= 256 for _block, _upper, count in blocks)
        assert all(block_count <= 256 for _upper, block_count, _count in uppers)
        ranks = range(len(ordered)) if sample is None else self.rng.sample(range(len(ordered)),
                                                                            min(sample, len(ordered)))
        for rank in ranks:
            assert tree.artist_tree_rank(self.connection, self.library_id, self.scope_key,
                                         artist_id=ordered[rank]) == rank
            window = tree.artist_tree_window(self.connection, self.library_id, self.scope_key, rank=rank, size=3)
            assert [row['artist_id'] for row in window] == ordered[rank:rank + 3]
        assert tree.artist_tree_window(self.connection, self.library_id, self.scope_key,
                                       rank=len(ordered), size=3) == []
        self.connection.rollback()
        return blocks, uppers


def test_random_adds_removes_and_renames_keep_every_rank_exact_across_splits_and_merges(database_url):
    import psycopg
    from psycopg.rows import dict_row

    rng = random.Random(374)
    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        scope = _Scope(connection, rng)
        scope.seed(1000)
        blocks, uppers = scope.check()
        assert len(blocks) == 8 and len(uppers) == 1, 'a full seed builds blocks of 128 in one upper block'

        for step in range(60):
            choice = rng.random()
            if choice < 0.4:
                scope.add([scope.name() for _ in range(rng.randint(1, 5))])
            elif choice < 0.7:
                scope.remove(rng.sample(sorted(scope.artists), rng.randint(1, 5)))
            else:
                scope.rename(rng.sample(sorted(scope.artists), rng.randint(1, 5)))
            scope.check(sample=40)

        # A cluster of 700 artists sorting together lands in one block, which is cut before the write: every new
        # artist is written once, straight into its block, and only the block's own artists (at most 256) move.
        before, _ = scope.tree()
        scope.add([scope.name('mmmm') for _ in range(700)])
        assert scope.rewritten <= 256, f'{scope.rewritten} artist rows rewritten by one batch'
        after, _ = scope.check(sample=200)
        assert len(after) >= len(before) + 5

        # Removing that cluster leaves small blocks that merge with their neighbours.
        cluster = [artist_id for artist_id, sort in scope.artists.items() if sort.startswith('mmmm')]
        scope.remove(cluster)
        merged, _ = scope.check()
        assert len(merged) < len(after)

        # Below every block: the first block and its upper block take a lower first key.
        scope.add(['0000 first'])
        scope.check(sample=50)
        # Remove every artist, then add some back: the tree empties and starts again.
        scope.remove(sorted(scope.artists))
        assert scope.tree() == ([], [])
        scope.add([scope.name() for _ in range(5)])
        scope.check()


def test_upper_blocks_split_and_merge_by_their_blocks(database_url):
    """An upper block holds at most 256 blocks: a large cluster splits it; removing it merges them back."""
    import psycopg
    from psycopg.rows import dict_row

    rng = random.Random(3741)
    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        scope = _Scope(connection, rng)
        scope.seed(300)
        # Each batch sorts together, lands in one block and splits into about 16 blocks: 18 pass 256.
        for batch in range(18):
            scope.add([scope.name(f'kk{batch}') for _ in range(4000)])
        _blocks, uppers = scope.check(sample=300)
        assert len(uppers) >= 2, 'a cluster past 256 blocks splits the upper block'
        cluster = [artist_id for artist_id, sort in scope.artists.items() if sort.startswith('kk')]
        for start in range(0, len(cluster), 6000):
            scope.remove(cluster[start:start + 6000])
        _blocks, uppers = scope.check()
        assert len(uppers) == 1


TREE_SMALL, TREE_PRODUCTION = 20, 20000
# The structural bound at any size below 8 million artists: one upper block's blocks (256), one block's artists
# (256), every upper block (<= 256 at that size) and the window itself.
TREE_READ_BUDGET = {'scanned_rows': 1100}
# Why a window's rows grow with the tree (measured 23 at 20 artists, 247 at 20,000) and where that stops: past
# the window's own rows, a window read walks the upper blocks' running counts (at most 256), the blocks of one
# upper block (at most 256) and the artists of one block (at most 256) to find its first rank; each is capped by
# the 256-entry split, whatever the library's size (bounded-interactions.json, library_artist_tree).
TREE_WINDOW_GROWTH_CAP = 3 * 256
TREE_PATCH_BUDGET = {'scanned_rows': 2400}


def _focused(interaction_id, budgets):
    return {'interactions': [{'id': interaction_id, 'cardinalities': {'small': TREE_SMALL, 'production': TREE_PRODUCTION},
                              'budgets': budgets, 'growth': {'metric': 'scanned_rows',
                                                             'largeMinusSmallMax': budgets['scanned_rows']}}]}


def test_tree_reads_and_one_artist_patches_read_a_bounded_number_of_rows_at_any_size(database_url):
    """scanned_rows (every table row Postgres read, inside functions too) for a window read, an artist's rank
    (jump), the artist at a rank (drag) and one patch adding or removing an artist, at 20 and 20,000 artists."""
    import psycopg
    from psycopg.rows import dict_row

    from music_app.services import gallery_artist_tree as tree
    from tests.py.bounded_interactions import CountingConnection, OperationCounts, measure_scale_pair

    scopes = {}
    measured = {}

    def scope_of(size):
        if size not in scopes:
            connection = psycopg.connect(database_url, row_factory=dict_row)
            scope = _Scope(connection, random.Random(size))
            scope.seed(size)
            scopes[size] = scope
        return scopes[size]

    def measure(name, act):
        def run(size):
            scope = scope_of(size)
            counts = OperationCounts()
            act(scope, CountingConnection(scope.connection, counts, scan_rows=True), size)
            scope.connection.commit()
            measured[(name, size)] = counts.scanned_rows
            return counts
        return run

    def window(scope, counted, size):
        rows = tree.artist_tree_window(counted, scope.library_id, scope.scope_key, rank=size // 2, size=100)
        assert len(rows) == min(100, size - size // 2)

    def last_artist_rank(scope, counted, size):
        last = max(scope.artists.items(), key=lambda item: (item[1], item[0]))[0]
        assert tree.artist_tree_rank(counted, scope.library_id, scope.scope_key, artist_id=last) == size - 1

    def artist_at_rank(scope, counted, size):
        rows = tree.artist_tree_window(counted, scope.library_id, scope.scope_key, rank=size - 1, size=1)
        assert len(rows) == 1

    def patch(rows, album_keys):
        def act(scope, counted, _size):
            assert counted.execute(
                """select library.patch_gallery_membership(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::text[],%s::jsonb)
                   as published""",
                (scope.library_id, scope.scope_key, scope.generation, scope.generation, scope.builder,
                 uuid4().hex * 2, json.dumps({'synthetic': True}), album_keys(scope),
                 json.dumps(rows(scope)))).fetchone()['published'] is True
        return act

    added = 'artist-added'
    add = patch(lambda scope: [scope.row(added, 'nnnn added')], lambda _scope: [f'{added}::album'])
    remove = patch(lambda _scope: [], lambda _scope: [f'{added}::album'])

    for name, act, budgets in (('window', window, TREE_READ_BUDGET), ('rank', last_artist_rank, TREE_READ_BUDGET),
                               ('artist-at-rank', artist_at_rank, TREE_READ_BUDGET),
                               ('patch-add', add, TREE_PATCH_BUDGET), ('patch-remove', remove, TREE_PATCH_BUDGET)):
        interaction_id = f'py:services/gallery_artist_tree.py#{name}'
        measure_scale_pair(interaction_id=interaction_id, small=TREE_SMALL, large=TREE_PRODUCTION,
                           run=measure(name, act), budgets=budgets, growth=('scanned_rows', budgets['scanned_rows']),
                           registry=_focused(interaction_id, budgets))
    for scope in scopes.values():
        scope.connection.close()
    print('artist tree scanned_rows', measured)
    assert measured[('window', TREE_PRODUCTION)] - measured[('window', TREE_SMALL)] <= TREE_WINDOW_GROWTH_CAP


# A whole-scope rewrite (affected_album_keys null) numbers every artist into tree blocks right after inserting
# them, before the statistics are refreshed; the numbering must stay linear in the scope's artists.
TREE_REWRITE_ROWS_PER_ARTIST = 12


def test_a_whole_scope_rewrite_numbers_the_tree_in_rows_linear_in_its_artists(database_url, record_property):
    """scanned_rows of republishing a whole scope of fresh artists, at 20 and 20,000 artists: every table row
    Postgres read, inside the functions too, stays within a fixed number of rows per artist.

    Each measurement runs with its own header as the only row of library.gallery_membership_headers. Every row
    the patch inserts into the entries, artists and occurrences tables is checked against its header by
    PostgreSQL's foreign-key check, three checks an artist, and on a table of a few rows that check reads every
    header row of the database, not one: by PostgreSQL's design a sequential scan is the cheaper plan there.
    So the count grows with the header rows present, a small constant per library scope. With the 20-artist
    scope's header still in the table the 20,000-artist patch read 120,328 header rows instead of 60,163 and
    260,498 rows in all instead of 200,330. The rows read by table are in the JUnit report of every run."""
    import psycopg
    from psycopg.rows import dict_row

    from tests.py.bounded_interactions import CountingConnection, OperationCounts, measure_scale_pair

    measured = {}

    def run(size):
        # The other measurement's scope goes, header and rows, as the migrator that owns the table: a separate
        # library cannot stand in for it, since the patch publishes only the bootstrap library and the check
        # reads every library's headers.
        with psycopg.connect(isolatedPostgres.resolve_isolated_database_urls()[0]) as owner:
            owner.execute("delete from library.gallery_membership_headers")
        with psycopg.connect(database_url, row_factory=dict_row) as connection:
            scope = _Scope(connection, random.Random(size))
            rows = [scope.row(*scope.new_artist(scope.name())) for _ in range(size)]
            counts = OperationCounts()
            assert CountingConnection(connection, counts, scan_rows=True).execute(
                """select library.patch_gallery_membership(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::text[],%s::jsonb)
                   as published""",
                (scope.library_id, scope.scope_key, scope.generation, scope.generation, scope.builder,
                 uuid4().hex * 2, json.dumps({'synthetic': True}), None, json.dumps(rows))).fetchone()['published']
            connection.commit()
            assert scope.rows("""select count(*) from library.gallery_membership_artists
                where library_id = %s and scope_key = %s and tree_block is not null""",
                              (scope.library_id, scope.scope_key))[0][0] == size
        measured[size] = counts.scanned_rows
        record_property(f"whole_scope_rewrite_scanned_rows_at_{size}", str(counts.scanned_rows))
        record_property(f"whole_scope_rewrite_rows_by_table_at_{size}", str(
            sorted(getattr(counts, "scanned_by_table", {}).items(), key=lambda read: (-read[1], read[0]))))
        return counts

    interaction_id = 'py:services/gallery_artist_tree.py#whole-scope-rewrite'
    budgets = {'scanned_rows': TREE_REWRITE_ROWS_PER_ARTIST * TREE_PRODUCTION}
    measure_scale_pair(interaction_id=interaction_id, small=TREE_SMALL, large=TREE_PRODUCTION, run=run,
                       budgets=budgets, growth=('scanned_rows', budgets['scanned_rows']),
                       registry=_focused(interaction_id, budgets))
    print('whole-scope rewrite scanned_rows', measured)
