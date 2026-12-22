"""Check actual Latin target membership, including the Isaiah chapter seam."""
import os
import sqlite3
from contextlib import closing

import pytest

from catss import align_vulgate as av, build_vulgate, parse_vulgate


@pytest.mark.parametrize("split", [False, True])
def test_isaiah_boundary(tmp_path, split):
    db = tmp_path / "source.db"
    with closing(sqlite3.connect(db)) as c:
        c.executescript("""
            CREATE TABLE books(id INTEGER PRIMARY KEY, osis TEXT);
            INSERT INTO books VALUES(23,'Isa');
            CREATE TABLE verses(id INTEGER PRIMARY KEY, book_id, chapter, verse);
            INSERT INTO verses VALUES(1,23,63,19),(2,23,64,1);
            CREATE TABLE alignments(id INTEGER PRIMARY KEY, verse_id, row_order, mt_unicode);
            INSERT INTO alignments VALUES(10,1,1,'היינו'),(11,1,2,'לוא'),(12,2,1,'כקדח');
        """)
        if split:
            c.executescript("""
                ALTER TABLE verses ADD COLUMN part INTEGER DEFAULT 1;
                INSERT INTO verses VALUES(3,23,63,19,2);
                UPDATE alignments SET verse_id=3 WHERE id=11;
            """)
        index = build_vulgate._load_catss_verse_index(db)
        c.executescript(build_vulgate.SCHEMA)
        for wid, (ch, v, part) in enumerate([(63, 19, 1), (64, 1, 2), (64, 2, 1)], 1):
            ref = parse_vulgate._map_ref("Is", ch, v)
            vid = index[(*ref, part)]
            c.execute("INSERT INTO vulgate_verse_map VALUES(?, 'Is', ?, ?, ?, ?, ?, ?, 'mt', 'x')",
                      (wid, ch, v, *ref, vid))
            c.execute("INSERT INTO vulgate_words VALUES(?, ?, 1, 'x', 'x', NULL, NULL)", (wid, wid))
        assert [pair[2] for pair in av._gather_pairs(c, c, "mt")] == [[10], [11], [12]]
        assert parse_vulgate._map_ref("Is", 64, 12) == ("Isa", 64, 11)


@pytest.mark.skipif(not os.getenv("FW_VULGATE"), reason="requires rebuilt FirstWord OT packs")
def test_every_ot_target_belongs_to_its_pivot():
    with closing(sqlite3.connect(":memory:")) as db:
        for alias, variable in (("base", "FW_CATSS"), ("morph", "FW_CATSS_MORPH"), ("latin", "FW_VULGATE")):
            db.execute(f"ATTACH ? AS {alias}", (os.environ[variable],))
        assert not db.execute("""
            SELECT v.id FROM vulgate_verse_map v
            LEFT JOIN base.verses b ON b.id=v.catss_verse_id
            LEFT JOIN base.books k ON k.id=b.book_id
            WHERE v.catss_verse_id IS NOT NULL AND
              (v.catss_osis IS NOT k.osis OR v.catss_chapter IS NOT b.chapter OR v.catss_verse IS NOT b.verse)
            LIMIT 1
        """).fetchone()
        total, = db.execute("SELECT count(*) FROM vulgate_align").fetchone()
        checked = 0
        for pivot in ("mt", "lxx"):
            for words, _, ids, subs, kinds, _ in av._gather_pairs(db, db, pivot):
                valid = set(zip(kinds, ids, subs))
                for wid in words:
                    for kind, tid, sub, actual in db.execute(
                            "SELECT target_kind,target_id,target_sub,pivot FROM vulgate_align WHERE vulgate_word_id=?", (wid,)):
                        assert actual == pivot and (kind, tid, sub) in valid, (wid, kind, tid, sub)
                        checked += 1
        assert checked == total > 0


def test_failed_realign_preserves_existing_links(tmp_path, monkeypatch):
    pack = tmp_path / "vulgate.sqlite"
    pivot = tmp_path / "catss.sqlite"
    pivot.touch()
    with closing(sqlite3.connect(pack)) as db:
        db.executescript("CREATE TABLE vulgate_align(id INTEGER); INSERT INTO vulgate_align VALUES(42);")

    def fail(*args):
        raise ValueError("unexpected boundary")

    monkeypatch.setattr(av, "_gather_pairs", fail)
    with pytest.raises(ValueError, match="unexpected boundary"):
        av.align(pack, pivot)
    with closing(sqlite3.connect(pack)) as db:
        assert db.execute("SELECT * FROM vulgate_align").fetchall() == [(42,)]


def test_firstword_range_and_canonical_cap(tmp_path):
    from scripts.prepare_firstword_morph import prepare

    base, morph = tmp_path / "base.db", tmp_path / "morph.db"
    with closing(sqlite3.connect(base)) as db, db:
        db.executescript("""
            CREATE TABLE verses(id,book_id,chapter,verse,part,esv_chapter,esv_verse);
            INSERT INTO verses VALUES(1,24,7,27,1,7,27),(2,24,7,28,1,7,28),(3,27,3,33,1,3,30);
            CREATE TABLE alignments(verse_id,row_order,lxx_unicode);
        """)
        db.executemany("INSERT INTO alignments VALUES(2,?,?)", [(i, str(i)) for i in range(24)])
        with closing(sqlite3.connect(morph)) as m:
            db.commit()
            db.backup(m)
            m.executescript("""
                INSERT INTO verses VALUES(4,27,3,34,1,3,22);
                UPDATE verses SET esv_verse=26 WHERE id=1;
                CREATE TABLE lxx_morph(id,verse_id,position,surface_unicode,range_end);
                INSERT INTO lxx_morph VALUES(25,4,1,'extra',NULL);
            """)
            m.executemany("INSERT INTO lxx_morph VALUES(?,1,?,?,28)", [(i, i+20, str(i)) for i in range(24)])
            m.commit()
    with closing(sqlite3.connect(base)) as db, db:
        db.execute("UPDATE alignments SET lxx_unicode='different' WHERE row_order=0")
    with pytest.raises(ValueError, match="Jeremiah"):
        prepare(base, morph)
    with closing(sqlite3.connect(base)) as db, db:
        db.execute("UPDATE alignments SET lxx_unicode='0' WHERE row_order=0")
    assert prepare(base, morph) == 1
    assert prepare(base, morph) == 0
    with closing(sqlite3.connect(morph)) as m:
        assert m.execute("SELECT esv_verse FROM verses WHERE id=1").fetchone() == (28,)
        assert m.execute("SELECT min(position),max(position),count(*) FROM lxx_morph").fetchone() == (1, 24, 24)
