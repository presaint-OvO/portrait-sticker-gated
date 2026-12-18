"""Offline, separate workbenches. No media, running service or production database."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
import unittest

import expressions
import policy
import rulebook
from store import Store, EMOTIONS


class PortableRules(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rules = shutil.copytree(rulebook.RULES,self.root/"rules")
        self.original = rulebook.read(self.rules)

    def desk(self, name="source"):
        return Store(self.root/name,self.root/"qa",rules=self.rules)

    def choose(self, desk, key, text):
        with desk.connect() as c:
            revision = c.execute("SELECT revision FROM policies WHERE key=?",(key,)).fetchone()[0]
            policy.choose(c,key,"custom",revision,text)

    def test_blank_desk_recreates_exact_rules_without_photos_or_history(self):
        rulebook.verify(self.original)
        desk = Store(self.root/"data",self.root/"qa")
        self.assertFalse(desk.publish_rules)
        for stage in ("open","recover","restart"):
            if stage=="recover":
                desk.recover()
            if stage=="restart":
                desk = Store(desk.home,desk.qa)
            with desk.connect(False) as c:
                self.assertEqual(rulebook.snapshot(c),self.original)
                for table in ("jobs","people","lessons","examples","panels"):
                    self.assertEqual(c.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0)
                for k in EMOTIONS:
                    profile = expressions.profile(c,k)
                    self.assertEqual((profile["returns"],profile["examples"]),(0,{}))

    def test_legacy_install_gets_all_rules_and_keeps_custom_choices(self):
        for name in ("default","custom"):
            old = Store(self.root/name,self.root/"qa",rules=None)
            old.recover()
            if name=="custom":
                self.choose(old,"gaze","保留本机改选")
            if name=="custom":
                with self.assertLogs(level="WARNING"):
                    upgraded = self.desk(name)
            else:
                upgraded = self.desk(name)
            with upgraded.connect(False) as c:
                if name=="default":
                    self.assertEqual(rulebook.snapshot(c),self.original)
                else:
                    self.assertIn(dict(kind="thinking",selected="保留本机改选"),
                                  policy.effective(c,False,["thinking"]))
        self.assertEqual(rulebook.read(self.rules),self.original)

    def test_retired_counts_stay_out_of_upgraded_desk_and_feedback(self):
        legacy=Store(self.root/"desk",self.root/"qa",rules=None)
        legacy.recover()
        with legacy.connect() as c:
            c.execute("UPDATE policies SET proposal='散滴最多三滴' WHERE key='crying-streams'")
        with self.desk("desk").connect(False) as c:
            self.assertEqual(rulebook.snapshot(c),self.original)
            self.assertNotIn("散滴最多三滴",str(policy.list_all(c)))
            self.assertNotIn("散滴最多三滴",str(policy.topics(c,"crying")))
            self.assertTrue(c.execute("SELECT 1 FROM choices WHERE policy='crying-streams'").fetchone())

    def test_commit_rollback_pull_and_local_override(self):
        a = self.desk()
        self.desk("b")
        with self.assertRaises(RuntimeError):
            with a.connect() as c:
                revision = c.execute("SELECT revision FROM policies WHERE key='gaze'").fetchone()[0]
                policy.choose(c,"gaze","custom",revision,"撤销这次改选")
                raise RuntimeError("cancel")
        self.assertEqual(rulebook.read(self.rules),self.original)
        self.choose(a,"gaze","测试甲")
        published = rulebook.read(self.rules)
        self.assertNotEqual(published,self.original)
        for name in ("b","new"):
            with self.desk(name).connect(False) as c:
                self.assertEqual(rulebook.snapshot(c),published)
        # A second checkout with independent edits must retain its own choice.
        self.choose(self.desk("b"),"gaze","本机另选乙")
        with self.assertLogs(level="ERROR"):
            self.choose(a,"dots","磁盘版本已变")
        with self.assertLogs(level="WARNING"):
            reopened = self.desk("source")
        with reopened.connect(False) as c:
            self.assertIn(dict(kind="thinking",selected="磁盘版本已变"),
                          policy.effective(c,False,["thinking"]))
        self.assertIn("本机另选乙",json.dumps(rulebook.read(self.rules),ensure_ascii=False))

    def test_lessons_checks_and_dependencies_transfer_without_raw_input(self):
        desk = self.desk()
        kind = next(k for k in EMOTIONS if "glasses" not in self.original[f"emotions/{k}.json"]["watch"])
        with desk.connect() as c:
            c.execute("INSERT INTO people(pid,digest,ordinal) VALUES('private-person','test',1)")
            c.execute("""INSERT INTO jobs(id,pid,kind,rev,prompt,state,decision,digest)
                         VALUES(1,'private-person','neutral',1,'private-prompt','approved','accept','test')""")
            c.execute("""INSERT INTO jobs(id,pid,kind,parent,rev,prompt,state,decision,reason)
                         VALUES(2,'private-person',?,1,1,'private-prompt','review','reject','眼镜 private-comment')""",(kind,))
            row = c.execute("SELECT * FROM jobs WHERE id=2").fetchone()
            desk.on_return(c,row)
            c.execute("INSERT INTO examples VALUES(2,'outline')")
            policy.remember(c,row,"reason","测试镜框检查")
        data = rulebook.read(self.rules)
        self.assertIn("glasses",data[f"emotions/{kind}.json"]["watch"])
        self.assertNotIn("private-",json.dumps(data))
        b = self.desk("other")
        with b.connect() as c:
            self.assertEqual(rulebook.snapshot(c),data)
            self.assertIn(dict(kind=kind,reason="测试镜框检查"),policy.effective(c,False,[kind]))
            revision = c.execute("SELECT revision FROM policies WHERE key='outline'").fetchone()[0]
            policy.choose(c,"outline","old",revision)
            self.assertNotIn(dict(kind=kind,reason="测试镜框检查"),policy.effective(c,False,[kind]))
        rulebook.verify(rulebook.read(self.rules))

    def test_inconsistent_bundle_does_not_silently_fall_back(self):
        (self.rules/"learned.json").write_text("[]","utf-8")
        with self.assertRaisesRegex(ValueError,"规则文件"):
            self.desk()


if __name__=="__main__":
    unittest.main()
