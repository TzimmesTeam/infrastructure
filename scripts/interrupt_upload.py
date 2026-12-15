"""One-shot interrupted Parquet upload for the isolated Compose fault test."""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

once = threading.Lock()


class Probe(BaseHTTPRequestHandler):
    def forward(self):
        upstream = HTTPConnection("minio", 9000, timeout=30)
        try:
            # Preserve the signed Host and all headers used for AWS SigV4.
            upstream.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
            for key, value in self.headers.items():
                upstream.putheader(key, value)
            upstream.endheaders()
            size = int(self.headers.get("Content-Length", 0))
            if self.command == "PUT" and self.path.endswith("-cf.parquet") and once.acquire(False):
                upstream.send(self.rfile.read(size // 2))
                print("interrupted", self.path, size // 2, "of", size)
                self.close_connection = True
                return
            if size:
                upstream.send(self.rfile.read(size))
            reply = upstream.getresponse()
            self.send_response_only(reply.status)
            for key, value in reply.getheaders():
                if key.lower() not in ("connection", "transfer-encoding"):
                    self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(reply.read())
        finally:
            upstream.close()

    do_GET = do_HEAD = do_PUT = forward


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 9000), Probe).serve_forever()
