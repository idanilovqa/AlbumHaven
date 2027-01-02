"""Migration 0985: a gallery patch writes only the rows that differ and publishes what 0374's patch published.

0374's function is created beside the installed one under another name, and both are given the same patches, each
on a view of its own. After every patch the two views are compared whole: every row, artist, tree block and count.
A third view is built in full from the same rows. Everything runs in one transaction that is rolled back."""
import json
import random
from pathlib import Path

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

FORMER_SOURCE = Path(__file__).resolve().parents[2] / 'migrations/postgres/0374_page_gallery_artist_tree.sql'
FUNCTION = 'library.patch_gallery_membership'
FORMER, CURRENT, FULL = 'a' * 64, 'b' * 64, 'c' * 64


class _Views:
    """One library's rows as they should be published, and the views that three ways of publishing give."""

    def __init__(self, connection):
        self.connection = connection
        self.library_id, self.generation = connection.execute("""select state.library_id, state.generation
            from library.gallery_projection_state state join library.libraries on libraries.id=state.library_id
            join app.bootstrap_owners owners on owners.account_id=libraries.owner_account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()
        source = FORMER_SOURCE.read_text(encoding='utf-8')
        start = source.index(f'create or replace function {FUNCTION}(')
        former = source[start:source.index('\n$$;\n', start) + 5]
        connection.execute(former.replace(f'{FUNCTION}(', f'{FUNCTION}_former(', 1))
        self.rows = {}
        self.sorts = {}
        self.serial = 0

    def put(self, artist, album, *, tracks=10, album_sort=None, sort=None):
        self.sorts.setdefault(artist, artist)
        self.rows[artist, album] = self.row(artist, album, tracks, album_sort or album, sort or self.sorts[artist])

    @staticmethod
    def row(artist, album, tracks, album_sort, sort):
        return {'artist_id': artist, 'album_key': album, 'artist_sort': [sort, artist], 'artist_display': sort.title(),
                'album_year': 1990, 'album_sort': album_sort,
                'payload': {'artist_id': artist, 'album_key': album, 'artist_name': sort, 'artist_sort_name': sort,
                            'track_count': tracks}}

    def publish(self, scope, rows, albums, *, revision='d' * 64, generation=None):
        function = f'{FUNCTION}_former' if scope == FORMER else FUNCTION
        generation = self.generation if generation is None else generation
        return self.connection.execute(
            f'select {function}(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::text[],%s::jsonb)',
            (self.library_id, scope, generation, self.generation, 'test-views', revision, '{}', albums,
             json.dumps(rows))).fetchone()[0]

    def seed(self):
        for scope in (FORMER, CURRENT):
            assert self.publish(scope, list(self.rows.values()), None) is True

    def patch(self, albums):
        self.serial += 1
        albums = sorted(set(albums))
        rows = [row for (_artist, album), row in self.rows.items() if album in albums]
        for scope in (FORMER, CURRENT):
            assert self.publish(scope, rows, albums, revision=f'{self.serial:064x}') is True

    def view(self, scope):
        def read(table, columns, order):
            return self.connection.execute(f"""select {columns} from library.{table}
                where library_id=%s and scope_key=%s order by {order}""", (self.library_id, scope)).fetchall()

        return {
            'rows': read('gallery_membership_entries', """artist_id, album_key, artist_sort, artist_display,
                album_year, album_sort, payload""", 'artist_id, album_key'),
            'artists': read('gallery_membership_artists', """artist_id, artist_sort, artist_name, artist_display,
                occurrence_count, tree_block""", 'artist_id'),
            'blocks': read('gallery_artist_tree_blocks', """block_id, upper_block, first_sort, first_artist_id,
                artist_count""", 'block_id'),
            'upper blocks': read('gallery_artist_tree_upper_blocks', """upper_block, first_sort, first_artist_id,
                block_count, artist_count""", 'upper_block'),
            'header': read('gallery_membership_headers', """source_generation, builder_version, revision, view_state,
                album_count, occurrence_count, artist_count, artist_tree_ready""", 'scope_key'),
        }

    def check_same(self, step):
        """The two patched views are equal in everything they store."""
        former, current = self.view(FORMER), self.view(CURRENT)
        for part, stored in former.items():
            assert current[part] == stored, f'{step}: {part}'
        return current

    def check(self, step):
        """... and equal to the view a full build of the same rows gives; only its tree is cut afresh."""
        current = self.check_same(step)
        assert self.publish(FULL, list(self.rows.values()), None) is True
        full = self.view(FULL)
        assert current['rows'] == full['rows'], step
        assert [row[:-1] for row in current['artists']] == [row[:-1] for row in full['artists']], step
        assert current['header'][0][4:] == full['header'][0][4:], step

    def places(self, scope, table):
        key = 'artist_id, album_key' if table == 'gallery_membership_entries' else 'artist_id'
        return {row[1:]: row[0] for row in self.connection.execute(
            f'select ctid::text, {key} from library.{table} where library_id=%s and scope_key=%s',
            (self.library_id, scope))}


@pytest.fixture
def views(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    with psycopg.connect(setup_url) as connection:
        connection.execute("""insert into library.gallery_projection_state(library_id)
            select libraries.id from app.bootstrap_owners owners
            join library.libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'
            on conflict do nothing""")
        connection.execute('update library.gallery_projection_state set generation=greatest(generation,1)')
        connection.commit()
        yield _Views(connection)
        connection.rollback()


def test_patches_publish_the_view_the_former_patch_and_a_full_build_publish(views):
    rng = random.Random(985)
    artists = [f'{rng.choice("abcdefghijklmnopqrstuvwxyz")}-artist-{number:03d}' for number in range(400)]
    for number in range(500):
        for artist in rng.sample(artists, rng.choice((1, 1, 1, 2, 6))):
            views.put(artist, f'album-{number:03d}')
    views.seed()
    views.check('seed')
    added = 0

    def albums_of(artist):
        return [album for holder, album in views.rows if holder == artist]

    def drop(album):
        for key in [key for key in views.rows if key[1] == album]:
            del views.rows[key]

    for step in range(40):
        held = sorted({album for _artist, album in views.rows})
        # Albums that are named and stay as they are: most of a real patch.
        named = set(rng.sample(held, rng.choice((0, 5, 200))))
        change = ('nothing', 'songs', 'added', 'removed', 'renamed', 'left')[step % 6]
        album = rng.choice(held)
        if change == 'songs':
            for artist, key in list(views.rows):
                if key == album:
                    views.put(artist, key, tracks=rng.randint(11, 99))
        elif change == 'added':
            added += 1
            album = f'album-new-{added}'
            for artist in [*rng.sample(artists, 2), f'm-new-artist-{added}']:
                views.put(artist, album)
        elif change == 'removed':
            drop(album)
        elif change == 'renamed':
            artist = rng.choice([holder for holder, key in views.rows if key == album])
            views.sorts[artist] = f'{rng.choice("abcxyz")}-renamed-{step}'
            named.update(albums_of(artist))
            for key in albums_of(artist):
                views.put(artist, key)
        elif change == 'left':
            del views.rows[rng.choice([key for key in views.rows if key[1] == album])]
        views.patch([*named, album])
        views.check(f'step {step}: {change}')

    # 700 artists that sort together cut their block, among artists the patch names without changing them.
    crowd = [f'crowd-{number:03d}' for number in range(700)]
    for album in crowd:
        views.put(f'm-{album}', album)
    everything = {album for _artist, album in views.rows}
    views.patch(everything)
    views.check('a block is cut')
    for album in crowd:
        drop(album)
    views.patch(everything)
    views.check('blocks are merged')
    everything = {album for _artist, album in views.rows}
    views.rows.clear()
    views.patch(everything)
    views.check('the view is emptied')
    views.patch(['album-000'])
    views.check('an empty view stays empty')
    views.put(artists[0], 'album-000')
    views.patch(['album-000'])
    views.check('the view starts again')


def test_an_artist_with_two_sorts_takes_the_one_the_former_patch_gave_it(views):
    """After a rename that reached one of an artist's albums, each patch gives the artist the sort of the first of
    its albums that the patch names, whether or not that album's row differs."""
    for album in ('one', 'two', 'three'):
        views.put('artist', album)
    views.put('other', 'four')
    views.seed()

    def artist_sort():
        return next(row[1][0] for row in views.check_same('two sorts')['artists'] if row[0] == 'artist')

    views.put('artist', 'two', sort='renamed')
    views.patch(['two'])
    assert artist_sort() == 'renamed'
    views.put('other', 'four', tracks=11)
    views.patch(['four', 'one'])
    assert artist_sort() == 'artist', "a row that does not differ still names its artist's sort"


def test_a_row_that_differs_in_its_order_alone_is_written_with_the_next_change_only(views):
    views.put('artist', 'one')
    views.put('artist', 'two')
    views.seed()

    def order_of_one():
        return next(row[5] for row in views.check_same('order')['rows'] if row[1] == 'one')

    views.put('artist', 'one', album_sort='sorts elsewhere')
    views.patch(['one', 'two'])
    assert order_of_one() == 'one'
    views.put('artist', 'two', tracks=11)
    views.patch(['one', 'two'])
    assert order_of_one() == 'sorts elsewhere'


def test_a_patch_leaves_the_rows_that_do_not_differ_in_place(views):
    for number in range(200):
        views.put(f'artist-{number:03d}', f'album-{number:03d}')
    views.seed()
    tables = ('gallery_membership_entries', 'gallery_membership_artists')
    before = {(scope, table): views.places(scope, table) for scope in (FORMER, CURRENT) for table in tables}
    views.put('artist-007', 'album-007', tracks=11)
    views.patch([album for _artist, album in views.rows])
    views.check('one album of 200')
    written = {(scope, table): sum(places[key] != place for key, place in views.places(scope, table).items())
               for (scope, table), places in before.items()}
    assert written == {(FORMER, tables[0]): 200, (FORMER, tables[1]): 200,
                       (CURRENT, tables[0]): 1, (CURRENT, tables[1]): 1}


def test_a_patch_is_refused_where_the_former_one_was(views):
    views.put('artist', 'one')
    views.seed()
    stored = views.view(CURRENT)
    row = views.row('artist', 'one', 11, 'one', 'artist')
    unnamed = views.row('artist', 'two', 10, 'two', 'artist')
    foreign_field = {**row, 'payload': {**row['payload'], 'path': 'x'}}
    for scope in (FORMER, CURRENT):
        assert views.publish(scope, [row], ['one'], generation=views.generation - 1) is False
        for rows in ([row, unnamed], [foreign_field], [{**row, 'album_key': 'other'}]):
            with pytest.raises(psycopg.errors.RaiseException, match='Invalid gallery membership item'):
                with views.connection.transaction():
                    views.publish(scope, rows, ['one'])
    assert views.view(CURRENT) == stored
    views.check_same('refused')
