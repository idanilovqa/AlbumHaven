"""Detached old-writer edits must not strand shared gallery projections."""
import os
from uuid import uuid4

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (fixture)
from tests.py.test_postgres_structural_tag_edit import (
    _CommitSuppressingConnection,
    _isolated_runtime_database_url_or_skip,
    _publish_full_relation_baseline,
)


@pytest.mark.parametrize('diagnostic_update', ['none', 'timing', 'reason', 'patch_timestamp'])
def test_old_writer_detached_edit_replays_without_rebuilding_album_membership(monkeypatch, diagnostic_update):
    import psycopg
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import library_browse_postgres as browse
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped

    database_url = _isolated_runtime_database_url_or_skip()
    setup_url = os.environ.get('ALBUM_HAVEN_SCAN_PERFORMANCE_SETUP_DATABASE_URL', '')
    if not setup_url:
        pytest.skip('An isolated migrator URL is required.')
    isolatedPostgres.prepare_isolated_database(setup_url, database_url)
    config = {'ALBUM_HAVEN_APP_DATABASE_URL': database_url, 'SHARED_LIBRARY_BROWSE_ONLY': True}
    token = uuid4().hex
    with psycopg.connect(database_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()[0]
        root_id = connection.execute("""insert into library.library_roots(library_id,root_path,root_kind)
            values(%s,%s,'main_library') returning id""", (library_id, f'C:/detached-replay/{token}')).fetchone()[0]
        artist_id = connection.execute("""insert into library.local_artists(library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, token, f'Artist {token}')).fetchone()[0]
        next_artist_id = connection.execute("""insert into library.local_artists(library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, f'{token}-next', f'Next Artist {token}')).fetchone()[0]
        album_id = connection.execute("""insert into library.local_albums(library_id,artist_id,album_key,title)
            values(%s,%s,%s,'Retained Album') returning id""", (library_id, artist_id, token)).fetchone()[0]
        connection.execute("""insert into library.local_album_featured_artists
            (library_id,album_id,artist_id,featured_kind)
            values(%s,%s,%s,'owner')""", (library_id, album_id, artist_id))
        detached_id = None
        for index, owner in enumerate((album_id, None)):
            track_id = connection.execute("""insert into library.local_tracks(library_id,album_id,artist_id,track_key,title)
                values(%s,%s,%s,%s,'Original title') returning id""", (library_id, owner, artist_id, f'{token}-{index}')).fetchone()[0]
            connection.execute("""insert into library.local_track_files(track_id,library_root_id,private_path,relative_path)
                values(%s,%s,%s,%s)""", (track_id, root_id, f'C:/detached-replay/{token}/{index}.flac', f'{index}.flac'))
            if owner is None:
                detached_id = track_id
        _publish_full_relation_baseline(connection, config)
        gallery.initialize_gallery_membership(config)

        def headers():
            return connection.execute("""select scope_key,source_generation,revision,album_count,occurrence_count
                from library.gallery_membership_headers where library_id=%s order by scope_key""", (library_id,)).fetchall()

        def membership():
            return connection.execute("""select scope_key,artist_id,album_key,payload
                from library.gallery_membership_entries where library_id=%s
                order by scope_key,artist_id,album_key""", (library_id,)).fetchall()

        before_headers = headers()
        before_membership = membership()
        assert before_headers and before_membership
        assert not connection.execute('select 1 from library.local_relation_dirty_albums where library_id=%s', (library_id,)).fetchone()
        if diagnostic_update != 'none':
            # Old serving processes still update these diagnostics directly.
            # None changes the rendered membership or its ordering.
            fields = {
                'timing': ('relation_projection,duration_ms', '123'),
                'reason': ('relation_projection,rebuild_reason', '"legacy-diagnostic"'),
                'patch_timestamp': ('relation_projection,targeted_patch_timestamp', '"2026-11-02T00:00:00Z"'),
            }
            suffix, value = fields[diagnostic_update]
            connection.execute("""update library.libraries set metadata=jsonb_set(metadata,
                %s::text[], %s::jsonb) where id=%s""",
                (['scan_cache', *suffix.split(',')], value, library_id))
            connection.commit()
            after_diagnostic = connection.execute(
                'select generation from library.gallery_projection_state where library_id=%s',
                (library_id,)).fetchone()[0]
            assert all(header[1] == after_diagnostic for header in before_headers)
            assert not connection.execute('select 1 from library.local_relation_dirty_albums where library_id=%s', (library_id,)).fetchone()
        # This bypasses new application helpers exactly as an older process does.
        connection.execute('update library.local_tracks set artist_id=%s,title=%s where id=%s',
                           (next_artist_id, 'Changed detached title', detached_id))
        connection.commit()
        generation = connection.execute('select generation from library.gallery_projection_state where library_id=%s', (library_id,)).fetchone()[0]
        assert all(header[1] < generation for header in before_headers)
        assert not connection.execute('select 1 from library.local_relation_dirty_albums where library_id=%s and album_id>0', (library_id,)).fetchone()
        assert connection.execute('select album_id from library.local_relation_dirty_albums where library_id=%s', (library_id,)).fetchall() == [(0,)]
        connection.commit()

        def forbidden(*_args, **_kwargs):
            pytest.fail('Detached replay must not rebuild relation sources or gallery memberships')

        monkeypatch.setattr(relations, 'build_postgres_relation_views', forbidden)
        monkeypatch.setattr(scoped, 'build_postgres_relation_views', forbidden)
        monkeypatch.setattr(browse, '_root_gallery_membership_sql', forbidden)
        # Only the scoped loader may run; the full-library one is forbidden.
        monkeypatch.setattr(relations, 'load_relation_source_rows_sql',
                            lambda: pytest.fail('Detached replay must not read full-library relation sources'))
        monkeypatch.setattr(scoped, 'build_component_relation_views', forbidden)
        replay_result = scoped.ensure_pending_relation_projection_ready(config)

        after_headers = headers()
        current_generation = connection.execute('select generation from library.gallery_projection_state where library_id=%s', (library_id,)).fetchone()[0]
        assert current_generation >= generation
        assert all(header[1] == current_generation for header in after_headers), {
            'before_replay': generation, 'after_replay': current_generation,
            'header_generations': [header[1] for header in after_headers],
            'initialized': replay_result.get('initialized'), 'updated': replay_result.get('updated'),
        }
        assert [(h[0], *h[2:]) for h in after_headers] == [(h[0], *h[2:]) for h in before_headers]
        assert membership() == before_membership
        assert not connection.execute('select 1 from library.local_relation_dirty_albums where library_id=%s', (library_id,)).fetchone()
        assert connection.execute('select title from library.local_tracks where id=%s', (detached_id,)).fetchone()[0] == 'Changed detached title'
        assert connection.execute('select artist_id from library.local_tracks where id=%s', (detached_id,)).fetchone()[0] == next_artist_id
        assert scoped.tag_edit_baseline_ready(config)
        # The full writers' atomic gallery publication is covered by
        # test_full_relation_writer_publishes_the_gallery_atomically.
        monkeypatch.undo()
        # Ownership alone must not exempt a later, different relations write in
        # the same transaction as the normalized publication. (0312: a stored
        # relation_views copy is no longer relation evidence.)
        for path, replacement in (
            (['scan_cache', 'relations_last_built'], '123'),
        ):
            with pytest.raises(RuntimeError, match='rollback metadata probe'):
                with connection.transaction():
                    connection.execute('update library.local_albums set title=%s where id=%s',
                                       ('Concurrent metadata probe', album_id))
                    connection.execute("""update library.libraries set metadata=jsonb_set(metadata,
                        %s::text[],%s::jsonb) where id=%s""", (path, replacement, library_id))
                    assert connection.execute('select 1 from library.local_relation_dirty_albums where library_id=%s', (library_id,)).fetchone()
                    with pytest.raises(RuntimeError, match='still being reconciled'):
                        scoped.publish_affected_relation_projection(
                            _CommitSuppressingConnection(connection), album_ids=[album_id], config=config)
                    raise RuntimeError('rollback metadata probe')
        for fingerprint_field in ('source_fingerprint', 'built_from_fingerprint'):
            with pytest.raises(RuntimeError, match='rollback fingerprint probe'):
                with connection.transaction():
                    connection.execute('update library.local_albums set title=%s where id=%s',
                                       ('Unrelated source change', album_id))
                    connection.execute("""update library.libraries set metadata=jsonb_set(metadata,
                        %s::text[],'"unproven-fingerprint"'::jsonb) where id=%s""",
                        (['scan_cache', 'relation_projection', fingerprint_field], library_id))
                    assert connection.execute('select 1 from library.local_relation_dirty_albums where library_id=%s and album_id=-1', (library_id,)).fetchone()
                    raise RuntimeError('rollback fingerprint probe')


def test_tag_edit_publishes_with_another_albums_pending_change_and_refuses_its_own():
    # INT-018: a pending change to another album must not block a tag edit.
    import psycopg
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import scoped_relation_projection as scoped

    database_url = _isolated_runtime_database_url_or_skip()
    setup_url = os.environ.get('ALBUM_HAVEN_SCAN_PERFORMANCE_SETUP_DATABASE_URL', '')
    if not setup_url:
        pytest.skip('An isolated migrator URL is required.')
    isolatedPostgres.prepare_isolated_database(setup_url, database_url)
    config = {'ALBUM_HAVEN_APP_DATABASE_URL': database_url, 'SHARED_LIBRARY_BROWSE_ONLY': True}
    token = uuid4().hex
    with psycopg.connect(database_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()[0]
        root_id = connection.execute("""insert into library.library_roots(library_id,root_path,root_kind)
            values(%s,%s,'main_library') returning id""", (library_id, f'C:/pending-edit/{token}')).fetchone()[0]
        albums, paths = {}, {}
        for name in ('edited', 'pending'):
            artist_id = connection.execute("""insert into library.local_artists(library_id,artist_key,name)
                values(%s,%s,%s) returning id""", (library_id, f'{token}-{name}', f'{name} artist {token}')).fetchone()[0]
            albums[name] = connection.execute("""insert into library.local_albums(library_id,artist_id,album_key,title)
                values(%s,%s,%s,%s) returning id""", (library_id, artist_id, f'{token}-{name}', f'{name} album')).fetchone()[0]
            connection.execute("""insert into library.local_album_featured_artists(library_id,album_id,artist_id,featured_kind)
                values(%s,%s,%s,'owner')""", (library_id, albums[name], artist_id))
            track_id = connection.execute("""insert into library.local_tracks(library_id,album_id,artist_id,track_key,title)
                values(%s,%s,%s,%s,'Track') returning id""", (library_id, albums[name], artist_id, f'{token}-{name}')).fetchone()[0]
            paths[name] = f'C:/pending-edit/{token}/{name}.flac'
            connection.execute("""insert into library.local_track_files(track_id,library_root_id,private_path,relative_path)
                values(%s,%s,%s,%s)""", (track_id, root_id, paths[name], f'{name}.flac'))
        _publish_full_relation_baseline(connection, config)
        gallery.initialize_gallery_membership(config)
        assert scoped.tag_edit_baseline_ready(config, track_paths=[paths['edited']])

        connection.execute('update library.local_albums set title=%s where id=%s', ('Pending retitle', albums['pending']))
        connection.commit()
        assert connection.execute('select album_id from library.local_relation_dirty_albums where library_id=%s',
                                  (library_id,)).fetchall() == [(albums['pending'],)]
        assert scoped.tag_edit_baseline_ready(config, track_paths=[paths['edited']])
        assert not scoped.tag_edit_baseline_ready(config, track_paths=[paths['pending']])

        connection.execute('update library.local_albums set title=%s where id=%s', ('Edited retitle', albums['edited']))
        scoped.publish_affected_relation_projection(
            _CommitSuppressingConnection(connection), album_ids=[albums['edited']], config=config)
        connection.commit()

        generation = connection.execute('select generation from library.gallery_projection_state where library_id=%s',
                                        (library_id,)).fetchone()[0]
        headers = connection.execute('select source_generation from library.gallery_membership_headers where library_id=%s',
                                     (library_id,)).fetchall()
        assert headers and all(header[0] == generation for header in headers)
        assert not connection.execute('select 1 from library.local_relation_dirty_albums where library_id=%s', (library_id,)).fetchone()
        titles = {row[0]['album_title'] for row in connection.execute(
            'select payload from library.gallery_membership_entries where library_id=%s', (library_id,)).fetchall()}
        assert {'Edited retitle', 'Pending retitle'} <= titles
        assert scoped.tag_edit_baseline_ready(config, track_paths=[paths['pending']])


class _FailingGalleryPublication:
    """A connection whose gallery membership publication fails."""

    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *exc_info):
        return self._connection.__exit__(*exc_info)

    def execute(self, statement, *args, **kwargs):
        if 'library.patch_gallery_membership(' in str(statement):
            raise RuntimeError('Injected gallery publication failure')
        return self._connection.execute(statement, *args, **kwargs)


@pytest.mark.parametrize('outcome', ['published', 'gallery_failure'])
@pytest.mark.parametrize('writer', ['full_scan_save', 'startup_reconciliation'])
def test_full_relation_writer_publishes_the_gallery_atomically(watcher_repair_inventory, writer, outcome):
    """Both production full writers, the full-scan save and start-up reconciliation of a library whose
    published relation readiness is gone, publish the gallery in the transaction that replaces the
    relations and clears the journal: a failed gallery publication rolls all of it back."""
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.scoped_relation_projection import initialize_scoped_relation_projection

    fixture = watcher_repair_inventory
    connect = isolatedPostgres._connect
    entry = fixture.entry('Owner/Album/01.flac', album='Before Album')
    changed = {**entry, 'album': 'After Album'}
    fixture.seed(entry)
    initialize_scoped_relation_projection(fixture.config, connect=connect)
    gallery.initialize_gallery_membership(fixture.config, connect=connect)
    root_ids = {root['id'] for root in fixture.roots}

    def save(connector, *, rebuild):
        return persistence.PostgresScanCacheAdapter(fixture.config, connect=connector).save_snapshot(
            {changed['path']: changed}, 'watcher-repair', 2.0,
            rebuild_relation_projection=rebuild, observed_library_root_ids=root_ids)

    if writer == 'full_scan_save':
        def run(connector):
            return save(connector, rebuild=True)
    else:
        # A save that leaves relations unpublished, then readiness gone: start-up alone rebuilds.
        save(connect, rebuild=False)
        with connect(fixture.setup_url) as connection:
            connection.execute("update library.libraries set metadata = metadata #- '{scan_cache,relation_projection}' "
                               "where name='Local Library' and library_kind='local'")

        def run(connector):
            return relations.ensure_relation_projection_ready(
                fixture.config, connect=connector, rebuild_unpublished=True)

    def published_state():
        with connect(fixture.setup_url) as connection:
            library_id = connection.execute("select id from library.libraries "
                                            "where name='Local Library' and library_kind='local'").fetchone()['id']

            def rows(sql):
                return connection.execute(sql, (library_id,)).fetchall()

            return {
                'gallery_titles': sorted({row['payload']['album_title'] for row in rows(
                    'select payload from library.gallery_membership_entries where library_id=%s')}),
                'stale_gallery_headers': len(rows("""select 1 from library.gallery_membership_headers headers
                    join library.gallery_projection_state state using (library_id)
                    where headers.library_id=%s and headers.source_generation<>state.generation""")),
                'journal': [row['album_id'] for row in rows(
                    'select album_id from library.local_relation_dirty_albums where library_id=%s order by album_id')],
                'publication_xid': rows('select last_publication_xid::text as xid '
                                        'from library.local_relation_projection_state where library_id=%s')[0]['xid'],
                'album_titles': sorted(row['title'] for row in rows(
                    'select title from library.local_albums where library_id=%s')),
            }

    before = published_state()
    assert before['gallery_titles'] == ['Before Album']
    if outcome == 'gallery_failure':
        with pytest.raises(RuntimeError, match='Injected gallery publication failure'):
            run(lambda url: _FailingGalleryPublication(connect(url)))
        assert published_state() == before
        return
    run(connect)
    after = published_state()
    assert after['gallery_titles'] == ['After Album']
    assert after['album_titles'] == ['After Album']
    assert after['stale_gallery_headers'] == 0
    assert after['journal'] == []
    assert after['publication_xid'] != before['publication_xid']
