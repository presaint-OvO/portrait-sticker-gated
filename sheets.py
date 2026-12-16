"""Layout only. Export exactly the versions actually signed in the current round."""
import os
from pathlib import Path
import shutil
import tempfile

from PIL import ImageFont

from render import _renderer
from store import EMOTIONS, sha


def directory(store):
    return store.home.parent.parent/"已验收表情包"


def approved(c,pid):
    rows=list(c.execute("""SELECT j.* FROM followup_items f JOIN signed_latest h USING(pid,kind)
          JOIN jobs j ON j.id=h.signed_id AND j.pid=h.pid AND j.kind=h.kind AND j.parent=h.parent
          WHERE f.pid=? AND j.state='approved' AND j.decision='accept'""",(pid,)))
    if {r["kind"] for r in rows}==set(EMOTIONS) and len({r["parent"] for r in rows})==1:
        return rows


def export_ready(store):
    with store.connect(False) as c:
        people=[r[0] for r in c.execute("""SELECT pid FROM followup_items JOIN signed_latest USING(pid,kind)
                  GROUP BY pid HAVING count(signed_id)=?""",(len(EMOTIONS),))]
    exported=[]
    for pid in people:
        root=directory(store)
        dest=root/(pid+"_4x4.png")
        if dest.exists():
            continue
        with store.connect(False) as c:
            c.execute("BEGIN")
            rows=approved(c,pid)
            if not rows:
                continue
            person=c.execute("SELECT * FROM people WHERE pid=?",(pid,)).fetchone()
        store.parent(rows[0])
        if sha(store.source(pid))!=person["digest"]:
            raise ValueError("输入图已变化 "+pid)
        root.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            folder=Path(tmp)/pid
            folder.mkdir()
            tiles=[("input",store.photo(pid),person["photo_digest"])]
            tiles.extend((r["kind"],store.image(r),r["digest"]) for r in rows)
            for name,src,digest in tiles:
                tile=folder/(name+".png")
                shutil.copyfile(src,tile)
                if sha(tile)!=digest:
                    raise ValueError("签收文件校验失败 "+pid+"/"+name)
            _,imaging,_=_renderer(store.qa)
            font=ImageFont.truetype(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"),27)
            path=imaging.make_sheet(folder,EMOTIONS,font)
            with store.connect() as c:
                latest=approved(c,pid)
                if latest and {j["id"] for j in latest}=={j["id"] for j in rows} and not dest.exists():
                    path.rename(dest)
                    exported.append(dest)
    return exported
