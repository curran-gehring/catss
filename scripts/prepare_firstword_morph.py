"""Reconcile the staged FirstWord morphology pack after both canonical filters."""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def prepare(base: Path, morph: Path) -> int:
    with closing(sqlite3.connect(morph.resolve(strict=True).as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("ATTACH ? AS base", (base.resolve(strict=True).as_uri() + "?mode=ro",))
        db.execute("BEGIN")
        # The Hebrew cap is applied before remapping to display coordinates
        # in the base. Using the Greek labels instead keeps the additions.
        if db.execute("SELECT max(verse) FROM base.verses WHERE book_id=27 AND chapter=3").fetchone() != (33,):
            raise ValueError("Expected the canonical FirstWord Daniel 3 base")
        db.execute("""
            CREATE TEMP TABLE extra AS SELECT id FROM main.verses
            WHERE book_id=27 AND chapter=3 AND verse BETWEEN 34 AND 97
        """)
        removed = db.execute("DELETE FROM main.lxx_morph WHERE verse_id IN extra").rowcount
        db.execute("DELETE FROM main.verses WHERE id IN extra")
        if db.execute("""
            SELECT id,book_id,chapter,verse FROM main.verses
            EXCEPT SELECT id,book_id,chapter,verse FROM base.verses WHERE part=1
        """).fetchone() or db.execute("""
            SELECT id,book_id,chapter,verse FROM base.verses WHERE part=1
            EXCEPT SELECT id,book_id,chapter,verse FROM main.verses
        """).fetchone():
            raise ValueError("Base and morphology verse IDs disagree")

        # The interlinear skips this combined block, so nearest-neighbour
        # placement would attach all 24 words to 7:26. CCAT's 7:28 Greek
        # parallel cells match the entire block in order.
        words = db.execute("""
            SELECT v.id,m.id,m.surface_unicode,m.range_end FROM main.verses v
            JOIN main.lxx_morph m ON m.verse_id=v.id
            WHERE v.book_id=24 AND v.chapter=7 AND v.verse=27 ORDER BY m.position
        """).fetchall()
        greek = [token for cell, in db.execute("""
            SELECT a.lxx_unicode FROM base.verses v JOIN base.alignments a ON a.verse_id=v.id
            WHERE v.book_id=24 AND v.esv_chapter=7 AND v.esv_verse=28 ORDER BY a.row_order
        """) for token in (cell or "").split()]
        if len(words) != 24 or any(end != 28 for _, _, _, end in words) or [w[2] for w in words] != greek:
            raise ValueError("Recheck the Jeremiah 7:27/28 range against the parallel text")
        vid = words[0][0]
        if db.execute("""
            SELECT 1 FROM main.verses v JOIN main.lxx_morph m ON m.verse_id=v.id
            WHERE v.book_id=24 AND v.esv_chapter=7 AND v.esv_verse=28 AND v.id<>?
        """, (vid,)).fetchone():
            raise ValueError("Jeremiah 7:28 already has another morphology block")
        db.execute("UPDATE main.verses SET esv_chapter=7, esv_verse=28 WHERE id=?", (vid,))
        db.execute("UPDATE main.lxx_morph SET position=-position WHERE verse_id=?", (vid,))
        db.executemany("UPDATE main.lxx_morph SET position=? WHERE id=?",
                       [(n, w[1]) for n, w in enumerate(words, 1)])
        return removed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("morph", type=Path)
    args = parser.parse_args()
    print("Daniel addition words removed:", prepare(args.base, args.morph))
