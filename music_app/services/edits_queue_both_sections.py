"""The albums of a kind that wait for approval and are applied at once (0986), so that its heading counts each once.

The queue's counts are kept for each section. Beside its groups an album with changes of a kind in both sections keeps
one more, in a section of its own, whose stored total the heading takes off. It leaves as soon as one of the two does.
The albums stored before 0986 took theirs from that migration.
"""
from __future__ import annotations

BOTH = "both"
# Of ``listed``, the queue's rows: when the album's kind stops standing in both sections, and that it does now.
LEAVES_AT_SQL = """least(max({row}.leaves_at) filter (where {row}.section = 'review'),
                   max({row}.leaves_at) filter (where {row}.section = 'applied'))"""
IN_BOTH_SQL = "min({row}.section) <> max({row}.section)"
