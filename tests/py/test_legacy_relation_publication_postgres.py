"""0312: an old full writer's publication is journaled and never trusted without a foreground inventory rebuild."""
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from tests.py.test_multidestination_tag_edit_postgres import multi_destination_library
from tests.py.test_postgres_structural_tag_edit import _CommitSuppressingConnection


def _publish_as_old_full_writer(fixture, *, journal_gap=False):
    """What a pre-0312 build does: rename an artist, then write its full relation views into the library row."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.cache import serialize_relation_views
    from music_app.services.relation_projection_builder import LEGACY_ALIAS_POLICY

    connection = fixture['connection']
    wrapped = _CommitSuppressingConnection(connection)
    library_id = fixture['library_id']
    connection.execute("""update library.local_artists set name=name || ' legacy'
        where id=(select artist_id from library.local_albums where id=%s)""", (fixture['albums']['Original'],))
    rows = wrapped.execute(relations.load_relation_source_rows_sql()).fetchall()
    views = relations.build_postgres_relation_views(rows, alias_policy=LEGACY_ALIAS_POLICY)
    metadata = relations.build_ready_relation_projection_metadata(
        relations.relation_source_fingerprint(rows), reason='legacy_full_writer', duration_ms=0, source_row_count=len(rows))
    cache = connection.execute("select metadata->'scan_cache' from library.libraries where id=%s", (library_id,)).fetchone()[0]
    stamp = float(cache.get('relations_last_built') or 0) + 1
    cache.update(relation_views=serialize_relation_views(views), relations_last_built=stamp, relation_projection=metadata)
    wrapped.execute("""update library.libraries set metadata=jsonb_set(metadata,'{scan_cache}',%s::jsonb) where id=%s""",
                    (Jsonb(cache), library_id))
    if journal_gap:
        connection.execute('update library.local_relation_dirty_albums set first_gallery_generation=first_gallery_generation+1 where library_id=%s', (library_id,))
    connection.commit()
    journal = connection.execute('select album_id,first_gallery_generation from library.local_relation_dirty_albums where library_id=%s order by album_id', (library_id,)).fetchall()
    assert any(row[0] == -1 for row in journal)
    return journal


@pytest.mark.parametrize('publication', ['complete', 'journal_gap'])
def test_background_replay_refuses_an_old_full_writers_publication(multi_destination_library, monkeypatch, publication):
    """Builds that write the library row's relation_views copy are unsupported after 0312 (owner, 2026-11-29).
    Their publication carries no evidence the replay can trust: it keeps the journal and every published row."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped

    fixture = multi_destination_library
    connection = fixture['connection']
    library_id = fixture['library_id']
    previous_fingerprint = connection.execute('select source_fingerprint from library.local_relation_projection_state where library_id=%s', (library_id,)).fetchone()[0]
    previous_headers = connection.execute('select scope_key,source_generation,revision from library.gallery_membership_headers where library_id=%s order by scope_key', (library_id,)).fetchall()
    previous_legacy = connection.execute('select library.local_relation_compatibility_views(%s)', (library_id,)).fetchone()[0]
    journal = _publish_as_old_full_writer(fixture, journal_gap=publication == 'journal_gap')
    # Only the scoped loader may run; the full-inventory one is forbidden.
    monkeypatch.setattr(relations, 'load_relation_source_rows_sql',
                        lambda: pytest.fail('Background replay must not reload the full inventory'))
    with pytest.raises(RuntimeError, match='[Ll]egacy publication|baseline is unavailable'):
        scoped.ensure_pending_relation_projection_ready(fixture['config'])
    assert connection.execute('select album_id,first_gallery_generation from library.local_relation_dirty_albums where library_id=%s order by album_id', (library_id,)).fetchall() == journal
    assert connection.execute('select source_fingerprint from library.local_relation_projection_state where library_id=%s', (library_id,)).fetchone()[0] == previous_fingerprint
    assert connection.execute('select scope_key,source_generation,revision from library.gallery_membership_headers where library_id=%s order by scope_key', (library_id,)).fetchall() == previous_headers
    assert connection.execute('select library.local_relation_compatibility_views(%s)', (library_id,)).fetchone()[0] == previous_legacy


def _park_the_index(fixture):
    """FTC-TAGS-050's state: an edit journaled while the compatibility evidence was missing, so the reconciliation
    owner's one-time backfill cannot prove the legacy contract and parks the index state."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped

    connection = fixture['connection']
    library_id = fixture['library_id']
    connection.execute("""update library.local_artists set name=name || ' parked'
        where id=(select artist_id from library.local_albums where id=%s)""", (fixture['albums']['Original'],))
    connection.execute('delete from library.local_relation_compatibility_state where library_id=%s', (library_id,))
    connection.commit()
    plan = scoped.relation_reconciliation_plan(fixture['config'])
    assert plan['action'] == 'backfill'
    with pytest.raises(relations.RelationInitializationRequired):
        scoped.run_relation_compatibility_backfill(fixture['config'], plan['evidence'])
    record = connection.execute("select metadata->'relation_compatibility_backfill'->>'status' from library.libraries where id=%s",
                                (library_id,)).fetchone()[0]
    assert record == 'parked'
    return connection.execute('select album_id from library.local_relation_dirty_albums where library_id=%s order by album_id',
                              (library_id,)).fetchall()


def test_startup_rebuilds_a_parked_index_without_replaying_it_first(multi_destination_library, monkeypatch):
    """U6.3a (owner, 2026-12-04): a parked index never waits for a Full Rescan. Only the start-up owner rebuilds it
    from the inventory, seen up front (no doomed keyed replay first); every other caller keeps the refusal."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services.cache import serialize_relation_views
    from music_app.services.relation_projection_builder import LEGACY_ALIAS_POLICY

    fixture = multi_destination_library
    connection = fixture['connection']
    library_id = fixture['library_id']
    journal = _park_the_index(fixture)
    assert journal
    config = {**fixture['config'], 'SHARED_LIBRARY_BROWSE_ONLY': False}
    # Named columns, as the app's own connections return them (the fixture's connection returns tuples).
    row = connection.cursor(row_factory=dict_row).execute(relations._load_relation_projection_sql()).fetchone()
    connection.commit()
    assert relations._relation_projection_scan_cache_from_row(row)['parked_publication'] is True

    # A caller other than the start-up owner keeps today's refusal (without compatibility evidence no stored rows
    # serve, so it raises): journal kept, no rebuild.
    with pytest.raises(relations.RelationReconciliationRequired):
        relations.ensure_relation_projection_ready(config)
    assert connection.execute('select album_id from library.local_relation_dirty_albums where library_id=%s order by album_id',
                              (library_id,)).fetchall() == journal
    connection.commit()

    replays = []
    monkeypatch.setattr(scoped, 'ensure_pending_relation_projection_ready',
                        lambda *args, **kwargs: replays.append(args) or pytest.fail('A parked index cannot be replayed'))
    progress = []
    result = relations.ensure_relation_projection_ready(config, rebuild_unpublished=True, progress=progress.append)

    assert replays == []
    assert result['ready'] is True and result['startup_rebuilt'] is True
    assert progress[-1]['state'] == 'completed'
    assert connection.execute('select count(*) from library.local_relation_dirty_albums where library_id=%s',
                              (library_id,)).fetchone()[0] == 0
    rows = _CommitSuppressingConnection(connection).execute(relations.load_relation_source_rows_sql()).fetchall()
    legacy = serialize_relation_views(relations.build_postgres_relation_views(rows, alias_policy=LEGACY_ALIAS_POLICY))
    current = serialize_relation_views(relations.build_postgres_relation_views(rows))
    stored = connection.execute('select library.local_relation_compatibility_views(%s), library.local_relation_views(%s,true)',
                                (library_id, library_id)).fetchone()
    assert scoped._relation_views_equal(stored[0], legacy)
    assert scoped._relation_views_equal(stored[1], current)
    connection.commit()
    assert scoped.tag_edit_baseline_ready(config) is True
    # The rebuild replaced the parked index state: the next start neither replays nor rebuilds it.
    assert relations.ensure_relation_projection_ready(config, rebuild_unpublished=True)['startup_rebuilt'] is False
    assert scoped.relation_reconciliation_plan(config)['action'] == 'none'


def test_startup_rebuilds_an_old_full_writers_publication_from_the_inventory(multi_destination_library, monkeypatch):
    """Production ran 0.11.70 over branch migrations (2026-12-04): its journal held 14,918 albums and a library-wide
    marker beside its own relation_views copy. The replay can never prove that publication, so the start-up owner
    goes straight to the one-time inventory rebuild, with progress, and never starts the doomed replay."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services.relation_projection_builder import LEGACY_ALIAS_POLICY

    fixture = multi_destination_library
    connection = fixture['connection']
    library_id = fixture['library_id']
    _publish_as_old_full_writer(fixture)
    monkeypatch.setattr(scoped, 'ensure_pending_relation_projection_ready',
                        lambda *args, **kwargs: pytest.fail("An old full writer's publication cannot be replayed"))
    config = {**fixture['config'], 'SHARED_LIBRARY_BROWSE_ONLY': False}
    progress = []
    result = relations.ensure_relation_projection_ready(config, rebuild_unpublished=True, progress=progress.append)

    assert result['ready'] is True and result['startup_rebuilt'] is True
    assert progress[-1]['state'] == 'completed'
    assert connection.execute('select count(*) from library.local_relation_dirty_albums where library_id=%s', (library_id,)).fetchone()[0] == 0
    # The old writer's copy is gone with the rebuild, so the next start does not rebuild again.
    assert connection.execute("select metadata->'scan_cache' ? 'relation_views' from library.libraries where id=%s", (library_id,)).fetchone()[0] is False
    rows = _CommitSuppressingConnection(connection).execute(relations.load_relation_source_rows_sql()).fetchall()
    from music_app.services.cache import serialize_relation_views
    legacy = serialize_relation_views(relations.build_postgres_relation_views(rows, alias_policy=LEGACY_ALIAS_POLICY))
    current = serialize_relation_views(relations.build_postgres_relation_views(rows))
    stored = connection.execute('select library.local_relation_compatibility_views(%s), library.local_relation_views(%s,true)',
                                (library_id, library_id)).fetchone()
    assert scoped._relation_views_equal(stored[0], legacy)
    assert scoped._relation_views_equal(stored[1], current)
    connection.commit()
    assert scoped.tag_edit_baseline_ready(config) is True
    assert relations.ensure_relation_projection_ready(config, rebuild_unpublished=True)['startup_rebuilt'] is False
