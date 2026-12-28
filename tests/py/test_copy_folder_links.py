"""The relation pass's copy-link step: which albums it is sent for, and what it reads."""
from __future__ import annotations

import inspect
import re


def test_the_copy_link_step_is_sent_for_marked_albums_only_and_reads_its_own_keys():
    from music_app.services import copy_folder_links, scoped_relation_projection

    source = inspect.getsource(scoped_relation_projection.publish_affected_relation_projection)
    # A batch without a marked album never plans the step.
    assert source.index("if relinked:") < source.index("_refresh_marked_copy_links(")
    assert "COPY_LINK_CTES" not in source and not hasattr(copy_folder_links, "refresh_copy_folders_and_links")
    assert set(re.findall(r"%\((\w+)\)s", copy_folder_links.COPY_LINK_CTES)) == {"library_id", "copy_album_ids"}


def test_the_relink_reads_the_classes_counted_in_the_same_statement():
    from music_app.services import copy_folder_links

    relink = copy_folder_links.COPY_LINK_CTES.split("artist_linkable as materialized", 1)[1]
    # The statement's own class write is not visible to it: a counted class wins over the stored one.
    counted = relink.index("(select classes from counted_classes)")
    stored = relink.index("classes.is_copy_container, false)")
    assert relink.rindex("coalesce(", 0, counted) == relink.rindex("coalesce(", 0, stored)
    assert "copy_linked as (" in copy_folder_links.COPY_LINK_CTES
