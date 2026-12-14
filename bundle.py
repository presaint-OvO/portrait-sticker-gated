"""Export comparison boards for a concrete acceptance round, with provenance."""
import argparse
from pathlib import Path
import zipfile

from desk import comparison, name
from store import Store, read, pack


def bundle(store, destination, limit, include_accepted=False, accepted_only=False):
    if not 1 <= limit <= 1000:
        raise ValueError("Choose 1–1000 pairs")
    with store.connect(False) as c:
        jobs = c.execute("""SELECT * FROM jobs WHERE ((? AND state='pending') OR (? AND state='approved'))
                        AND (json_extract(verdict,'$.verdict')='pass' OR
                             (state='approved' AND decision='accept')) ORDER BY updated,id LIMIT ?""",
                         (not accepted_only,include_accepted or accepted_only,limit)).fetchall()
    if not jobs:
        raise ValueError("No eligible pairs")
    manifest = []
    with zipfile.ZipFile(destination,"x") as archive:
        for row in jobs:
            meta = read(store.qa / ".work/selected" / (row["pid"]+".json"))
            archive.writestr(name(row), comparison(store, row))
            manifest.append(dict(file=name(row),pid=row["pid"],kind=row["kind"],revision=row["rev"],
                                 status=row["state"],sha256=row["digest"],source_sha256=meta["sha256"],
                                 author=meta["author"],original_url=meta["original_url"],license=meta["license"],
                                 changes="Segmented input at left, generated sticker at right."))
        archive.writestr("manifest.json",pack(manifest))
    return len(manifest)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--limit",type=int,default=50)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--include-accepted", action="store_true")
    mode.add_argument("--accepted-only", action="store_true")
    args=parser.parse_args()
    print(bundle(Store(), args.output, args.limit, args.include_accepted, args.accepted_only), "pairs")
