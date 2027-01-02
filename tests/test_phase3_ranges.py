import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import tempfile
import threading
import unittest

spec=importlib.util.spec_from_file_location('ranges',Path('guest-os/tools/fetch_ranges.py'))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
DATA=b'abcdefghijklmnopqrstuvwxyz'*500


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        match=re.fullmatch(r'bytes=(\d+)-(\d+)',self.headers.get('Range',''))
        if self.path=='/bad' or not match:
            self.send_response(200);self.end_headers();self.wfile.write(b'bad');return
        start,end=map(int,match.groups());self.send_response(206)
        self.send_header('Content-Range',f'bytes {start}-{end}/{len(DATA)}')
        self.end_headers();self.wfile.write(DATA[start:end+1])
    def log_message(self,*args): pass


class RangeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.url=f'http://127.0.0.1:{cls.server.server_port}'
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join()
    def test_multiple_exact_ranges_and_exclusive_output(self):
        old=m.CHUNK;m.CHUNK=1024
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out=Path(tmp)/'data'
                self.assertEqual(m.download(self.url+'/ok',out),len(DATA));self.assertEqual(out.read_bytes(),DATA)
                with self.assertRaises(FileExistsError):m.download(self.url+'/ok',out)
        finally:m.CHUNK=old
    def test_ignoring_range_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):m.download(self.url+'/bad',Path(tmp)/'data')


if __name__=='__main__':unittest.main()
