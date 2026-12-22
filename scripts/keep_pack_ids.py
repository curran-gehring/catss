"""Give rebuilt FirstWord packs the row IDs their published versions already use.

FirstWord updates each pack on its own, and vulgate.sqlite links to verse,
alignment and morphology rows by ID. A rebuild that restores rows renumbers
everything after them, so a device holding a mix of old and new packs would
follow links to the wrong text. Here every published row keeps its ID and only
the restored rows get new ones, above the old range.

    python scripts/keep_pack_ids.py PUBLISHED_DIR REBUILT_DIR OUT_DIR
"""
import argparse
import shutil
import sqlite3
from collections import defaultdict
from contextlib import closing
from itertools import count
from pathlib import Path

BASE, MORPH, LATIN = "catss.sqlite", "catss_morph.sqlite", "vulgate.sqlite"

# What makes a row the same row. Labels and lemmas may be corrected in place.
ALIGNMENT = "verse_id, id, mt_unicode, lxx_unicode FROM {}.alignments ORDER BY verse_id, row_order"
WORD = "verse_id, id, surface_unicode, subverse, parse_code FROM {}.lxx_morph ORDER BY verse_id, position"


def _verse_ids(db) -> dict[int, int]:
    """Rebuilt verse ID -> kept ID, checked to be one numbering across both packs."""
    def verses(schema, part):
        return {tuple(ref): vid for vid, *ref in db.execute(
            f"SELECT id, book_id, chapter, verse, {part} FROM {schema}.verses")}

    old, new = verses("old_base", "part"), verses("main", "part")
    for morph, base in ((verses("old_morph", 1), old), (verses("morph", 1), new)):
        if any(base.get(ref) != vid for ref, vid in morph.items()):
            raise ValueError("Base and morphology verse IDs disagree")
    if lost := old.keys() - new.keys():
        raise ValueError(f"Published verses are missing from the rebuild: {sorted(lost)[:5]}")
    fresh = count(max(old.values()) + 1)
    return {vid: old[ref] if ref in old else next(fresh)
            for ref, vid in sorted(new.items(), key=lambda item: item[1])}


def _row_ids(db, select: str, old_schema: str, new_schema: str, verse_ids: dict[int, int]) -> dict[int, int]:
    """Rebuilt row ID -> kept ID. Each verse's published rows must survive, in order."""
    table = select.split(".", 1)[1].split()[0]
    published, rebuilt = defaultdict(list), defaultdict(list)
    for vid, rid, *text in db.execute("SELECT " + select.format(old_schema)):
        published[vid].append((rid, text))
    for vid, rid, *text in db.execute("SELECT " + select.format(new_schema)):
        rebuilt[verse_ids[vid]].append((rid, text))
    ids, restored = {}, []
    for vid, rows in rebuilt.items():
        waiting = iter(published.pop(vid, ()))
        expected = next(waiting, None)
        for rid, text in rows:
            if expected and expected[1] == text:
                ids[rid] = expected[0]
                expected = next(waiting, None)
            else:
                restored.append(rid)
        if expected:
            raise ValueError(f"{table}: published row {expected[0]} {expected[1]} is missing or moved")
    if published:
        raise ValueError(f"{table}: no rows left for published verses {sorted(published)[:5]}")
    ids.update(zip(sorted(restored), count(max(ids.values()) + 1)))
    return ids


def _check_reading_order(db, verse_ids: dict[int, int]) -> None:
    """FirstWord orders the source verses behind one ESV verse by ID."""
    shown = defaultdict(list)
    for vid, *ref in db.execute("""
        SELECT id, book_id, esv_chapter, esv_verse FROM main.verses
        WHERE id IN (SELECT verse_id FROM main.alignments UNION SELECT verse_id FROM morph.lxx_morph)
        ORDER BY id"""):
        shown[tuple(ref)].append(verse_ids[vid])
    if moved := [ref for ref, ids in shown.items() if ids != sorted(ids)]:
        raise ValueError(f"New IDs would change the reading order at {moved[:5]}")


def _renumber(db, table: str, column: str, ids: dict[int, int], where: str = "1") -> None:
    """Swap IDs through negative values, so no UNIQUE constraint sees a clash."""
    db.execute("CREATE TEMP TABLE ids(rebuilt INTEGER PRIMARY KEY, kept INTEGER NOT NULL)")
    db.executemany("INSERT INTO ids VALUES(?,?)", ids.items())
    if row := db.execute(f"SELECT {column} FROM {table} WHERE {where} AND {column} IS NOT NULL"
                         f" AND {column} NOT IN (SELECT rebuilt FROM ids) LIMIT 1").fetchone():
        raise ValueError(f"{table}.{column}: target {row[0]} does not exist")
    db.execute(f"UPDATE {table} SET {column}=-(SELECT kept FROM ids WHERE rebuilt={column})"
               f" WHERE {where} AND {column} IS NOT NULL")
    db.execute(f"UPDATE {table} SET {column}=-{column} WHERE {where} AND {column} IS NOT NULL")
    db.execute("DROP TABLE temp.ids")


def keep_ids(published: Path, rebuilt: Path, out: Path) -> dict[str, int]:
    out.mkdir(parents=True, exist_ok=True)
    targets = [out / name for name in (BASE, MORPH, LATIN)]
    if existing := [str(t) for t in targets if t.exists()]:
        raise FileExistsError(f"Refusing to overwrite {existing}")
    try:
        for target in targets:
            shutil.copyfile(rebuilt / target.name, target)
        with closing(sqlite3.connect(targets[0].resolve().as_uri() + "?mode=rw", uri=True)) as db:
            for alias, path, mode in (("morph", targets[1], "rw"), ("latin", targets[2], "rw"),
                                      ("old_base", published / BASE, "ro"), ("old_morph", published / MORPH, "ro")):
                db.execute(f"ATTACH ? AS {alias}", (path.resolve(strict=True).as_uri() + f"?mode={mode}",))
            verses = _verse_ids(db)
            rows = _row_ids(db, ALIGNMENT, "old_base", "main", verses)
            words = _row_ids(db, WORD, "old_morph", "morph", verses)
            _check_reading_order(db, verses)
            with db:
                for table, column, ids, *where in (
                        ("main.verses", "id", verses), ("main.alignments", "verse_id", verses),
                        ("main.alignments", "id", rows),
                        ("morph.verses", "id", verses), ("morph.lxx_morph", "verse_id", verses),
                        ("morph.lxx_morph", "id", words),
                        ("latin.vulgate_verse_map", "catss_verse_id", verses),
                        ("latin.vulgate_align", "target_id", rows, "target_kind='mt_row'"),
                        ("latin.vulgate_align", "target_id", words, "target_kind='lxx_word'")):
                    _renumber(db, table, column, ids, *where)
            for schema in ("main", "morph", "latin"):
                db.execute(f"VACUUM {schema}")
    except BaseException:
        for target in targets:
            target.unlink(missing_ok=True)
        raise
    return {"verses": len(verses), "alignments": len(rows), "lxx_morph": len(words)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("published", "rebuilt", "out"):
        parser.add_argument(name, type=Path)
    print("Rows numbered:", keep_ids(**vars(parser.parse_args())))
