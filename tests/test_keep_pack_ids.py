"""Restored rows must not renumber the rows that published packs already link to."""
import sqlite3
from contextlib import closing

import pytest

from scripts.keep_pack_ids import keep_ids

BASE = """
    CREATE TABLE verses(id INTEGER PRIMARY KEY, book_id, chapter, verse, part, esv_chapter, esv_verse,
                        UNIQUE(book_id,chapter,verse,part));
    CREATE TABLE alignments(id INTEGER PRIMARY KEY, verse_id, row_order, mt_unicode, lxx_unicode,
                            UNIQUE(verse_id,row_order));
"""
MORPH = """
    CREATE TABLE verses(id INTEGER PRIMARY KEY, book_id, chapter, verse, UNIQUE(book_id,chapter,verse));
    CREATE TABLE lxx_morph(id INTEGER PRIMARY KEY, verse_id, position, subverse, surface_unicode, parse_code,
                           lemma_unicode, UNIQUE(verse_id,position));
"""
LATIN = """
    CREATE TABLE vulgate_verse_map(id INTEGER PRIMARY KEY, catss_verse_id);
    CREATE TABLE vulgate_align(id INTEGER PRIMARY KEY, vulgate_word_id, target_kind, target_id, target_sub,
                               UNIQUE(vulgate_word_id,target_kind,target_id,target_sub));
"""


def _db(path, schema, **tables):
    with closing(sqlite3.connect(path)) as c, c:
        c.executescript(schema)
        for table, rows in tables.items():
            c.executemany(f"INSERT INTO {table} VALUES({','.join('?' * len(rows[0]))})", rows)


def _rows(path, sql):
    with closing(sqlite3.connect(path)) as c:
        return c.execute(sql).fetchall()


@pytest.fixture
def packs(tmp_path):
    """Verse 2 and one row inside verse 1 are restored, so every later ID shifts."""
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir(), new.mkdir()
    _db(old / "catss.sqlite", BASE,
        verses=[(1, 1, 1, 1, 1, 1, 1), (2, 1, 1, 3, 1, 1, 3)],
        alignments=[(1, 1, 1, "a", "α"), (2, 1, 2, "a", "α"), (3, 2, 1, "c", "γ")])
    _db(old / "catss_morph.sqlite", MORPH, verses=[(1, 1, 1, 1), (2, 1, 1, 3)],
        lxx_morph=[(1, 1, 1, None, "α", "N", "α"), (2, 2, 1, None, "γ", "N", "false")])
    _db(new / "catss.sqlite", BASE,
        verses=[(1, 1, 1, 1, 1, 1, 1), (2, 1, 1, 2, 1, 1, 2), (3, 1, 1, 3, 1, 1, 3)],
        alignments=[(1, 1, 1, "a", "α"), (2, 1, 2, "new", "ν"), (3, 1, 3, "a", "α"), (4, 3, 1, "c", "γ")])
    _db(new / "catss_morph.sqlite", MORPH, verses=[(1, 1, 1, 1), (2, 1, 1, 2), (3, 1, 1, 3)],
        lxx_morph=[(1, 1, 1, None, "α", "N", "α"), (2, 2, 1, None, "β", "N", "β"), (3, 3, 1, None, "γ", "N", "γ")])
    _db(new / "vulgate.sqlite", LATIN, vulgate_verse_map=[(1, 1), (2, 2), (3, 3), (4, None)],
        vulgate_align=[(1, 1, "mt_row", 2, 0), (2, 1, "mt_row", 3, 0), (3, 2, "mt_row", 4, 0),
                       (4, 3, "lxx_word", 3, 0), (5, 4, "lxx_word", 2, 0)])
    return old, new, tmp_path / "out"


def test_old_rows_keep_their_ids_and_restored_rows_get_new_ones(packs):
    old, new, out = packs
    keep_ids(old, new, out)
    assert _rows(out / "catss.sqlite", "SELECT id,verse FROM verses ORDER BY id") == [(1, 1), (2, 3), (3, 2)]
    assert _rows(out / "catss.sqlite", "SELECT id,verse_id,row_order,mt_unicode FROM alignments ORDER BY id") == [
        (1, 1, 1, "a"), (2, 1, 3, "a"), (3, 2, 1, "c"), (4, 1, 2, "new")]
    # A corrected lemma still counts as the same word.
    assert _rows(out / "catss_morph.sqlite", "SELECT id,verse_id,lemma_unicode FROM lxx_morph ORDER BY id") == [
        (1, 1, "α"), (2, 2, "γ"), (3, 3, "β")]
    assert _rows(out / "catss_morph.sqlite", "SELECT id,verse FROM verses ORDER BY id") == [(1, 1), (2, 3), (3, 2)]
    assert _rows(out / "vulgate.sqlite", "SELECT catss_verse_id FROM vulgate_verse_map ORDER BY id") == [
        (1,), (3,), (2,), (None,)]
    assert _rows(out / "vulgate.sqlite", "SELECT id,target_id FROM vulgate_align ORDER BY id") == [
        (1, 4), (2, 2), (3, 3), (4, 2), (5, 3)]


def _refused(packs, pack, sql, match):
    old, new, out = packs
    with closing(sqlite3.connect(new / pack)) as c, c:
        c.execute(sql)
    with pytest.raises(ValueError, match=match):
        keep_ids(old, new, out)
    assert not out.exists() or not list(out.iterdir())


@pytest.mark.parametrize("pack,sql,match", [
    ("catss.sqlite", "UPDATE alignments SET lxx_unicode='x' WHERE id=4", "alignments"),
    ("catss_morph.sqlite", "UPDATE lxx_morph SET surface_unicode='x' WHERE id=3", "lxx_morph"),
    ("catss.sqlite", "UPDATE verses SET verse=9 WHERE id=3", "verse"),
    ("catss_morph.sqlite", "UPDATE verses SET verse=9 WHERE id=3", "verse"),
    ("vulgate.sqlite", "UPDATE vulgate_align SET target_id=99 WHERE id=1", "target"),
])
def test_lost_or_mismatched_rows_are_refused(packs, pack, sql, match):
    _refused(packs, pack, sql, match)


def test_changed_reading_order_is_refused(packs):
    """The app orders the parts of one ESV verse by verse ID, so a restored part must not move to the end."""
    old, new, out = packs
    with closing(sqlite3.connect(new / "catss.sqlite")) as c, c:
        c.execute("INSERT INTO alignments VALUES(5,2,1,'b','β')")
    _refused(packs, "catss.sqlite", "UPDATE verses SET esv_verse=2 WHERE id=3", "reading order")


def test_existing_output_is_not_overwritten(packs):
    old, new, out = packs
    keep_ids(old, new, out)
    with pytest.raises(FileExistsError):
        keep_ids(old, new, out)
    assert (out / "catss.sqlite").exists()
