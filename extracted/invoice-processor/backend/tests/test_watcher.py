"""Watched-folder tests. Drive scan_once()/run_job() directly (no sleeping threads) with a fake processor,
plus one end-to-end test through the real OCR pipeline. Run from backend/:  python -m unittest discover -s tests -v"""
import os, shutil, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATA_DIR"] = tempfile.mkdtemp()

from app import store, watcher as W  # noqa: E402

SAMPLES = os.environ.get("SAMPLE_DIR", "")


def fake_processor(doc_id, name, raw, engine):
    if b"BOOM" in raw:
        raise RuntimeError("engine exploded")
    doc = {"id": doc_id, "filename": name, "created": store.now(), "status": "extracted", "pages": [],
           "fields": [{"id": "a", "confidence": 0.9}, {"id": "b", "confidence": 0.3}], "template": None, "engine": {"label": "fake"}}
    store.save_doc(doc)
    return doc


class Base(unittest.TestCase):
    def setUp(self):
        store.init()
        self.dir = Path(tempfile.mkdtemp())
        self.w = W.Watcher(fake_processor)
        self.w.config = dict(W.DEFAULTS)
        self.w.configure({"enabled": True, "path": str(self.dir)})

    def drop(self, name, data=b"%PDF-fake " * 20):
        p = self.dir / name
        p.write_bytes(data)
        return p

    def scan_twice(self):
        """A file is only taken once it is unchanged across two scans."""
        a = self.w.scan_once()
        return a + self.w.scan_once()

    def run_all(self):
        while not self.w.q.empty():
            jid = self.w.q.get()
            if jid:
                self.w.run_job(self.w._job(jid))


class WatcherTests(Base):
    def test_needs_two_stable_scans(self):
        self.drop("a.pdf")
        self.assertEqual(self.w.scan_once(), 0)       # first sighting only
        self.assertEqual(self.w.scan_once(), 1)
        self.assertEqual(self.w.scan_once(), 0)       # not queued twice

    def test_file_still_growing_is_not_taken(self):
        p = self.drop("big.pdf")
        self.w.scan_once()
        with open(p, "ab") as f:
            f.write(b"more")                           # copy still in progress
        self.assertEqual(self.w.scan_once(), 0)
        self.assertEqual(self.w.scan_once(), 1)

    def test_ignores_temp_empty_and_unsupported(self):
        for n in ("~$x.pdf", ".hidden.png", "a.pdf.part", "b.crdownload", "notes.txt", "c.docx"):
            self.drop(n)
        self.drop("empty.pdf", b"")
        self.assertEqual(self.scan_twice(), 0)

    def test_processed_file_is_moved_and_lands_in_inbox_needing_review(self):
        self.drop("inv1.pdf")
        self.scan_twice(); self.run_all()
        self.assertFalse((self.dir / "inv1.pdf").exists())
        self.assertTrue((self.dir / "processed" / "inv1.pdf").exists())
        item = self.w.inbox()[0]
        self.assertEqual((item["state"], item["review"], item["fields"], item["low"]), ("ready", "needs_review", 2, 1))
        self.assertEqual(store.load_doc(item["doc_id"])["source"]["type"], "watch")

    def test_processed_subfolder_is_not_rescanned_and_name_clash_is_safe(self):
        self.drop("same.pdf", b"one" * 30)
        self.scan_twice(); self.run_all()
        self.drop("same.pdf", b"two" * 30)             # different content, same name
        self.scan_twice(); self.run_all()
        self.assertEqual(sorted(os.listdir(self.dir / "processed")), ["same (1).pdf", "same.pdf"])
        self.assertEqual(self.w.scan_once(), 0)

    def test_duplicate_content_is_not_read_again(self):
        self.drop("a.pdf", b"identical" * 30)
        self.scan_twice(); self.run_all()
        self.drop("copy.pdf", b"identical" * 30)
        self.scan_twice(); self.run_all()
        states = [i["state"] for i in self.w.inbox()]
        self.assertEqual(sorted(states), ["duplicate", "ready"])
        self.assertTrue((self.dir / "processed" / "copy.pdf").exists())

    def test_failure_goes_to_failed_folder_and_can_be_retried(self):
        self.drop("bad.pdf", b"BOOM" * 30)
        self.scan_twice(); self.run_all()
        item = self.w.inbox()[0]
        self.assertEqual(item["state"], "failed")
        self.assertIn("exploded", item["error"])
        self.assertTrue((self.dir / "failed" / "bad.pdf").exists())
        (self.dir / "failed" / "bad.pdf").write_bytes(b"fixed" * 30)
        self.w.retry(item["id"]); self.run_all()
        self.assertEqual(self.w.inbox()[0]["state"], "ready")

    def test_keep_mode_leaves_file_and_never_reprocesses(self):
        self.w.configure({"after": "keep"})
        self.drop("k.pdf")
        self.scan_twice(); self.run_all()
        self.assertTrue((self.dir / "k.pdf").exists())
        self.assertEqual(self.scan_twice(), 0)
        self.assertEqual(len(self.w.inbox()), 1)

    def test_keep_mode_reprocesses_when_file_is_replaced(self):
        self.w.configure({"after": "keep"})
        p = self.drop("k.pdf", b"v1" * 40)
        self.scan_twice(); self.run_all()
        time.sleep(0.01); p.write_bytes(b"version two" * 40)
        self.assertEqual(self.scan_twice(), 1)

    def test_delete_mode_removes_success_but_keeps_failures(self):
        self.w.configure({"after": "delete"})
        self.drop("ok.pdf"); self.drop("bad.pdf", b"BOOM" * 30)
        self.scan_twice(); self.run_all()
        self.assertFalse((self.dir / "ok.pdf").exists())
        self.assertTrue((self.dir / "failed" / "bad.pdf").exists())

    def test_recursive_scan_skips_output_folders(self):
        self.w.configure({"recursive": True})
        (self.dir / "sub").mkdir()
        self.drop("top.pdf"); (self.dir / "sub" / "deep.pdf").write_bytes(b"deep" * 30)
        self.scan_twice(); self.run_all()
        self.assertEqual(len(self.w.inbox()), 2)
        self.assertEqual(self.scan_twice(), 0)          # processed/ is not rescanned

    def test_backlog_present_at_startup_is_picked_up_and_jobs_survive_restart(self):
        self.drop("early.pdf")
        self.scan_twice(); self.run_all()
        w2 = W.Watcher(fake_processor)
        w2.load()
        self.assertEqual(len(w2.inbox()), 1)

    def test_config_validation(self):
        with self.assertRaises(W.ConfigError):
            self.w.configure({"path": str(self.dir / "nope")})
        with self.assertRaises(W.ConfigError):
            self.w.configure({"after": "explode"})
        with self.assertRaises(W.ConfigError):
            self.w.configure({"engine": "no-such-engine"})
        self.assertEqual(self.w.configure({"interval": 0})["config"]["interval"], 1.0)

    def test_disabled_watcher_does_nothing(self):
        self.drop("a.pdf")
        self.w.configure({"enabled": False})
        self.assertEqual(self.scan_twice(), 0)

    def test_review_state_follows_document_status(self):
        self.drop("a.pdf"); self.scan_twice(); self.run_all()
        item = self.w.inbox()[0]
        doc = store.load_doc(item["doc_id"]); doc["status"] = "reviewed"; store.save_doc(doc)
        self.assertEqual(self.w.inbox()[0]["review"], "approved")
        doc["status"] = "rejected"; store.save_doc(doc)
        self.assertEqual(self.w.inbox()[0]["review"], "rejected")
        store.delete_doc(item["doc_id"])
        self.assertEqual(self.w.inbox()[0]["state"], "failed")


@unittest.skipUnless(SAMPLES and os.path.exists(os.path.join(SAMPLES, "acme1.pdf")), "set SAMPLE_DIR to run the real-OCR test")
class RealPipeline(unittest.TestCase):
    def test_real_ocr_through_watcher(self):
        from app import main
        d = Path(tempfile.mkdtemp())
        w = W.Watcher(main.process)
        w.configure({"enabled": True, "path": str(d)})
        shutil.copy(os.path.join(SAMPLES, "acme1.pdf"), d / "acme1.pdf")
        w.scan_once(); w.scan_once()
        w.run_job(w._job(w.q.get()))
        item = w.inbox()[0]
        self.assertEqual((item["state"], item["review"]), ("ready", "needs_review"))
        self.assertGreater(item["fields"], 3)


if __name__ == "__main__":
    unittest.main()
