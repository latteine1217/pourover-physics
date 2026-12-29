"""啟動指令：port 選擇、瀏覽器開啟時機與結束行為。"""

import contextlib
import http.client
import io
import socket
import struct
import threading
import unittest
from unittest import mock

from pour_over import web


def occupy(host="127.0.0.1", port=0):
    holder = socket.create_server((host, port))
    return holder, holder.getsockname()[1]


def get_status(port, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    with contextlib.closing(conn):
        conn.request("GET", "/", headers={"Host": host} if host else {})
        return conn.getresponse().status


class LaunchTest(unittest.TestCase):
    def setUp(self):
        # 以最小頁面取代數秒的校準載入；載入內容由 test_web.py 驗證。
        def load(server):
            server.assets = {"/": (b"ok", "text/html")}

        patcher = mock.patch.object(web, "_load_server_data", side_effect=load)
        self.load = patcher.start()
        self.addCleanup(patcher.stop)

    def occupied_port(self, host="127.0.0.1"):
        holder, port = occupy(host)
        self.addCleanup(holder.close)
        return port

    def run_main(self, *argv, serve):
        """以 serve 取代 serve_forever 執行 main()，回傳終端輸出。"""
        out = io.StringIO()
        with mock.patch.object(web.LocalServer, "serve_forever", serve), \
                contextlib.redirect_stdout(out):
            web.main(argv)
        return out.getvalue()

    def test_occupied_default_port_moves_to_next_and_keeps_host_check(self):
        # 萬用位址占用在 macOS 不會讓綁定失敗，須與同位址占用分別驗證。
        for host in ("127.0.0.1", "0.0.0.0"):
            with self.subTest(host=host):
                port = self.occupied_port(host)
                with mock.patch.object(web, "PORT", port):
                    seen = {}

                    def serve(server):
                        seen["port"] = server.server_port
                        thread = threading.Thread(target=super(web.LocalServer, server).serve_forever)
                        thread.start()
                        try:
                            seen["own"] = get_status(server.server_port)
                            seen["old"] = get_status(server.server_port, f"127.0.0.1:{port}")
                        finally:
                            server.shutdown()
                            thread.join()

                    out = self.run_main("--no-browser", serve=serve)
                self.assertGreater(seen["port"], port)
                self.assertLess(seen["port"], port + web.PORT_ATTEMPTS)
                self.assertEqual((seen["own"], seen["old"]), (200, 403))
                self.assertIn(f"http://127.0.0.1:{seen['port']}/", out)

    def test_explicit_occupied_port_fails_without_loading(self):
        for host in ("127.0.0.1", "0.0.0.0"):
            with self.subTest(host=host):
                port = self.occupied_port(host)
                with self.assertRaises(SystemExit) as caught:
                    self.run_main("--port", str(port), "--no-browser", serve=mock.Mock())
                self.assertIn(f"port {port} 已被占用", str(caught.exception.code))
        self.load.assert_not_called()

    def test_unresponsive_occupant_counts_as_occupied(self):
        # 占用者的 accept 佇列已滿：探測會逾時而非連上，仍不得綁定並攔截其連線。
        holder = socket.socket()
        self.addCleanup(holder.close)
        holder.bind(("0.0.0.0", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        for _ in range(10):
            client = socket.socket()
            self.addCleanup(client.close)
            client.setblocking(False)
            client.connect_ex(("127.0.0.1", port))
        with self.assertRaises(SystemExit) as caught:
            self.run_main("--port", str(port), "--no-browser", serve=mock.Mock())
        self.assertIn(f"port {port} 已被占用", str(caught.exception.code))

    def test_all_candidates_occupied_fails(self):
        port = self.occupied_port()
        with mock.patch.object(web, "_bind_server", wraps=web._bind_server) as bind, \
                mock.patch.object(web.LocalServer, "__init__", side_effect=OSError(web.errno.EADDRINUSE, "")), \
                mock.patch.object(web, "PORT", port), self.assertRaises(SystemExit) as caught:
            self.run_main("--no-browser", serve=mock.Mock())
        bind.assert_called_once_with(port, web.PORT_ATTEMPTS)
        self.assertIn("都已被占用", str(caught.exception.code))

    def test_browser_opens_after_listen_with_actual_url(self):
        port = self.occupied_port()
        opened = threading.Event()
        seen = {}

        def fake_open(url):
            seen["url"] = url
            # 呼叫當下必須已在 listen，否則這裡會拋出 ConnectionRefusedError。
            socket.create_connection(("127.0.0.1", int(url.rsplit(":", 1)[1].strip("/"))), 5).close()
            seen["connected"] = True
            opened.set()

        def serve(server):
            seen["port"] = server.server_port
            opened.wait(5)

        with mock.patch.object(web, "PORT", port), \
                mock.patch.object(web.webbrowser, "open", side_effect=fake_open) as browser:
            self.run_main(serve=serve)
        browser.assert_called_once()
        self.assertTrue(seen.get("connected"))
        self.assertEqual(seen["url"], f"http://127.0.0.1:{seen['port']}/")

    def test_no_browser_flag(self):
        with mock.patch.object(web, "PORT", self.occupied_port()), \
                mock.patch.object(web.webbrowser, "open") as browser:
            self.run_main("--no-browser", serve=lambda server: None)
        browser.assert_not_called()

    def test_keyboard_interrupt_closes_server(self):
        seen = {}

        def serve(server):
            seen["server"] = server
            raise KeyboardInterrupt

        with mock.patch.object(web, "PORT", self.occupied_port()):
            self.run_main("--no-browser", serve=serve)
        self.assertEqual(seen["server"].fileno(), -1)

    def test_load_failure_releases_port(self):
        holder, port = occupy()
        holder.close()
        self.load.side_effect = ValueError("壞資料")
        with self.assertRaises(ValueError):
            web.make_server(port)
        self.load.side_effect = None
        web.make_server(port).server_close()


class TerminalOutputTest(unittest.TestCase):
    """連線逾時與中途斷線不輸出；其他錯誤照常輸出。"""

    def setUp(self):
        self.server = web.LocalServer(("127.0.0.1", 0), web.Handler)
        self.addCleanup(self.server.server_close)
        # 內容須大於 socket 緩衝區，伺服器才會在寫入途中遇到斷線。
        self.server.assets = {"/": (b"x" * 20_000_000, "text/html")}
        thread = threading.Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def stderr_of(self, payload, *, reset=False, timeout=5):
        """送出 payload，等伺服器處理完該連線（含錯誤輸出）後回傳 stderr。"""
        done = threading.Event()
        original = self.server.shutdown_request

        def shutdown_request(request):
            original(request)
            done.set()

        err = io.StringIO()
        with mock.patch.object(self.server, "shutdown_request", shutdown_request), \
                mock.patch.object(web.Handler, "timeout", timeout), \
                contextlib.redirect_stderr(err):
            client = socket.create_connection(self.server.server_address, 5)
            with client:
                client.sendall(payload)
                if reset:
                    client.recv(1)
                    # linger 0：關閉時送出 RST，模擬瀏覽器中途離開。
                    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    client.close()
                self.assertTrue(done.wait(10))
        return err.getvalue()

    def payload(self, method="GET"):
        return f"{method} / HTTP/1.0\r\nHost: 127.0.0.1:{self.server.server_port}\r\n\r\n".encode()

    def test_idle_timeout_is_silent(self):
        self.assertEqual(self.stderr_of(b"", timeout=0.2), "")

    def test_client_disconnect_is_silent(self):
        self.assertEqual(self.stderr_of(self.payload(), reset=True), "")

    def test_other_errors_are_still_reported(self):
        self.assertIn("code 501", self.stderr_of(self.payload("PUT")))
        with mock.patch.object(web.Handler, "do_GET", side_effect=RuntimeError("真正的錯誤")):
            self.assertIn("RuntimeError: 真正的錯誤", self.stderr_of(self.payload()))


if __name__ == "__main__":
    unittest.main()
