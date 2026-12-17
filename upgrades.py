"""Transactional retirement of the superseded upset target. Run with the worker lock."""
import policy


IRRITATION = "烦躁时皱眉。圆眼只压平上缘，下缘保留圆弧，虹膜自然延伸至下缘，不能把下半眼画成大片眼白。嘴是短小的波浪线。头旁仅一条连续扭曲的波浪线贴纸，白边完整。没有泪滴或泪痕。"


def refine_upset(c,prompt):
    """Apply the signed visual correction to unstarted pilot jobs only."""
    if not c.execute("INSERT OR IGNORE INTO settings VALUES('upset_detail_v1','1')").rowcount:
        return
    if c.execute("""INSERT OR IGNORE INTO policies(key,scope,title,baseline,proposal,why)
                 VALUES('irritation','upset','烦躁的眼型、嘴宽与符号',
                 '皱眉、半开眼和波浪嘴。头周围有扭曲的波浪形符号贴纸，眼角干爽。',?,
                 '首批图容易出现一圈符号、下半眼露白或嘴线太长。收紧这三处的判定。')""",(IRRITATION,)).rowcount:
        policy.choose(c,"irritation","new",0)
    # Never relabel an image or modify the prompt of an existing render.
    c.execute("""UPDATE jobs SET prompt=? WHERE kind='upset' AND state='queued' AND digest IS NULL
                  AND errors=0 AND prompt LIKE 'Edit this same chibi sticker to show clear irritation and exasperation%'""",
              (prompt,))
    c.execute("""INSERT OR IGNORE INTO examples(job,policy) SELECT id,'irritation' FROM jobs
                 WHERE kind='upset' AND decision='reject' AND reason LIKE '%下半眼%' AND reason LIKE '%波浪线%'""")


LEGACY = """SELECT 1 FROM jobs WHERE kind='upset' AND rev=1
            AND prompt LIKE 'Edit this same chibi sticker to express upset.%'"""


def legacy_upset(c):
    return (not c.execute("SELECT 1 FROM settings WHERE k='upset_irritated_v1'").fetchone()
            and c.execute(LEGACY).fetchone())


def migrate_upset(c, prompt):
    if not c.execute("INSERT OR IGNORE INTO settings VALUES('upset_irritated_v1','1')").rowcount:
        return
    if not c.execute(LEGACY).fetchone():
        return

    # The old image files stay in attempts/<pid>/upset. The new branch has a
    # separate path and fresh IDs so stale tabs cannot sign a different picture.
    high=c.execute("SELECT max(id) FROM jobs").fetchone()[0]
    c.execute("""CREATE TEMP TABLE outgoing AS
                 SELECT id FROM jobs WHERE kind='upset'""")
    c.execute("CREATE UNIQUE INDEX outgoing_id ON outgoing(id)")
    c.execute("""CREATE TEMP TABLE retired_rules AS
                 SELECT key FROM policies WHERE scope='upset'""")
    targets = (
        ("choices", "policy IN (SELECT key FROM retired_rules)"),
        ("examples","job IN (SELECT id FROM outgoing) OR policy IN (SELECT key FROM retired_rules)"),
        ("policies","key IN (SELECT key FROM retired_rules)"),
        ("panels","head IN (SELECT id FROM outgoing) OR chosen IN (SELECT id FROM outgoing)"),
        *((table, "job IN (SELECT id FROM outgoing)") for table in
          ("events","lessons","rechecks","deferred","agent_fails")),
        ("jobs","id IN (SELECT id FROM outgoing)"),
    )
    for table,where in targets:
        archive="retired_upset_"+table
        c.execute(f"CREATE TABLE {archive} AS SELECT * FROM {table} WHERE {where}")
        saved=c.execute(f"SELECT count(*) FROM {archive}").fetchone()[0]
        if c.execute(f"DELETE FROM {table} WHERE {where}").rowcount != saved:
            raise RuntimeError("Failed to archive "+table)
    # Only the old target is replaced. Preserve each parent's original queue
    # position, including parents whose old expression was already signed off.
    c.execute("""INSERT INTO jobs(id,pid,kind,parent,rev,prompt,state,updated)
                 SELECT ? + row_number() OVER (ORDER BY min(id)),pid,'upset',parent,1,?,'queued',min(created)
                 FROM retired_upset_jobs GROUP BY pid,parent""",(high,prompt))
    c.execute("""UPDATE lessons SET lesson=replace(lesson,'整体仅显委屈','整体仅显难过')
                 WHERE scope='confused' AND lesson LIKE '%整体仅显委屈%'""")
    if c.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("Invalid parent or policy reference after upset migration")
    c.execute("DROP TABLE outgoing")
    c.execute("DROP TABLE retired_rules")
    return True
